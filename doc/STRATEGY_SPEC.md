# Personal Algorithmic Trading — Strategy Specification

**Version:** 0.1  
**Status:** Research hypothesis / implementation specification — NOT validated for live trading  
**Companion document:** `algorithmic_trading_requirements.md` v1.1  
**Market:** Crypto spot, long-only  
**Symbols:** `BTC/USDT`, `ETH/USDT`  
**Decision timeframes:** `1h` and `4h`  
**Operating modes:** Research, backtest, paper trading  
**Live exchange orders:** Out of scope

> **Important:** The rules and parameter values in this document are initial, falsifiable research hypotheses. They are chosen so the implementation is deterministic and testable; they are not presented as profitable or optimal. Do not use real money because the code passes its tests or a backtest looks good.

---

## 1. Purpose and non-negotiable principles

Build a strategy engine that analyses completed market candles without requiring the user to manually inspect charts. It must output explainable `BUY`, `HOLD`, `EXIT`, or `NO_TRADE` decisions and provide enough evidence to assess whether each strategy generalizes to unseen data after realistic costs.

The first release implements two intentionally simple candidate strategies:

1. **Strategy A — Trend-following breakout:** participate in a confirmed uptrend when price closes above a previous rolling high.
2. **Strategy B — Trend-filtered mean reversion:** in an established uptrend, test whether a short-term oversold move that recovers back inside its Bollinger Band can mean-revert toward the average.

Both strategies must be evaluated independently on all four configurations:

- `BTC/USDT`, `1h`
- `BTC/USDT`, `4h`
- `ETH/USDT`, `1h`
- `ETH/USDT`, `4h`

Do not assume that the same strategy or parameter set works on both assets or timeframes. Record separate results. The initial configurations below are baselines to test, not parameters to optimise aggressively.

### 1.1 Rules that may never be violated

- Use **completed candles only** to compute a signal.
- A signal computed at candle close `t` can only be filled at a price available after that close; default entry/exit fill is the next valid candle open, subject to the execution rules below.
- Stops for an already-open position can be triggered inside a candle and must be simulated with conservative OHLC assumptions.
- No look-ahead, repainting, future-bar access, or use of an unfinished higher-timeframe candle.
- Include entry and exit fees plus slippage. `Net PnL` must never silently mean gross PnL.
- One strategy cannot override the independent risk engine.
- Spot, long-only, no leverage, no shorting, no martingale, no averaging down, no pyramiding in V0.1.
- Research results, paper results, and live results (if ever considered in a later version) are distinct datasets and must not be mixed.
- A strategy is allowed to fail. The system must be able to label it `REJECTED` or `INSUFFICIENT_EVIDENCE`.

---

## 2. Terms and timestamp conventions

- `bar t`: one fully closed candle at the configured timeframe.
- `signal close`: close price of the candle whose data completes a rule.
- `next open`: open of the immediately following candle; never assume it equals the previous close.
- `entry fill`: simulated price at which the position is opened after slippage.
- `initial stop`: protective stop established for the position after entry.
- `exit intent`: close-time rule that requests an exit at the next executable open.
- `stop exit`: intra-candle protective stop triggered by the current bar's open/low. For a long position, the low is relevant.
- `ATR(n)`: Average True Range using Wilder smoothing.
- `EMA(n)`: Exponential Moving Average with `adjust=False` or an equivalent fixed implementation. Pin the implementation and test it.
- `RSI(n)`: Relative Strength Index with Wilder smoothing.
- `BB(n, k)`: Bollinger Bands: rolling mean plus/minus `k` rolling standard deviations.
- All internal timestamps are UTC. Candle timestamps must have a documented meaning (preferably candle-open time in storage plus an explicitly derived close time). Do not mix exchange timestamp conventions.
- Periods are counts of bars, not hours. For example, 20 periods mean 20 hours on `1h` but 80 hours on `4h`. Reports must show both bar count and approximate elapsed time.

---

## 3. Data and indicator calculation contract

### 3.1 Candle schema

Each candle must include:

```text
exchange, symbol, timeframe,
open_time_utc, close_time_utc,
open, high, low, close, volume,
is_final, source_id
```

Require finite numeric prices, positive OHLC values, non-negative volume, `high >= max(open, close)`, `low <= min(open, close)`, and `high >= low`. Reject duplicate timestamps. Sort ascending before feature calculation.

Expected candle intervals must be checked. If a candle is missing, duplicated, malformed, or not final, do not silently forward-fill OHLCV. Mark the affected time range and either repair it from the source or exclude it from the affected experiment. The backtest report must disclose excluded periods.

### 3.2 Indicator definitions

Implement each indicator once in `features/indicators.py` and reuse it everywhere.

**True Range:**

```text
TR[t] = max(
    high[t] - low[t],
    abs(high[t] - close[t-1]),
    abs(low[t]  - close[t-1])
)
```

**ATR:** use Wilder smoothing over `n` periods. Pin the initialization convention in tests. Stop levels must use ATR known at the signal candle close, never ATR calculated with future data.

**EMA:** use one fixed, documented EMA implementation. The `EMA[t]` value is only computed from candles at or before `t`.

**RSI:** use Wilder's average gains and losses. If average loss is zero, define RSI as 100; if average gain and average loss are both zero, define a documented neutral value (use 50).

**Bollinger Bands:**

```text
middle[t] = rolling_mean(close, n)[t]
std[t]    = rolling_std(close, n, ddof=0)[t]
upper[t]  = middle[t] + k * std[t]
lower[t]  = middle[t] - k * std[t]
```

Use `ddof=0` explicitly to avoid library-default ambiguity.

**Donchian levels:** exclude the current candle from breakout/exit reference levels. For a lookback `n`:

```text
prior_high_n[t] = max(high[t-n : t])  # bars t-n through t-1 only
prior_low_n[t]  = min(low[t-n : t])   # bars t-n through t-1 only
```

Implement the shifts explicitly, e.g. rolling extreme followed by `shift(1)`. A test must prove that changing candle `t`'s high does not change `prior_high_n[t]`.

### 3.3 Warm-up and unavailable features

- Do not trade while any required indicator is null, infinite, or not sufficiently warmed up.
- Initial minimum warm-up: at least `5 * longest EMA period` completed candles for that symbol/timeframe, unless indicator-specific tests prove a different burn-in is adequate. Exclude warm-up bars from performance metrics.
- No backfilling future indicator values into earlier bars.
- Store feature values used for every signal so a signal can be reproduced and audited.

---

## 4. Strategy A — Trend-following breakout (baseline V0.1)

### 4.1 Hypothesis

After a market has established an uptrend, a close above a previous rolling high may indicate continuation. The trend filter is intended to avoid taking every breakout in a downtrend. The hypothesis fails if breakouts are mostly false, the strategy buys late, costs consume the move, or returns depend on a small number of outlier trades.

### 4.2 Parameters

Use separate configurations by timeframe. These are **fixed starting parameters**, not the result of optimisation.

| Parameter | `1h` baseline | `4h` baseline | Meaning |
|---|---:|---:|---|
| `ema_fast_period` | 50 | 20 | Faster trend EMA |
| `ema_slow_period` | 200 | 100 | Slow regime EMA |
| `breakout_lookback` | 24 | 20 | Previous bars used for breakout high |
| `exit_channel_lookback` | 12 | 10 | Previous bars used for channel exit |
| `atr_period` | 14 | 14 | ATR calculation period |
| `initial_stop_atr_multiple` | 2.0 | 2.0 | Initial stop distance below entry |
| `max_entry_gap_atr` | 0.5 | 0.5 | Maximum allowed next-open gap above signal close, in signal-time ATR |
| `cooldown_after_stop_bars` | 3 | 3 | Same-symbol bars blocked after a stop exit |

`ema_fast_period`, `ema_slow_period`, breakout lookback, exit lookback, and ATR multiple must be config values and part of experiment identity. Do not silently change them per symbol after seeing results.

### 4.3 Long-entry signal at completed bar `t`

An entry candidate exists only when **all** conditions below are true:

1. There is no open position for this strategy, symbol, timeframe, and paper/backtest account.
2. All data-quality and risk preconditions pass.
3. Required indicators are ready.
4. `close[t] > EMA_slow[t]`.
5. `EMA_fast[t] > EMA_slow[t]`.
6. `close[t] > prior_high_breakout_lookback[t]`.
7. The symbol is not in a cooldown period after a stop exit.
8. No other entry for the same strategy/symbol/timeframe/candle/version was already emitted (idempotency).

If any condition fails, do not create an entry order. Record the failed conditions for explainability.

**Signal-time breakout level:** `prior_high_breakout_lookback[t]`.

The strategy does not use current-bar `high[t]` in the breakout threshold. A wick above the previous high that closes below or at that high does not qualify.

### 4.4 Entry execution at the next bar open

A `BUY` emitted at close `t` is an **approved entry intent for the next bar**, not a claim that a position has already been filled.

At the next valid bar `t+1`:

1. Cancel if the next bar is missing, malformed, non-final when it should be final, or not the expected next interval. Do not shift the order silently to a much later open.
2. Recheck risk using the current equity/cash/positions at execution time.
3. Let `O = open[t+1]` and `ATR_signal = ATR[t]`.
4. Cancel if `O < prior_high_breakout_lookback[t]`. This guards against a breakout that has already failed by the next open.
5. Cancel if `O > close[t] + max_entry_gap_atr * ATR_signal`. This avoids chasing a large gap above the signal close.
6. Otherwise, calculate entry fill after configured buy-side slippage:

   ```text
   entry_fill = O * (1 + slippage_rate_entry)
   ```

7. Establish the initial stop:

   ```text
   stop_price = entry_fill - initial_stop_atr_multiple * ATR_signal
   ```

8. Validate `0 < stop_price < entry_fill`; size the position using Section 7 risk rules.
9. If sizing leaves quantity below the configured exchange minimum, required minimum notional, cash, exposure, or risk constraints, cancel and record the reason.
10. If accepted, simulate the buy fill and entry fee at this bar's open. Create the protective stop immediately. The current entry bar is eligible to hit the stop using its low; see Section 6 for processing order.

The gap rules and exact parameter values must be tested and configured. If they eliminate nearly all signals on a particular timeframe, report that fact rather than relaxing them after inspecting the final holdout.

### 4.5 Exit rules

A long position exits on the **first** applicable rule:

**Exit A1 — protective stop:**
- The initial stop is fixed for V0.1.
- If a candle opens at or below the stop, assume the sell trigger can only execute at the open adjusted adversely for sell-side slippage, not at the more favourable stop price.
- Otherwise, if the candle's low touches or crosses the stop, simulate a stop fill at the stop price adjusted adversely for sell-side slippage.

**Exit A2 — Donchian close exit:** at candle close `t`, if

```text
close[t] < prior_low_exit_channel[t]
```

schedule exit at the next valid bar open. `prior_low_exit_channel[t]` excludes bar `t`.

**Exit A3 — slow-trend failure:** at candle close `t`, if

```text
close[t] < EMA_slow[t]
```

schedule exit at the next valid bar open.

Stop execution takes precedence over close-based exit intents. If both A2 and A3 are true, create one exit intent with both reasons recorded. Once an exit is pending, do not create a duplicate exit order.

### 4.6 No pyramiding / re-entry

- Maximum one open position for this strategy configuration per symbol.
- Do not add to an existing position even if another breakout appears.
- After a stop fills during bar `k`, block entry-signal evaluation at the closes of bars `k+1` through `k+cooldown_after_stop_bars`, inclusive. With the default value `3`, signals are blocked at the next three bar closes; the earliest new signal may be evaluated at the close of bar `k+4`. This convention must be covered by a unit test.
- After a non-stop exit, a new entry is allowed only when a later completed candle produces a new independent signal.

### 4.7 Expected failure modes

- Sideways/choppy markets can produce repeated failed breakouts.
- The strategy may enter after much of a move has already occurred.
- Trend filters can be late, causing delayed entries/exits.
- Costs and gap/cancellation rules can eliminate a modest historical edge.
- Results may be concentrated in a few large trend trades and fail to generalise.

These failure modes must be discussed in reports; do not add new filters just to hide them without treating each change as a new experiment.

---

## 5. Strategy B — Trend-filtered mean reversion (baseline V0.1)

### 5.1 Hypothesis

During a broader uptrend, a sharp short-term pullback that closes back inside the lower Bollinger Band and has RSI recover from below 30 may revert toward its moving average. The trend filter is intended to avoid indiscriminately buying oversold prices in persistent downtrends.

This candidate is expected to have a different trade distribution from Strategy A. It may underperform badly in strong sell-offs or when price remains below the mean. It must be tested separately; do not combine its trades with Strategy A during initial evaluation.

### 5.2 Parameters

| Parameter | `1h` baseline | `4h` baseline | Meaning |
|---|---:|---:|---|
| `ema_slow_period` | 200 | 100 | Long-term regime filter |
| `ema_slope_lookback` | 20 | 5 | Compare current EMA with its older value |
| `bb_period` | 20 | 20 | Bollinger lookback |
| `bb_stddev` | 2.0 | 2.0 | Band width multiplier |
| `rsi_period` | 14 | 14 | RSI period |
| `rsi_oversold` | 30 | 30 | RSI must have been below this threshold |
| `rsi_recovery` | 30 | 30 | RSI must cross back to this threshold or above |
| `atr_period` | 14 | 14 | ATR period |
| `initial_stop_atr_multiple` | 1.5 | 1.5 | Initial stop distance below entry |
| `max_holding_bars` | 20 | 12 | Maximum bar count held; 20 hours on 1h, 48 hours on 4h |
| `cooldown_after_stop_bars` | 3 | 3 | Same-symbol bars blocked after stop exit |

All values are parameters in the experiment configuration. `max_holding_bars` is a safety/time exit, not a claim that the ideal holding period is known.

### 5.3 Long-entry signal at completed bar `t`

An entry candidate exists only if all the following are true:

1. There is no open position for this strategy/symbol/timeframe/account.
2. Data quality, indicators, and risk preconditions pass.
3. Uptrend regime at candle `t`:

   ```text
   close[t] > EMA_slow[t]
   EMA_slow[t] > EMA_slow[t - ema_slope_lookback]
   ```

4. The previous completed candle was oversold and below its lower band:

   ```text
   RSI[t-1] < rsi_oversold
   close[t-1] < lower_band[t-1]
   ```

5. The current completed candle confirms recovery:

   ```text
   RSI[t] >= rsi_recovery
   close[t] > lower_band[t]
   close[t] > open[t]
   ```

6. No cooldown is active and no duplicate entry intent exists for the idempotency key.

This is a deliberately exact version of the idea. Do not change it in implementation to “RSI is low” or to a visual/manual condition. Any alternative should receive a new strategy version and experiment ID.

### 5.4 Entry execution

- Signal generation occurs at candle close `t`; execution is requested for next valid bar open `t+1`.
- If the next candle is invalid/missing, cancel the entry rather than pretending it filled.
- Recheck data, cash, total open risk, exposure, cooldown, and other risk limits immediately before simulated fill.
- Apply configured buy-side slippage:

  ```text
  entry_fill = open[t+1] * (1 + slippage_rate_entry)
  stop_price = entry_fill - 1.5 * ATR[t]
  ```

- `ATR[t]` is the ATR computed at the signal close, before the entry bar.
- Reject invalid stops, insufficient quantities, insufficient cash, or any risk-control failure.
- Once filled, activate the protective stop immediately; the entry candle's low can hit the stop.

No entry gap condition is required for Strategy B in V0.1, but a gap filter may be evaluated only as a separately versioned experiment, not added after inspecting final holdout results.

### 5.5 Exit rules

Exit on the first applicable condition:

**Exit B1 — protective stop:** same stop/gap rules as Strategy A.

**Exit B2 — return to mean:** at completed candle `t`, if

```text
close[t] >= middle_band[t]
```

schedule exit at next valid bar open.

**Exit B3 — momentum recovery:** at completed candle `t`, if

```text
RSI[t] >= 55
```

schedule exit at next valid bar open.

**Exit B4 — time stop:** count the entry bar as holding bar number 1. If the position remains open at the close of holding bar `max_holding_bars` and no earlier exit has happened, schedule an exit for the next valid bar open. Store `MAX_HOLDING_PERIOD` as the reason. For example, if filled at the open of bar `e` and `max_holding_bars = 20`, trigger the time-stop intent at the close of bar `e+19`, then fill at the open of bar `e+20` if valid.

- Protective stop takes precedence over close-based exit signals.
- If B2 and B3 happen together, create one exit intent with both reasons.
- At most one exit intent may be pending per position.
- No partial take-profit and no trailing stop in V0.1.

### 5.6 Expected failure modes

- RSI/Bollinger signals can occur repeatedly during sharp sell-offs; the uptrend filter may not react quickly enough.
- Price may never return to the middle band before hitting the stop or time limit.
- A short-horizon average can be a poor profit target in a strong trending market.
- More frequent trades can cause fees/slippage to consume small gains.
- The exact recovery condition may be too restrictive and generate too few trades.

A low trade count is not permission to relax rules after looking at holdout performance. Report `INSUFFICIENT_EVIDENCE` when the sample is inadequate.

---

## 6. Execution model shared by both strategies

The same strategy logic must be used in backtest and paper mode. Only the data/execution adapter should differ.

### 6.1 Processing order for every completed candle

For each symbol/timeframe, process bars in chronological order. The simulator's order of events is:

1. **At bar open:** process exit intents created at the previous bar close using this open and the configured sell-side slippage/fee assumptions.
2. **At bar open:** process pending entry intents created at the previous bar close, including gap/validity/risk rechecks. Entries must not be filled on the signal candle's close.
3. **During the bar:** check active protective stops for all positions open during this bar, including a position just entered at the open. Use `open` and `low` with the rules below.
4. **At bar close:** for positions still open, evaluate close-based exit rules and create at most one exit intent for the next bar.
5. **At bar close:** for symbols that are flat and not in cooldown, evaluate entry conditions and create at most one entry intent for the next bar.
6. Persist portfolio valuation, decisions, orders/fills, fees, and reasons. Running the same event twice must not duplicate anything.

This event ordering must be implemented explicitly, not left to accidental ordering of dataframe operations.

### 6.2 Stop execution using OHLC candles

For a long position with stop price `S`:

- If `open <= S`, trigger a gap stop and fill using `open * (1 - sell_slippage_rate)`. Do **not** fill at `S` if the open is worse.
- Else if `low <= S`, trigger a stop and fill using `S * (1 - sell_slippage_rate)`.
- Else, the stop is not triggered by that candle.
- Charge exit fee on the resulting sell notional.
- Stop exits take precedence over close-based exit signals.
- If the model is later extended to use profit targets and both a stop and target are touched in one candle, assume the adverse/stop outcome first unless finer-grained data can establish the order.

OHLC candles do not reveal the exact path inside a bar. The model must document this limitation and avoid selecting the favourable path after observing results.

### 6.3 Fees and slippage defaults

Use explicit configurable rates. Initial placeholder assumptions for research (not a claim about any specific exchange or the user's account):

```yaml
costs:
  fee_rate_per_side: 0.001       # 10 basis points per side; replace with actual venue/account fee schedule
  slippage_rate_per_side: 0.0005 # 5 basis points per side for base scenario
  stress_slippage_rates: [0.001, 0.002] # 10 and 20 bps per side sensitivity cases
```

Run a sensitivity matrix that at minimum includes the base case and higher-cost cases. Report per-side fees, per-side slippage, total fees, estimated slippage, gross PnL, and net PnL. Do not use zero costs as the headline result. If a chosen exchange/account has different fees, put the verified fee schedule in config and retain the prior assumptions as historical experiment metadata.

### 6.4 Cash, fees, fills, and PnL

For a buy:

```text
buy_fill_price = reference_price * (1 + buy_slippage_rate)
buy_notional   = quantity * buy_fill_price
entry_fee      = buy_notional * fee_rate_per_side
cash_after     = cash_before - buy_notional - entry_fee
```

For a sell:

```text
sell_fill_price = execution_reference_price * (1 - sell_slippage_rate)
sell_notional   = quantity * sell_fill_price
exit_fee        = sell_notional * fee_rate_per_side
cash_after      = cash_before + sell_notional - exit_fee
```

The simulator must choose exactly one place to apply slippage; do not apply it both to reference prices and again elsewhere. Use Decimal or a tested consistent precision policy for money/quantities. Do not round position quantity upward beyond a risk or cash cap.

```text
gross_pnl = quantity * (sell_reference_before_costs - buy_reference_before_costs)
net_pnl   = sell_notional - exit_fee - buy_notional - entry_fee
```

The report must clearly define whether `gross_pnl` uses unadjusted reference prices. Fees and slippage must reconcile with fills and account equity.

### 6.5 Missing data and order state

- Never fill an order using a missing or invalid bar.
- If an entry's immediate next bar is missing/invalid, cancel the entry and record `ENTRY_CANCELLED_DATA_GAP`.
- If an exit intent is pending and the next expected bar is invalid, keep the position marked as open, raise a data-quality warning, and execute the exit at the first valid executable price available in paper simulation; record the delay and gap. In offline backtest, exclude or invalidate that test segment instead of quietly skipping the event.
- In paper mode, stale/invalid market data blocks new entries and raises an alert. Do not pretend that an unavailable feed has executed an exit.

---

## 7. Independent risk engine and position sizing

Risk rules run after a strategy produces a candidate and before an entry is approved. A risk block must produce `NO_TRADE` with an explicit reason code. Risk controls cannot be disabled or overridden by a strategy.

### 7.1 Initial simulation risk configuration

These are cautious starting defaults to test, not assurances of safety:

```yaml
risk:
  risk_per_trade_pct: 0.005              # 0.5% of current equity
  max_portfolio_open_risk_pct: 0.010     # 1.0% across all open positions
  max_position_notional_pct: 0.50        # 50% of current equity per position
  max_gross_exposure_pct: 0.90           # 90% of equity across spot positions
  max_drawdown_pct: 0.15                 # pause new entries at 15% peak-to-trough drawdown
  max_open_positions: 2                  # portfolio-wide; at most one per symbol/config account
  cooldown_after_stop_bars: 3
  allow_leverage: false
  allow_short: false
  allow_pyramiding: false
```

The virtual starting balance may be `10,000 USDT` for reproducible testing; this is a simulator value only. Always report it with results.

### 7.2 Position-size formula

At the next executable open, after gap checks and before entry fill:

1. `equity` = current cash plus the current market value of open positions, using only current/available prices.
2. `risk_budget = equity * risk_per_trade_pct`.
3. Estimate the buy fill and stop level using the strategy's rule and signal-time ATR.
4. Estimate a conservative stop execution price after sell-side slippage.
5. Compute estimated loss per unit including price distance and expected entry/exit fees:

   ```text
   expected_entry_fill = next_open * (1 + buy_slippage_rate)
   planned_stop       = expected_entry_fill - stop_atr_multiple * ATR_at_signal
   expected_stop_fill = planned_stop * (1 - sell_slippage_rate)

   estimated_loss_per_unit =
       expected_entry_fill - expected_stop_fill
       + expected_entry_fill * fee_rate_per_side
       + expected_stop_fill * fee_rate_per_side

   raw_qty_by_risk = risk_budget / estimated_loss_per_unit
   ```

6. Independently calculate quantity caps:

   ```text
   max_qty_by_position_notional = equity * max_position_notional_pct / expected_entry_fill
   max_qty_by_cash = available_cash / (expected_entry_fill * (1 + fee_rate_per_side))
   max_qty_by_gross_exposure = remaining_gross_exposure_usdt / expected_entry_fill
   max_qty_by_open_risk = remaining_open_risk_budget_usdt / estimated_loss_per_unit

   final_qty = min(
       raw_qty_by_risk,
       max_qty_by_position_notional,
       max_qty_by_cash,
       max_qty_by_gross_exposure,
       max_qty_by_open_risk
   )
   ```

7. Apply symbol/exchange quantity precision and minimum notional rules by rounding **down**. If the resulting quantity violates minimums, cancel the trade instead of rounding up.
8. Verify again that estimated total open risk, gross exposure, position notional, and cash after fees remain within limits.
9. Log every input and intermediate value so sizing can be reproduced.

If any denominator is zero/negative, stop is not below entry, price is invalid, equity is not positive, or any required risk/cost config is missing, block the entry.

### 7.3 Portfolio-level controls

- BTC and ETH positions share one portfolio risk budget in any combined portfolio simulation. They must not be treated as independent full-equity accounts and then naively added together.
- BTC and ETH can be highly correlated. V0.1 must use shared gross exposure/open-risk caps and no leverage; do not assume diversification simply because two tickers are held. A rolling correlation report may be added for monitoring, but it must not be used as an untested dynamic sizing signal.
- Maximum one position per symbol for the active production-paper strategy. During research, strategy comparisons run in **separate virtual accounts** so conflicting strategies do not interfere with each other's state.
- No martingale, no doubling after a loss, no automatic risk increase after a win streak, no averaging down, no borrowing, and no shorting.
- Do not enter if the stop distance is not valid or costs mean the minimum order cannot be executed within risk limits.

### 7.4 Drawdown circuit breaker

Track the high-water mark of daily marked-to-market portfolio equity. Drawdown is:

```text
drawdown = (current_equity - equity_high_water_mark) / equity_high_water_mark
```

If drawdown breaches `-max_drawdown_pct`:

- set `ENTRY_PAUSED_DRAWDOWN`;
- block all new entries and alert the user;
- continue to evaluate risk-reducing exits when data is valid;
- require explicit manual reset in paper mode after the incident has been reviewed;
- do not reset the high-water mark merely because a new run starts.

This circuit breaker cannot guarantee the maximum realised loss because price gaps, missing data, and execution uncertainty can cause worse outcomes.

### 7.5 Other hard blocks and reason codes

At minimum, support these machine-readable reason codes:

```text
DATA_NOT_READY
DATA_GAP
STALE_MARKET_DATA
INDICATOR_WARMUP
NO_ENTRY_SETUP
POSITION_ALREADY_OPEN
COOLDOWN_ACTIVE
ENTRY_GAP_TOO_LARGE
BREAKOUT_FAILED_AT_NEXT_OPEN
INVALID_STOP
INSUFFICIENT_CASH
BELOW_MIN_NOTIONAL
POSITION_NOTIONAL_LIMIT
GROSS_EXPOSURE_LIMIT
OPEN_RISK_LIMIT
MAX_OPEN_POSITIONS
DRAWDOWN_CIRCUIT_BREAKER
INVALID_RISK_CONFIG
DUPLICATE_IDEMPOTENCY_KEY
```

Do not use a generic `ERROR` when a more specific reason is known.

---

## 8. Decision semantics and state machine

### 8.1 Public action values

| Action | Meaning | Position state |
|---|---|---|
| `BUY` | Strategy setup passed and risk engine approved an entry intent for the next executable bar; not yet a fill | Flat; entry pending |
| `HOLD` | Existing position remains open and there is no exit intent | Position open |
| `EXIT` | Existing position has an exit intent or protective stop was triggered | Position open until simulated fill is confirmed |
| `NO_TRADE` | No entry setup exists, a risk rule blocked an entry, or data/operations are unsafe | Usually flat; reason required |

When there is no position and no setup, use `NO_TRADE` with `NO_ENTRY_SETUP`; do not emit `HOLD` just to imply inactivity. When risk blocks a valid strategy setup, emit `NO_TRADE` and preserve the candidate strategy conditions plus all block reasons.

### 8.2 Position states

Use explicit states, at minimum:

```text
FLAT
ENTRY_PENDING
OPEN
EXIT_PENDING
COOLDOWN
ENTRY_PAUSED
```

State transitions must be persistent and recoverable after application restart. The strategy must not infer its state solely from the most recent signal record.

### 8.3 Decision payload

Every decision must be persistable as JSON with stable field names. Example schema (prices/values here are placeholders only):

```json
{
  "decision_id": "stable-id",
  "generated_at_utc": "2026-01-01T12:00:00Z",
  "signal_candle_close_utc": "2026-01-01T12:00:00Z",
  "symbol": "BTC/USDT",
  "timeframe": "1h",
  "mode": "BACKTEST_OR_PAPER",
  "strategy": {
    "name": "trend_breakout",
    "version": "0.1.0",
    "config_hash": "hash-of-effective-config"
  },
  "action": "BUY",
  "execution_status": "PENDING_NEXT_OPEN",
  "reason_codes": ["TREND_FILTER_PASSED", "CLOSE_BREAKOUT_CONFIRMED"],
  "features": {
    "close": null,
    "ema_fast": null,
    "ema_slow": null,
    "atr": null,
    "breakout_level": null
  },
  "entry": {
    "earliest_execution": "NEXT_VALID_BAR_OPEN",
    "reference_price": null,
    "estimated_fill_price": null
  },
  "stop_loss_price": null,
  "position_sizing": {
    "equity_usdt": null,
    "risk_budget_usdt": null,
    "estimated_loss_per_unit_usdt": null,
    "quantity": null,
    "notional_usdt": null,
    "estimated_entry_fee_usdt": null,
    "estimated_stop_loss_usdt": null
  },
  "risk": {
    "status": "APPROVED",
    "checks_passed": [],
    "checks_failed": []
  },
  "data": {
    "quality_status": "VALID",
    "last_candle_final": true
  }
}
```

Implement strict schema validation. Fields must be `null` when genuinely unavailable; do not fill unknown values with zero. `BUY` must never mean the trade definitely filled. After the next open, append a separate order/fill event and update execution status.

### 8.4 Conflict handling

- In the first research release, each strategy/version/symbol/timeframe is evaluated in an isolated account. Never merge Strategy A and B results into one equity curve unless a separate portfolio-allocation algorithm has been specified and tested.
- For a single active paper portfolio, configure one approved strategy version per symbol/timeframe. If multiple strategies are later combined, define explicit arbitration and capital allocation as a new experiment. Do not let `BUY` from one strategy cancel `EXIT` from another by accidental execution order.
- `EXIT` and safety controls take priority over new entries for the same position/account.

---

## 9. Optional multi-timeframe variant (not part of the baseline)

A variant that uses completed `4h` trend context to filter `1h` signals may be tested **only after the independent 1h and 4h baselines are working**.

Example variant for Strategy A:

```text
1h breakout conditions must pass as specified in Strategy A, AND
latest fully completed 4h close > 4h EMA_slow, AND
4h EMA_fast > 4h EMA_slow.
```

Rules:

1. At a 1h decision timestamp, join only the most recent `4h` candle whose close time is less than or equal to the decision timestamp. Never join a 4h candle that is still forming.
2. Use as-of joins with an explicit close timestamp and unit tests that simulate a 1h decision at times before and after a 4h close.
3. Give the variant a new strategy name/version, e.g. `trend_breakout_mtf_0.1.0`.
4. Test whether the added filter improves out-of-sample net results or reduces drawdown enough to justify reduced trade count; do not assume higher-timeframe filters help.
5. Never retroactively apply a newly discovered filter to old results without rerunning the entire experiment and recording a new version.

Do not build a multi-strategy ensemble, use ML, or search a huge parameter grid in V0.1.

---

## 10. Research protocol and trading-edge evaluation

### 10.1 Experiment identity

Every experiment record must include:

```text
experiment_id
strategy name and version
symbol and timeframe
complete effective parameter configuration + hash
exchange/source and data snapshot/version/hash
start/end timestamps and timezone
warm-up and excluded data ranges
entry/exit fill model
fee and slippage assumptions
initial equity and risk configuration
code commit/hash and dependency-lock version
chronological split boundaries
metrics and promotion status
notes on any changes made after results were viewed
```

Store every attempted configuration, including failed experiments. Do not delete losing experiments from the research log.

### 10.2 Benchmarks

For the exact same dates, initial equity, and cost assumptions where applicable, compare against:

1. **Cash / no-trade benchmark:** keeps capital in USDT; provides an absolute baseline.
2. **Buy-and-hold BTC:** spot BTC bought at the start, adjusted for the chosen cost model.
3. **Buy-and-hold ETH:** spot ETH bought at the start, adjusted for the chosen cost model.
4. **Optional simple trend baseline:** a fixed, transparent baseline with no broad optimisation.

For a combined portfolio, specify allocation before running. A fully invested buy-and-hold portfolio and a strategy that often stays in cash have different exposure; report exposure, volatility, and drawdown together rather than presenting raw return alone.

### 10.3 Metrics

Every run must report, at minimum:

- gross return and net return after fees/slippage;
- annualised return only when the calculation is appropriate and assumptions are documented;
- maximum drawdown and drawdown duration;
- trade count, win rate, average win, average loss, median trade, average/median holding duration;
- average net expectancy per trade and profit factor, including a clear definition;
- total fees and estimated slippage as amounts and as a share of gross profits/losses;
- exposure (% of time invested) and turnover;
- Sharpe and Sortino with frequency and assumptions identified;
- results by BTC vs ETH, by `1h` vs `4h`, by calendar/market period, and by walk-forward window;
- largest winning/losing trade and share of total net profit attributable to the largest winners;
- baseline vs stressed costs;
- number of candidate entries blocked by each risk/data gate.

No single metric should determine promotion. Win rate alone is not a measure of profitability.

### 10.4 Chronological split

Use chronological splits; never random-shuffle time series:

- **Development:** 60% earliest period. Use to debug and investigate the predeclared hypotheses.
- **Validation:** next 20%. Use to check the frozen baseline and a small, documented set of sensitivity variants.
- **Final holdout:** latest 20%. Do not inspect for iterative tuning. Run once after strategy/version/config are frozen.

If history or sample size is too small for these proportions, use defensible date-based splits and document why. If the final holdout is inspected and then used to change rules, label it `CONTAMINATED` and reserve a future untouched period. Warm-up indicators may use earlier history only if the feature values available at the test start are generated causally; performance metrics begin at the relevant test start.

### 10.5 Walk-forward

Initial walk-forward protocol, subject to data availability:

- use an expanding or rolling training window of 24 months;
- evaluate the next 3 months as a test window;
- advance by 3 months and repeat;
- never use a test window to select parameters for that same window;
- report every window, including losing or low-trade-count windows.

If there is insufficient history or there are too few trades, report that limitation and mark the strategy `INSUFFICIENT_EVIDENCE`. Do not label it validated.

### 10.6 Robustness checks

For each baseline, run a **small predeclared sensitivity set**, not a giant optimizer. Examples:

**Strategy A:**
- breakout lookback: baseline plus nearby values (e.g. 18, 24, 30 on 1h; 15, 20, 25 on 4h);
- exit lookback: baseline and nearby values;
- stop multiple: 1.5, 2.0, 2.5 ATR;
- base and stressed slippage scenarios.

**Strategy B:**
- RSI trigger threshold around baseline (e.g. 25, 30, 35) and recovery threshold around baseline (e.g. 30, 35);
- stop multiple: 1.25, 1.5, 2.0 ATR;
- time stop: baseline and one shorter/longer variant;
- base and stressed slippage scenarios.

These are examples of a predeclared, limited robustness matrix. Freeze the exact matrix before running validation/holdout. Do not choose the best parameter from the final holdout. Assess whether neighbouring choices are broadly plausible or whether performance exists only at one narrow setting.

### 10.7 Provisional screening labels

The evaluation module may assign these labels; it must show the failed/passed reasons:

- `RESEARCH_ONLY`: implementation and basic backtest exist, but no credible out-of-sample evidence yet.
- `INSUFFICIENT_EVIDENCE`: incomplete/low-quality data, too few closed out-of-sample trades, insufficient walk-forward windows, or conflicting evidence.
- `REJECTED`: meaningful negative net expectancy, unacceptable drawdown/risk, strong dependence on a few outlier trades, severe cost sensitivity, or clear backtest defects.
- `PAPER_CANDIDATE`: only if all required data, accounting, bias, out-of-sample, walk-forward, and robustness checks are acceptable for further paper testing.

Provisional screening guardrails to configure (not universal statistical laws):

1. At least 30 closed out-of-sample trades per evaluated configuration as a **minimum screening floor**, with a preference for substantially more. Fewer than 30 means `INSUFFICIENT_EVIDENCE`, not automatic rejection.
2. Net out-of-sample expectancy must be positive under the base cost assumption.
3. A majority of usable walk-forward windows should be positive after costs; show the actual count and distribution.
4. Drawdown must remain within the predeclared risk tolerance and should be compared with benchmarks at similar exposure.
5. Stressed costs must not immediately erase the entire edge without a clear explanation; if they do, the strategy is fragile.
6. Results must not depend almost entirely on one unusual winner. Report the sensitivity with the largest winner removed as a diagnostic, not as the official primary result.
7. There must be no unresolved data leakage, accounting discrepancy, or look-ahead finding.

Passing these gates means **continue to paper trading**, not “profitable,” “safe,” or “ready for live trading.” Real market regimes can change and future fills can differ from simulations.

---

## 11. Paper-trading protocol

### 11.1 Start condition

Paper trading may start only with a frozen candidate configuration and passing code/data/accounting tests. Do not continue tuning on the same paper results and still describe them as independent confirmation.

### 11.2 Behaviour

- Run only `PAPER` mode. Never configure trade-enabled API credentials; public market data is sufficient.
- Use the same strategy, features, decision, and risk code as research. Only market-data and execution adapters differ.
- Evaluate only on completed `1h` and `4h` bars. Log decision timestamps and when the process actually received each bar.
- Maintain a virtual USDT balance, positions, fills, fees, slippage estimate, stop levels, equity, drawdown, pending intents and circuit-breaker state.
- Persist state so restart does not create duplicate entries or lose a stop/position.
- Reconcile decisions against a retrospective backtest on the same timestamp range and frozen config.

### 11.3 Paper duration and review

Run for at least 4–8 weeks as an **operational shakedown**, then assess whether the observed sample is sufficient for the strategy's trade frequency. This duration is not a guarantee of statistical evidence; a slower 4h strategy may need much longer to produce a useful number of trades.

Review at minimum:

- missed/duplicate candles and duplicate signals;
- feature values and signal timing;
- expected vs simulated fills, fees, slippage assumptions and gaps;
- state recovery after process restart;
- number and reason for risk-blocked entries;
- paper net results, drawdown and trade count vs frozen backtest expectations.

A few profitable paper weeks do not establish a durable edge. Operational correctness and strategy performance are separate findings.

---

## 12. Required tests and deterministic examples

Every rule below needs unit or integration tests. Include synthetic data fixtures so tests do not depend on an exchange being available.

### 12.1 Strategy A tests

1. If `close == prior_high_lookback`, no breakout; strict `>` is required.
2. If `close > prior_high_lookback` but `close <= EMA_slow`, no entry.
3. If `close > prior_high_lookback` but `EMA_fast <= EMA_slow`, no entry.
4. If the current candle's high changes but all previous highs remain unchanged, the current threshold `prior_high_lookback[t]` must not change.
5. If the next open is below the signal breakout threshold, cancel with `BREAKOUT_FAILED_AT_NEXT_OPEN`.
6. If the next open exceeds signal close plus `0.5 * ATR_signal`, cancel with `ENTRY_GAP_TOO_LARGE`.
7. If the entry bar's low reaches the new stop, the position must be stopped in that entry bar with the configured conservative fill.
8. A close below the previous exit-channel low creates one exit intent for the following open; it does not fill at that same close.
9. If a stop and close exit condition both apply, only one exit occurs and stop execution takes priority.
10. A stop exit starts the cooldown; no new entry is allowed inside its defined bars.

### 12.2 Strategy B tests

1. An RSI value below 30 alone does not create a signal if price has not closed below the previous lower band.
2. A previous candle below the band does not create a signal unless current RSI recovers to at least 30, current close is back above the lower band, and current close exceeds current open.
3. A signal is blocked if `close <= EMA_slow`.
4. A signal is blocked if `EMA_slow[t] <= EMA_slow[t - slope_lookback]`.
5. A close at/above the middle band creates a next-open exit intent, not a same-close fill.
6. RSI at/above 55 creates a next-open exit intent.
7. The time exit occurs according to a single tested counting convention; no off-by-one difference between backtest and paper mode.
8. Stop exit takes precedence over the recovery/mean/time exit if triggered during the same candle.

### 12.3 Risk/accounting tests

1. More than `risk_per_trade_pct` estimated loss-to-stop is not allowed after rounding and estimated costs.
2. Total open risk including a candidate must never exceed the portfolio cap.
3. BTC and ETH share cash, gross exposure and open-risk budgets in a combined account.
4. Insufficient cash, drawdown pause, invalid stop, stale data and missing config each produce the expected block reason.
5. Fees and slippage are charged exactly once per side.
6. Increasing cost assumptions cannot improve a long-only strategy's net result when trades/fills otherwise remain identical.
7. If both stop and profit target logic are ever added and both are touched within one OHLC bar, the configured conservative outcome wins. (No profit target is used in these V0.1 strategies.)
8. A repeated run on the same data and config yields identical signals, fills, equity and metrics.
9. Restarting paper mode restores positions/pending orders/cooldown/circuit-breaker state without duplicate trades.
10. A 1h MTF test, if implemented, cannot access a 4h candle before its close time.

### 12.4 Data-leakage regression tests

- Use a fixture with a deliberately dramatic future price spike; earlier signals and features must not change when future bars are appended.
- Change future candles one-by-one and assert all historical decisions before those candles are unchanged.
- Verify all rolling maxima/minima used as thresholds are shifted to exclude the current bar.
- Verify signal time precedes execution time.
- Verify the final holdout cannot be used in a parameter-selection function.

---

## 13. Reporting outputs

Every backtest produces machine-readable artefacts plus a human-readable Markdown or HTML report.

### 13.1 Required files per run

```text
reports/<experiment_id>/
├── summary.md
├── metrics.json
├── config.yaml
├── data_manifest.json
├── decisions.parquet
├── trades.csv
├── equity_curve.csv
├── drawdown.csv
├── monthly_returns.csv
├── walk_forward_windows.csv
├── cost_sensitivity.csv
├── robustness_matrix.csv
└── logs.txt
```

### 13.2 Summary report sections

1. Strategy, version, hypothesis, symbols and timeframe.
2. Date ranges and sample split boundaries.
3. Data quality and excluded/warm-up bars.
4. Full effective parameters and configuration hash.
5. Fee/slippage assumptions.
6. Net result, drawdown, expectancy, trade count, exposure, Sharpe/Sortino, benchmarks.
7. Per-symbol and per-timeframe results.
8. Walk-forward results and the full distribution (not only the aggregate).
9. Cost sensitivity and parameter robustness.
10. Largest-trade concentration diagnostic.
11. Failure modes, limitations, warnings and promotion label.
12. Explicit answer to: **Does the evidence justify further paper testing? What evidence is still missing?**

Do not make a chart the only output. If a chart is included, export the underlying values and generate the strategy's decision history independently from chart rendering.

---

## 14. Recommended configuration files

Keep baseline parameters in YAML/TOML/JSON, not hard-coded constants. Example shape:

```yaml
strategy:
  name: trend_breakout
  version: 0.1.0
  symbol: BTC/USDT
  timeframe: 1h
  parameters:
    ema_fast_period: 50
    ema_slow_period: 200
    breakout_lookback: 24
    exit_channel_lookback: 12
    atr_period: 14
    initial_stop_atr_multiple: 2.0
    max_entry_gap_atr: 0.5
    cooldown_after_stop_bars: 3

market:
  mode: spot
  direction: long_only
  allow_leverage: false
  allow_short: false

costs:
  fee_rate_per_side: 0.001
  slippage_rate_per_side: 0.0005

risk:
  risk_per_trade_pct: 0.005
  max_portfolio_open_risk_pct: 0.010
  max_position_notional_pct: 0.50
  max_gross_exposure_pct: 0.90
  max_drawdown_pct: 0.15
  max_open_positions: 2

execution:
  entry_fill: next_valid_bar_open
  close_signal_exit_fill: next_valid_bar_open
  stop_gap_policy: fill_at_open_when_open_beyond_stop
  ambiguous_intrabar_policy: stop_first
```

For `4h`, create another config with `timeframe: 4h` and its specified parameters. Do not let one configuration implicitly inherit a different timeframe's period values without storing the fully resolved configuration in the experiment output.

---

## 15. Implementation order

Implement in this order to limit debugging variables:

1. **Indicators and causal data pipeline:** validate candles; implement/test EMA, ATR, RSI, Bollinger Bands and shifted Donchian channels.
2. **Portfolio ledger:** cash, positions, fills, fees, mark-to-market equity, exposure and audit events.
3. **Execution simulator:** next-open fills, slippage/fees, stop gap model and same-bar stop processing.
4. **Strategy A only:** create decisions and trades for one symbol/timeframe; add unit tests.
5. **Metrics and benchmarks:** net PnL, drawdown, exposure and trade ledger reconciliation.
6. **Risk engine:** sizing, aggregate risk/exposure constraints, cooldown and drawdown breaker.
7. **Strategy B:** keep separate from A, isolated test account and distinct reports.
8. **BTC/ETH x 1h/4h matrix:** run all four configurations separately; do not merge results prematurely.
9. **Out-of-sample / walk-forward / cost sensitivity:** freeze baseline and predeclare the tests before looking at holdout results.
10. **Paper mode:** run only frozen candidates; compare real-time signal generation with the retrospective engine.
11. **Only then:** consider a dashboard, .NET integration, notifications or an app.

A completed step means tested and reproducible, not just that code exists.

---

## 16. Definition of done for this strategy specification

- [ ] Strategy A and Strategy B are implemented exactly as written and carry version identifiers.
- [ ] The same strategy logic is used for historical backtests and paper decisions.
- [ ] Each BTC/ETH x 1h/4h configuration has a separate report and experiment identity.
- [ ] No signals use unfinished candles or future values; leakage regression tests pass.
- [ ] Entries and close-based exits are filled no earlier than the next bar open.
- [ ] Stops are gap-aware, use conservative slippage and take precedence over close-based exits.
- [ ] Fees, slippage, cash, quantity, equity and PnL reconcile.
- [ ] Position sizing honours per-trade and aggregate risk after estimated costs.
- [ ] Strategy conflicts are avoided by isolated research accounts or an explicitly specified portfolio policy.
- [ ] Base/stressed cost and walk-forward reports exist.
- [ ] Final holdout is not repeatedly used for tuning.
- [ ] A candidate may remain `INSUFFICIENT_EVIDENCE` or be `REJECTED`; the system never forces a strategy to pass.
- [ ] Paper mode sends no real orders and uses no trade-enabled API credentials.

## 17. Final interpretation

This specification turns two trading ideas into deterministic algorithms that can be implemented and falsified. It does **not** establish that either has an edge. The appropriate outcome of research can be:

- one strategy merits further paper trading;
- both require more data/evidence;
- both are rejected under the tested assumptions; or
- the data/backtester has defects and no strategy result can yet be trusted.

All four are valid research outcomes. The goal is to build a trustworthy decision engine, not to manufacture a profitable-looking chart.
