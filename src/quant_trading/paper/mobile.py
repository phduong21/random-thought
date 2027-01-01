"""iPhone web app (installable PWA) on top of the read-only dashboard state.

``app_state`` is the dashboard state cut down for a phone: no journal, thinned equity curves and
only recent orders. It computes nothing new, so the app can never disagree with the dashboard.

The same files work behind the dashboard server (page at ``/app``) and as a static site made by
``export_site`` (page at the site's root), so every URL in them is relative.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
MAX_CURVE_POINTS = 120
MAX_ORDERS = 20
DROP = {"journal", "symbols", "strategy", "gross_exposure", "closed_bars", "data_rejected"}

MANIFEST = {
    "name": "Mướp: mèo canh thị trường",
    "short_name": "Mướp",
    "lang": "vi",
    "scope": "./",
    "display": "standalone",
    "background_color": "#0b7a75",
    "theme_color": "#0b7a75",
    "icons": [
        {"src": "icon-180.png", "sizes": "180x180", "type": "image/png"},
        {"src": "icon-512.png", "sizes": "512x512", "type": "image/png"},
    ],
}

# Only the page shell is cached, and the network always wins; the last state is kept by the page
# itself, which labels it with its time so an old signal is never shown as current.
SERVICE_WORKER = """\
const SHELL = "shell-v3";
const PAGE = new URL("__PAGE__", self.location).pathname;
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.add(PAGE)));
  self.skipWaiting();
});
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (e) => {
  const path = new URL(e.request.url).pathname;
  if (e.request.method !== "GET" || path !== PAGE) return;
  e.respondWith(fetch(e.request).then((r) => {
    if (r.ok) { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(PAGE, copy)); }
    return r;
  }).catch(() => caches.match(PAGE)));
});
"""


def thin(curve: list[dict[str, Any]], limit: int = MAX_CURVE_POINTS) -> list[dict[str, Any]]:
    """Evenly spaced points, always keeping the first and the last one."""
    if len(curve) <= limit:
        return curve
    step = (len(curve) - 1) / (limit - 1)
    return [curve[round(i * step)] for i in range(limit)]


def app_state(state: dict[str, Any]) -> dict[str, Any]:
    accounts = []
    for a in state["accounts"]:
        b = {k: v for k, v in a.items() if k not in DROP}
        b["symbols"] = a.get("symbols", [])
        b["curve"] = thin(a["curve"])
        for key in ("trades", "orders"):
            if key in b:
                b[key] = b[key][:MAX_ORDERS]
        accounts.append(b)
    cycle = state.get("last_cycle")
    return {
        "generated_at_utc": state["generated_at_utc"],
        "last_cycle": cycle and _cycle(cycle, accounts),
        "accounts": accounts,
    }


def _cycle(cycle: dict[str, Any], accounts: list[dict[str, Any]]) -> dict[str, Any]:
    """Status of the accounts that give signals, and every account that failed, by name.

    A failing observation account must not make the reader doubt the signals; a failing
    candidate must. ``problems`` keeps the rest visible.
    """
    runs = (cycle.get("detail") or {}).get("accounts", {})
    problems = {k: r.get("error") or r["status"] for k, r in runs.items() if r["status"] != "OK"}
    signals = [a["account"] for a in accounts if a.get("role") == "candidate"]
    fine = bool(signals) and all(runs.get(s, {}).get("status") == "OK" for s in signals)
    return {
        "finished_at_utc": cycle["finished_at_utc"],
        "status": "OK" if fine else cycle["status"],
        "problems": problems,
    }


def assets(page: str = "app") -> dict[str, tuple[bytes, str]]:
    """Every static file by path; ``page`` is the app page's URL relative to the other files."""
    manifest = {**MANIFEST, "start_url": page}
    return {
        "/app": ((HERE / "app.html").read_bytes(), "text/html; charset=utf-8"),
        "/manifest.webmanifest": (json.dumps(manifest).encode(), "application/manifest+json"),
        "/sw.js": (
            SERVICE_WORKER.replace("__PAGE__", page).encode(),
            "text/javascript; charset=utf-8",
        ),
        "/icon-180.png": ((HERE / "icon-180.png").read_bytes(), "image/png"),
        "/icon-512.png": ((HERE / "icon-512.png").read_bytes(), "image/png"),
    }


def export_site(
    state: dict[str, Any],
    out: Path,
    vn: dict[str, Any] | None = None,
    alerts: list[dict[str, Any]] | None = None,
) -> None:
    """Write the app as a static site: no server needed, the data is a file next to the page."""
    out.mkdir(parents=True, exist_ok=True)
    for path, (body, _) in assets(page="./").items():
        if path == "/app":
            html = re.sub("<!--dash-->.*?<!--/dash-->", "", body.decode(), flags=re.S)
            (out / "index.html").write_text(html, encoding="utf-8")
        else:
            (out / path.lstrip("/")).write_bytes(body)
    data = {**app_state(state), "alerts": alerts or []}
    data["push"] = os.environ.get("PUSH_READY") == "true"  # else the app notifies by itself
    if vn is not None:
        data["vn"] = {k: v for k, v in vn.items() if k != "tracked"}
    (out / "app.json").write_text(json.dumps(data, default=str), encoding="utf-8")
