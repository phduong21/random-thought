"""Send alerts to the iPhone through Apple's push service (PROGRESS D-16).

Credentials come from environment variables filled by GitHub Actions secrets; they are never
stored in the repository, never printed, and cannot place orders. Without them nothing is sent.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from quant_trading.paper.alerts import pushes

HOST = "https://api.push.apple.com"  # TestFlight and App Store builds
TOPIC = "com.duongpham.muop"
NAMES = ("APNS_KEY", "APNS_KEY_ID", "APNS_TEAM_ID", "APNS_DEVICES")
REMEMBER = 400

Post = Callable[[str, dict[str, str], bytes], tuple[int, str]]


@dataclass(frozen=True)
class Credentials:
    key: str  # contents of the .p8 file
    key_id: str
    team_id: str
    devices: tuple[str, ...]

    @classmethod
    def load(cls, env: Mapping[str, str]) -> Credentials | None:
        values = [env.get(n, "").strip() for n in NAMES]
        if not all(values):
            return None
        devices = tuple(d for d in values[3].replace(",", " ").split() if d)
        return cls(values[0], values[1], values[2], devices)


def _b64(x: bytes) -> str:
    return base64.urlsafe_b64encode(x).rstrip(b"=").decode()


def provider_token(c: Credentials, now: float) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    head = _b64(json.dumps({"alg": "ES256", "kid": c.key_id}).encode())
    body = _b64(json.dumps({"iss": c.team_id, "iat": int(now)}).encode())
    key = serialization.load_pem_private_key(c.key.encode(), password=None)
    der = key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return f"{head}.{body}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def payload(p: dict[str, Any]) -> bytes:
    return json.dumps(
        {
            "aps": {
                "alert": {"title": p["title"], "body": p["body"]},
                "sound": "default",
                "interruption-level": "time-sensitive",
                "thread-id": p["market"],
            },
            "market": p["market"],
            "ids": p["ids"],
        },
        ensure_ascii=False,
    ).encode()


def http2_post() -> Post:
    import httpx

    client = httpx.Client(http2=True, timeout=20)

    def post(url: str, headers: dict[str, str], body: bytes) -> tuple[int, str]:
        r = client.post(url, headers=headers, content=body)
        return r.status_code, r.text

    return post


def send(
    alerts: list[dict[str, Any]],
    ledger: Path,
    env: Mapping[str, str],
    now: datetime,
    *,
    post: Post | None = None,
) -> list[str]:
    """Send what is new and still valid; returns one printable line per result.

    An alert counts as sent once any device accepted it, so a retry never repeats it."""
    c = Credentials.load(env)
    if c is None:
        return ["push is not configured; nothing sent"]
    sent: list[str] = json.loads(ledger.read_text()) if ledger.exists() else []
    todo = pushes(alerts, set(sent), now)
    if not todo:
        return ["nothing new to send"]
    post = post or http2_post()
    token = provider_token(c, time.time())
    lines = []
    for p in todo:
        ok = 0
        for n, device in enumerate(c.devices, start=1):
            headers = {
                "authorization": f"bearer {token}",
                "apns-topic": TOPIC,
                "apns-push-type": "alert",
                "apns-priority": "10",
                "apns-collapse-id": p["ids"][0][:64],
            }
            status, text = post(f"{HOST}/3/device/{device}", headers, payload(p))
            ok += status == 200
            if status != 200:
                lines.append(f"device {n}: HTTP {status} {text[:120]}")
        if ok:
            sent += p["ids"]
        lines.append(f"{p['title']}: delivered to {ok}/{len(c.devices)}")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps(sent[-REMEMBER:]))
    return lines
