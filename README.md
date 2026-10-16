# quant-trading (random-thought)

Personal research, backtesting and **paper-trading** engine for BTC/USDT and ETH/USDT spot swing
strategies on 1h and 4h candles.

> **No live trading.** This project never places real exchange orders and needs no trading API key.
> Historical and paper results do **not** guarantee future performance. A strategy that passes every
> test here is a hypothesis worth more paper testing — nothing more.

- Requirements: [`doc/algorithmic_trading_requirements.md`](doc/algorithmic_trading_requirements.md)
- Strategy rules: [`doc/STRATEGY_SPEC.md`](doc/STRATEGY_SPEC.md)
- Progress / status: [`PROGRESS.md`](PROGRESS.md)

## Setup

Requires [uv](https://docs.astral.sh/uv/) (Python 3.12 is pinned in `.python-version`).

```bash
uv sync --locked
```

```bash
uv run pytest
```

```bash
uv run quant-trading --help
```

`uv.lock` pins every dependency; `uv sync --locked` fails instead of silently resolving new versions.

## Workflow

Run all commands from the repository root. Each one reports what it changed.

**1. Fetch and validate data.** Uses Binance public candles and needs no key. Sync is incremental, so re-running it only fetches new closed candles.

```bash
uv run quant-trading data sync
```

```bash
uv run quant-trading data validate
```

`validate` writes an immutable, content-addressed manifest under `data/manifests/` and a snapshot under `data/snapshots/`, then prints per-dataset quality. Missing bars are reported and excluded, never filled. A dataset with too many missing bars is `REJECTED`, and backtests refuse to run on it.

**2. Backtest one configuration.**

```bash
uv run quant-trading backtest --strategy configs/strategies/trend_breakout_4h.yaml --symbols BTC/USDT --period development
```

- Passing one symbol uses an isolated virtual account. Passing `--symbols BTC/USDT ETH/USDT` uses one shared account, with a shared risk budget.
- `--period` accepts `development`, `validation` or `development+validation`.
- The final `holdout` additionally requires `--allow-holdout`. Use it only for the single frozen evaluation; every holdout access is recorded.

**3. Freeze the evaluation protocol, then evaluate on validation data.**

```bash
uv run quant-trading freeze-protocol
```

```bash
uv run quant-trading evaluate --strategy configs/strategies/trend_breakout_4h.yaml --symbols BTC/USDT
```

`evaluate` adds the following to the run report:
- cost sensitivity;
- the predeclared parameter-robustness matrix;
- rolling walk-forward windows;
- sub-period and regime tables;
- concentration and bootstrap results;
- a provisional screening label: `REJECTED`, `INSUFFICIENT_EVIDENCE` or `PAPER_CANDIDATE`.

It refuses to run if `configs/robustness.yaml`, `configs/evaluation.yaml` or a baseline strategy config changed after the protocol was frozen.

**4. Read a report.**

```bash
uv run quant-trading report --run-id <experiment_id>
```

```bash
uv run quant-trading research-summary
```

`research-summary` lists every evaluated configuration with its current label and the reasons for it.

**5. Freeze the candidates and run the single final holdout.**

```bash
uv run quant-trading freeze-candidates
```

```bash
uv run quant-trading evaluate --stage holdout --strategy configs/strategies/trend_breakout_4h.yaml --symbols BTC/USDT ETH/USDT
```

`freeze-candidates` records two things in the ledger: every validation `PAPER_CANDIDATE` and the holdout rules in `configs/holdout.yaml`. The holdout is single-use. It refuses any of these:
- a configuration that is not a frozen candidate;
- holdout rules that changed after the freeze;
- a second evaluation of the same candidate.

Split boundaries are frozen in `configs/splits.yaml`, so they do not drift as new data arrives. Data after the frozen `end` is a fresh future period.

**6. Paper trading (simulated only).** `configs/paper.yaml` lists the frozen candidates. Each one gets its own isolated virtual account.

```bash
uv run quant-trading paper
```

```bash
uv run quant-trading paper --loop
```

```bash
uv run quant-trading signals --latest
```

```bash
uv run quant-trading paper --report
```

- `paper` runs one cycle.
- `paper --loop` keeps running, polling every `poll_interval_seconds`.
- `signals --latest` prints the latest decision per symbol.
- `paper --report` prints the operations report, including the paper-vs-backtest comparison.
- `paper --reset-breaker <account> --note "..."` records a reviewed manual reset after a drawdown pause.

**Dashboard.** One command runs the paper loop in the background and serves a local, read-only page at http://127.0.0.1:8765:

```bash
caffeinate -i uv run quant-trading dashboard
```

- For each symbol the page shows what the frozen algorithm decided at the last closed candle, in plain Vietnamese:
  - **buy:** the entry price band, the size on the virtual account and the stop distance;
  - **hold:** the stop and the close level that would trigger an exit;
  - **sell**, **stay out** or **blocked by risk:** the conditions behind the decision.
- It also shows the virtual account against buy-and-hold, the simulated fills with realized P/L, the decision journal and alerts.
- The candidate's evidence note from `paper.yaml` stays visible next to the suggestions.
- The loop runs a cycle when a candle is due, after any failure, and at least every 15 minutes.
- `caffeinate -i` stops the Mac from idle-sleeping while the dashboard runs. If the Mac sleeps anyway (for example the lid is closed), the next cycle catches up on the missed candles.
- `--no-loop` serves the page only. `--port` (or `$PORT`) overrides `dashboard_port`.
- The server binds to 127.0.0.1 by default and has no endpoint that changes state. `/healthz` returns `ok`.
- `paper_start_utc` is pinned in `paper.yaml`. If `state/paper.sqlite` is lost, the next cycle rebuilds the same decisions, fills and equity from the candles; only operational logs (alerts, receive times) are lost. Tested in `integration/test_dashboard.py`.
- The suggestions restate the algorithm's decisions. They are not financial advice.

**Running 24/7 on Railway.** `Dockerfile` and `railway.toml` build a container that runs `deploy/start.sh`:

- `start.sh` points `data/` and `state/` at the volume mount (`$RAILWAY_VOLUME_MOUNT_PATH`) and starts the dashboard on `0.0.0.0:$PORT` behind Railway's proxy.
- Use one replica with a volume, in a non-US region: Binance blocks US IPs. The Singapore region is `asia-southeast1-eqsg3a`.
- The healthcheck is `/healthz`, and the restart policy is `ALWAYS`.
- On a fresh volume, the first cycle downloads the 4h history (about 20k candles per symbol). It then replays the paper account from the pinned start.

Local check of the same image:

```bash
docker build -t quant-paper . && docker run --rm -e PORT=9000 -p 127.0.0.1:9000:9000 -v qp:/app/var quant-paper
```

Paper mode:
- refuses to run if trade-capable credentials appear in the environment or in `.env`;
- uses only public data;
- labels every output `PAPER / SIMULATED`.

Each cycle deterministically replays the same engine used for backtests, starting from the paper start. Results are stored in `state/paper.sqlite`, keyed by idempotency key. Because of this:
- a restart never duplicates entries or exits and never loses a stop;
- a missed cycle is caught up on the next run;
- stale data, fetch failures, divergences and accounting errors raise alerts.

A signal at close `t` is recorded at once. Its simulated fill at the open of `t+1` is recorded after bar `t+1` closes, at that open price.

**Optional multi-timeframe variant.** `configs/strategies/trend_breakout_mtf_1h.yaml` filters 1h entries with the latest fully completed 4h trend, joined as-of so no future data leaks in. It is a separate strategy name and version. Its results are in `reports/comparisons/mtf_vs_baseline_1h/`: it did not improve on the 1h baseline.

**Symbol expansion (more coins, same rules).** The coin-selection rule in `configs/universe.yaml` is declared before any result is seen: top USDT quote volume over the 12 months before validation, with stablecoins and recently listed coins excluded. To apply it once and record it in the ledger:

```bash
uv run quant-trading data rank-universe --freeze
```

`configs/strategies/trend_breakout_4h_alts.yaml` uses the exact baseline rules; only its symbol list differs. Each coin is evaluated in its own account with the frozen protocol:

```bash
uv run quant-trading evaluate --strategy configs/strategies/trend_breakout_4h_alts.yaml --symbols SOL/USDT
```

On 2026-10-16 all seven eligible coins were `REJECTED` at validation, so none was added to paper (`PROGRESS.md`, stage 12).

## Reading the results

Each run writes `reports/<experiment_id>/`:

| File | Meaning |
|---|---|
| `summary.md` | Human-readable report with the screening label and the answer to "does the evidence justify paper testing?" |
| `metrics.json` | All metrics: net of fees and slippage, drawdown, Sharpe/Sortino and their assumptions, trades, exposure, benchmarks, risk blocks |
| `config.yaml` | Full experiment record: parameters, costs, risk limits, window, split boundaries, manifest id, code version |
| `data_manifest.json` | Exact data used, with content hashes and quality reports |
| `decisions.parquet` | One decision per symbol per bar: action, reason codes, rule results, features, sizing, risk checks |
| `orders.csv` / `trades.csv` | Every simulated fill or cancellation, and every round trip: reference/fill prices, fees, slippage, gross/net PnL |
| `equity_curve.csv`, `drawdown.csv`, `monthly_returns.csv`, `benchmarks.csv` | Series behind every chart or number |
| `cost_sensitivity.csv`, `robustness_matrix.csv`, `walk_forward_windows.csv`, `subperiods.csv`, `gate.json` | Evaluation outputs (validation stage) |

Every attempted run, including failed and invalid ones, is recorded in `reports/ledger.sqlite`:

| Table | Contents |
|---|---|
| `experiments` | One row per run |
| `evaluations` | Screening labels |
| `holdout_access` | Every holdout access |
| `freezes` | Frozen protocols and candidates |

How to read the numbers:
- **Net** always includes fees and slippage. Gross PnL uses reference prices before costs.
- Buy-and-hold benchmarks are fully invested, while the strategies are mostly in cash. Compare drawdown and exposure, not raw return alone.
- Development-period results are in-sample and are not evidence of an edge. Only validation, walk-forward and the single frozen holdout count as out-of-sample.
- Overlapping symbols and timeframes are not independent samples. Do not add their trade counts together.

## Conventions

- **Time.** Every timestamp is stored and processed in **UTC** (timezone-aware). Local time is
  display-only.
- **Candle timestamps.** Storage keys a candle by its **open time** (`open_time_utc`, the exchange's
  native kline key). `close_time_utc = open_time_utc + timeframe` is derived, never taken from a
  second source. A candle is usable for decisions only when `is_final` is true, i.e. its
  `close_time_utc` is at or before the exchange server time at download.
- **Decision time.** A decision for bar `t` is made at `close_time_utc[t]` using only bars whose close
  time is `<= close_time_utc[t]`. The earliest fill is the open of bar `t+1`.
- **Periods are bar counts.** A parameter such as `breakout_lookback: 24` means 24 bars of the
  strategy's timeframe: 24 hours on `1h`, 96 hours on `4h`. Configs annotate the elapsed time and
  reports show both.
- **Higher-timeframe context** (optional variants only) is joined as-of the higher-timeframe candle's
  `close_time_utc`; an unfinished higher-timeframe candle is never visible.
- **Money.** Rates (fees, slippage, risk percentages) are configuration values, never hidden
  constants. Quantities are rounded **down** to exchange precision.
- **Generated artefacts** — `data/`, `reports/`, `state/`, `logs/` — are local and git-ignored. So is
  `.env`; `.env.example` lists variable names only.

## Configuration

All parameters live in `configs/` and are validated at startup (`src/quant_trading/config.py`).
Unknown keys, missing fields and out-of-range values stop the run. Each run records a SHA-256 hash of
its fully resolved configuration.

| File | Contents |
|---|---|
| `configs/data.yaml` | exchange, symbols, timeframes, fetch/retry and data-quality tolerances |
| `configs/costs.yaml` | placeholder fee and slippage assumptions plus stress scenarios |
| `configs/risk.yaml` | risk engine limits (shared by every strategy; cannot be overridden) |
| `configs/backtest.yaml` | initial virtual equity and execution model |
| `configs/evaluation.yaml` | chronological splits, walk-forward, **provisional** promotion gates |
| `configs/paper.yaml` | paper-mode settings (simulated only) |
| `configs/strategies/*.yaml` | Strategy A (`trend_breakout`) and B (`mean_reversion`) baselines for 1h and 4h |

## Architecture decisions

### Custom event-driven backtester instead of Freqtrade

Requirements §4.1 asks to evaluate a mature framework such as Freqtrade before writing a custom
backtester. Decision: **write a small custom event-driven simulator.**

Reasons:

1. `STRATEGY_SPEC.md` §6.1 fixes an exact per-bar event order: pending exits at open, then pending
   entries at open with gap/validity/risk re-checks, then intrabar stops (including the entry bar),
   then close-based exits, then close-based entries. It also requires that order to be implemented
   explicitly and tested. A framework's internal order lifecycle would have to be overridden in
   several places and then verified against the spec anyway.
2. Entry cancellation at the next open (`BREAKOUT_FAILED_AT_NEXT_OPEN`, `ENTRY_GAP_TOO_LARGE`), the
   cooldown counting convention, the gap-aware stop fill and the pending-exit/data-gap policy are all
   spec-specific behaviours.
3. The independent risk engine must size every entry from shared BTC+ETH cash, gross exposure and
   open risk, after estimated costs, and emit the spec's reason codes. Every decision must be persisted
   with a strict schema and an idempotency key. Paper mode must reuse the same code path with only the
   execution adapter swapped.
4. The required surface is small: long-only spot, one position per symbol, two symbols, OHLC bars,
   no order book. A focused simulator with exhaustive tests is easier to audit than a configured
   general-purpose framework.

Cost of this choice: correctness depends on our own tests. Mitigations are the bias/leakage tests, a
frozen-fixture trade-by-trade regression test, accounting reconciliation after every event, and
cost-monotonicity tests. A framework could still be used later as an independent cross-check.

The evaluation above is based on the frameworks' documented architecture. Freqtrade was not
installed or benchmarked.

### Storage

- Candles: Parquet files per `exchange/symbol/timeframe`.
- Experiment ledger and paper state: SQLite (stdlib, transactional).

PostgreSQL is deferred (requirements §4.1).

## Definition of Done (V1) — evidence

Status as of 2026-10-15. Test paths are under `tests/`.

### Requirements §17

| Item | Evidence |
|---|---|
| BTC/ETH 1h/4h data ingested, validated, updated, reproducible from a manifest | `data sync` / `data validate`; `unit/test_validation.py`, `unit/test_manifest.py`, `integration/test_ingestion.py`; real manifests in `data/manifests/` |
| Complete vs incomplete candles; UTC everywhere | `unit/test_schema.py` (`is_final`), `unit/test_storage.py`; README "Conventions" |
| ≥ 2 benchmarks (cash, buy-and-hold) | `backtest/benchmarks.py`; `unit/test_evaluation_basics.py`; a benchmark table in every report |
| ≥ 1 strategy end-to-end | Strategy A and Strategy B, each × 4 configurations, plus combined accounts; reports and ledger |
| Fees, slippage, next-bar fills, stops, accounting | `unit/test_costs_portfolio.py`, `unit/test_engine.py`, `integration/test_regression_replay.py` |
| Chronological split and walk-forward | `evaluation/splits.py`, `configs/splits.yaml`, `evaluation/evaluate.py`; `walk_forward_windows.csv` per evaluation |
| Reports: net metrics, drawdown, trades, benchmarks, costs, per-symbol results, caveats | `reports/<id>/summary.md` (12 sections plus the evaluation section) |
| Can label `REJECTED` / `INSUFFICIENT_EVIDENCE` | 5 configurations `REJECTED` and 6 `INSUFFICIENT_EVIDENCE` in the real research run (`research-summary`) |
| Risk engine blocks valid BUYs with reasons | `unit/test_risk_engine.py`; e.g. 154 entries blocked by `DRAWDOWN_CIRCUIT_BREAKER` in the 1h combined development run |
| Every signal stored with version, time, action, reasons, sizing, risk, data status | `decision/models.py`; `decisions.parquet`; `state/paper.sqlite` |
| Paper simulates fills and costs, persists state, never submits orders | `paper/`; `integration/test_paper.py`; dashboard is read-only on 127.0.0.1 (`integration/test_dashboard.py`) |
| Restart, duplicate, bad-data and cost/accounting regression tests | `integration/test_paper.py`, `unit/test_engine.py`, `backtest_bias/`, `integration/test_runner.py` |
| Report reproducible from documented commands | `integration/test_runner.py::test_reproducible_results`; PROGRESS P11.2 |
| README states results do not guarantee future performance | Top of this file |

### STRATEGY_SPEC §16

| Item | Evidence |
|---|---|
| A and B implemented exactly as written, versioned | `unit/test_trend_breakout.py` (§12.1 #1–#10), `unit/test_mean_reversion.py` (§12.2 #1–#8) |
| Same logic for backtests and paper | `integration/test_paper.py::test_paper_matches_backtest_on_same_candles` (0 mismatches) |
| Separate report and experiment identity per configuration | `reports/ledger.sqlite` (`experiments`, `evaluations`) |
| No unfinished candles or future values | `backtest_bias/test_feature_leakage.py`, `test_decision_leakage.py`, `test_mtf_asof.py` |
| Fills no earlier than the next open | `unit/test_engine.py`, `backtest_bias/test_decision_leakage.py::test_no_entry_fills_on_signal_bar` |
| Gap-aware stops with precedence | `unit/test_engine.py` (gap, touch, entry-bar stop, stop over close exit) |
| Fees, slippage, cash, equity and PnL reconcile | `Portfolio.reconcile` after every event; reports' `reconciliation` block |
| Sizing honours per-trade and aggregate risk | `unit/test_risk_engine.py` |
| Isolated research accounts | One account per experiment; combined accounts are explicit, separate experiments |
| Base/stressed cost and walk-forward reports | `cost_sensitivity.csv`, `walk_forward_windows.csv` |
| Final holdout not reused | `evaluate_holdout` single-use guard; ledger `holdout_access` |
| A strategy may stay `INSUFFICIENT_EVIDENCE` or be `REJECTED` | `unit/test_evaluate_gates.py`; real labels above |
| Paper sends no real orders and uses no trade credentials | `PaperSafetyError` tests; adapters refuse credentials |

The only open item is operational: the 4–8 week paper observation period (PROGRESS P9.9 and P9.10).
