"""Predeclared coin selection for the symbol expansion (PROGRESS D-08, P12.1-P12.2).

The ranking uses only information that existed at the start of the validation period: daily
USDT quote volume over a fixed past window. Strategy results never enter the selection.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from quant_trading.config import UniverseConfig
from quant_trading.data.exchange_adapter import DataFetchError, RetryPolicy, with_retry

DAY_MS = 86_400_000


@dataclass(frozen=True)
class CoinStats:
    symbol: str
    base: str
    first_open_utc: datetime | None  # first daily candle on the exchange
    quote_volume_usdt: float  # summed over the ranking window
    median_close: float | None
    days: int


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def exclusion_reason(c: CoinStats, cfg: UniverseConfig) -> str | None:
    if c.base in cfg.already_traded:
        return "already traded"
    if c.base in cfg.excluded_bases:
        return "stablecoin / fiat / pegged / wrapped"
    lo, hi = cfg.stable_price_band
    if c.median_close is not None and lo <= c.median_close <= hi:
        return f"median close {c.median_close:.4f} inside stable band"
    if c.first_open_utc is None or c.first_open_utc > cfg.listed_on_or_before_utc:
        return f"listed after {cfg.listed_on_or_before_utc.date()}"
    if c.quote_volume_usdt <= 0:
        return "no volume in ranking window"
    return None


def select_universe(stats: list[CoinStats], cfg: UniverseConfig) -> dict[str, Any]:
    """Rank every coin by window quote volume; the top ``top_n`` eligible ones are selected."""
    ranked = sorted(stats, key=lambda c: (-c.quote_volume_usdt, c.symbol))
    rows, selected = [], []
    for rank, c in enumerate(ranked, start=1):
        reason = exclusion_reason(c, cfg)
        pick = reason is None and len(selected) < cfg.top_n
        if pick:
            selected.append(c.symbol)
        rows.append(
            {
                "volume_rank": rank,
                **asdict(c),
                "first_open_utc": c.first_open_utc.isoformat() if c.first_open_utc else None,
                "excluded": reason,
                "selected": pick,
            }
        )
    return {"selected": selected, "ranking": rows}


class BinanceUniverseSource:
    """Public Binance spot endpoints only (no key). Raw klines give the exact quote volume."""

    def __init__(self, policy: RetryPolicy, timeout_ms: int = 30_000) -> None:
        import ccxt

        self._ccxt = ccxt
        self._ex = ccxt.binance({"enableRateLimit": True, "timeout": timeout_ms})
        if self._ex.apiKey or self._ex.secret:
            raise DataFetchError("universe source must not be configured with credentials")
        self.policy = policy
        self.source = f"binance public klines via ccxt {ccxt.__version__}"

    def _call(self, fn):
        from quant_trading.data.exchange_adapter import TransientDataError

        def wrapped():
            try:
                return fn()
            except (self._ccxt.NetworkError, self._ccxt.RateLimitExceeded) as exc:
                raise TransientDataError(str(exc)) from exc
            except self._ccxt.BaseError as exc:
                raise DataFetchError(str(exc)) from exc

        return with_retry(wrapped, self.policy)

    def active_symbols(self, quote: str) -> list[tuple[str, str]]:
        markets = self._call(self._ex.load_markets)
        return sorted(
            (m["symbol"], m["base"])
            for m in markets.values()
            if m.get("spot") and m.get("active") and m.get("quote") == quote
        )

    def _klines(self, market_id: str, start_ms: int, end_ms: int | None, limit: int) -> list:
        params = {"symbol": market_id, "interval": "1d", "startTime": start_ms, "limit": limit}
        if end_ms is not None:
            params["endTime"] = end_ms - 1
        return self._call(lambda: self._ex.publicGetKlines(params))

    def stats(self, symbol: str, base: str, cfg: UniverseConfig) -> CoinStats:
        market_id = self._ex.market(symbol)["id"]
        start, end = _ms(cfg.rank_window_start_utc), _ms(cfg.rank_window_end_utc)
        rows = self._klines(market_id, start, end, 1000)
        first = None
        if rows and int(rows[0][0]) <= start:
            # traded at the window start: look up the true listing date
            head = self._klines(market_id, _ms(datetime(2017, 1, 1, tzinfo=UTC)), None, 1)
            first = datetime.fromtimestamp(int(head[0][0]) / 1000, UTC) if head else None
        elif rows:
            first = datetime.fromtimestamp(int(rows[0][0]) / 1000, UTC)
        closes = [float(r[4]) for r in rows]
        return CoinStats(
            symbol=symbol,
            base=base,
            first_open_utc=first,
            quote_volume_usdt=float(sum(float(r[7]) for r in rows)),
            median_close=statistics.median(closes) if closes else None,
            days=len(rows),
        )
