"""Vietnam (HOSE) daily prices from VNDirect's public endpoint (PROGRESS D-13). No key needed.

Every stock that was ever listed on HOSE is kept, including the delisted ones, so the history is
not limited to today's survivors. Prices are stored both as traded (``close``, used for the
ceiling/floor and lot rules) and adjusted for dividends and splits (``adj_*``, used for returns).
Prices are in thousand VND and values in VND, as served.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from quant_trading.data.exchange_adapter import DataFetchError

BASE = "https://api-finfo.vndirect.com.vn/v4"
HISTORY_START = "2013-01-01"  # the source starts here
FIELDS = {
    "date": "date",
    "floor": "board",
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "adOpen": "adj_open",
    "adHigh": "adj_high",
    "adLow": "adj_low",
    "adClose": "adj_close",
    "ceilingPrice": "ceiling",
    "floorPrice": "floor_price",
    "nmVolume": "volume",
    "nmValue": "value",
}
Fetch = Callable[[str], dict[str, Any]]


def http_fetch(path: str, *, tries: int = 6, timeout: float = 10.0, pause: float = 0.25) -> dict:
    """GET one page; the server often stalls, so short timeouts with growing waits."""
    url = BASE + path
    error: Exception | None = None
    for attempt in range(tries):
        time.sleep(pause if attempt == 0 else min(2.0**attempt, 20.0))
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
            error = exc
    raise DataFetchError(f"{path[:60]}: {error!r}")


def listed_universe(fetch: Fetch = http_fetch) -> pd.DataFrame:
    """Every ordinary share ever listed on HOSE: code, company name, listing/delisting dates."""
    fields = "code,companyName,floor,status,listedDate,delistedDate"
    rows = []
    for status in ("LISTED", "DELISTED"):
        q = f"type:STOCK~status:{status}"
        rows += fetch(f"/stocks?q={q}&fields={fields}&size=3000")["data"]
    df = pd.DataFrame(rows).reindex(columns=fields.split(","))
    return df[df["code"].str.fullmatch(r"[A-Z0-9]{3}")].drop_duplicates("code").sort_values("code")


def parse_prices(rows: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(rows).reindex(columns=list(FIELDS)).rename(columns=FIELDS)
    df["date"] = pd.to_datetime(df["date"])
    numeric = [c for c in df.columns if c not in ("date", "board")]
    df[numeric] = df[numeric].astype("float64")
    return df.drop_duplicates("date").sort_values("date").reset_index(drop=True)


class VnStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir) / "vn"

    def path(self, code: str) -> Path:
        return self.root / "prices" / f"{code}.parquet"

    def read(self, code: str) -> pd.DataFrame | None:
        p = self.path(code)
        return pd.read_parquet(p) if p.exists() else None

    def write(self, code: str, df: pd.DataFrame) -> None:
        p = self.path(code)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        df.to_parquet(tmp, index=False)
        tmp.replace(p)


def fetch_prices(code: str, since: str = HISTORY_START, fetch: Fetch = http_fetch) -> pd.DataFrame:
    q = urllib.parse.quote(f"code:{code}~date:gte:{since}", safe=":~")
    fields = "code," + ",".join(FIELDS)
    got = fetch(f"/stock_prices?sort=date:asc&q={q}&size=10000&page=1&fields={fields}")
    if got.get("totalElements", 0) > len(got["data"]):
        raise DataFetchError(f"{code}: incomplete page")
    return parse_prices(got["data"])


def drop_unfinished(df: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Today's row is final only after the close (15:00 in Vietnam); allow until 16:00."""
    local = now.astimezone(UTC) + timedelta(hours=7)
    today = pd.Timestamp(local.date())
    return df[df["date"] < (today if local.hour < 16 else today + pd.Timedelta(days=1))]


def sync(
    store: VnStore, code: str, *, now: datetime | None = None, fetch: Fetch = http_fetch
) -> int:
    """Refresh one stock completely: a dividend or split rescales the whole adjusted history."""
    df = drop_unfinished(fetch_prices(code, fetch=fetch), now or datetime.now(UTC))
    if df.empty:
        return 0
    store.write(code, df)
    return len(df)


NET_INCOME, EQUITY = 23000, 14000  # item codes: quarterly profit after tax, owners' equity


def fetch_fundamentals(quarters: list[str], fetch: Fetch = http_fetch) -> pd.DataFrame:
    """Quarterly profit and equity of every company: columns code, item, quarter, value."""
    rows = []
    for quarter in quarters:
        for item in (NET_INCOME, EQUITY):
            q = f"itemCode:{item}~reportType:QUARTER~fiscalDate:{quarter}"
            got = fetch(f"/financial_statements?q={q}&size=4000&fields=code,numericValue")
            if got.get("totalElements", 0) > len(got["data"]):
                raise DataFetchError(f"fundamentals {quarter}: incomplete page")
            rows += [(r["code"], item, quarter, r["numericValue"]) for r in got["data"]]
    df = pd.DataFrame(rows, columns=["code", "item", "quarter", "value"])
    return df.drop_duplicates(["code", "item", "quarter"])
