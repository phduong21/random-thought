# PROGRESS — Hệ thống Algorithmic Trading cá nhân (Crypto Swing, chỉ Paper)

> **Nguồn yêu cầu:** `doc/algorithmic_trading_requirements.md` (v1.1) và `doc/STRATEGY_SPEC.md` (v0.1). Khi hai tài liệu lệch nhau về chi tiết chiến lược hay tham số, dùng `STRATEGY_SPEC.md` (xem N-02).
> **Phạm vi an toàn:** chỉ nghiên cứu, backtest và paper trading. Không dùng tiền thật, không đặt lệnh thật, không dùng API key có quyền giao dịch. Kết quả backtest/paper **không** đảm bảo lợi nhuận.

---

## A. Tổng quan

- **Mục tiêu:** Xây engine Python tái lập được và kiểm toán được cho BTC/USDT và ETH/USDT (spot, long-only, swing) trên khung `1h` và `4h`. Engine tự thu thập và kiểm tra dữ liệu, tính indicator, sinh quyết định `BUY / HOLD / EXIT / NO_TRADE` có giải thích, qua risk engine độc lập, backtest có phí và slippage, đánh giá ngoài mẫu và walk-forward, rồi chạy paper trading. Mục tiêu là có **bằng chứng** chiến lược có edge hay không. Nhãn `REJECTED` hoặc `INSUFFICIENT_EVIDENCE` là kết quả hợp lệ.
- **Giai đoạn hiện tại:** V1 đã nghiệm thu (Definition of Done có bằng chứng trong README). Chỉ còn giai đoạn **quan sát paper trading** (Giai đoạn 9).
- **Tiến độ:** **155 / 162 task** đã xác minh hoàn thành, **≈ 95%**.
- **Task tiếp theo:** **P9.9** — Paper chạy 24/7 trên Railway (Singapore) từ 2026-10-16, tại https://paper-production-12bf.up.railway.app. Cần quan sát 4–8 tuần, đến khoảng 2026-11-13 → 2026-12-11, rồi làm review P9.10.
- **Danh mục nến ngày (GĐ 15–19, 2026-10-20):** TSMOM + XSMOM gộp risk parity trên top 10 coin thanh khoản, cân lại hằng tuần. **Validation `REJECTED`**: qua DSR, Sharpe hơn giỏ đều, DD thấp hơn hẳn và hơn danh mục ngẫu nhiên; nhưng trượt PBO 0,32, bootstrap 0,28 và tháng tăng. Pseudo-OOS: −5,4% (giỏ đều −49%, BTC −20%). Đang chạy paper dạng **quan sát** (D-12).
- **Strategy C 1h (GĐ 14):** `REJECTED` ở validation, cổng gộp P(≤ 0) = 0,99; không có tài khoản paper.
- **Đo lại A 4h (GĐ 13, 2026-10-16):** trên holdout, điểm vào breakout của A **không tốt hơn vào lệnh ngẫu nhiên** (phân vị 54). Phần lãi nhỏ đến từ bộ lọc xu hướng và cách thoát lệnh. Cả 3 biến thể (giỏ 7 coin, lọc BTC, thoát chandelier) đều `REJECTED` trên holdout sạch của 7 coin.
- **Mở rộng coin (GĐ 12, 2026-10-16):** thử đúng luật A 4h trên 7 coin chọn theo luật khai báo trước. **Cả 7 đều `REJECTED` ở validation**, nên không coin nào được thêm vào paper (xem C).
- **Kết quả nghiên cứu hiện tại** (`uv run quant-trading research-summary`): chỉ còn **1/19 cấu hình** đạt `PAPER_CANDIDATE` là Strategy A 4h, danh mục chung BTC+ETH, và **bằng chứng rất yếu**: bootstrap trên holdout cho P(expectancy ≤ 0) = 36%. Không có chiến lược nào được chứng minh là có lợi nhuận.
- **Đang bị chặn:** không có. P9.9 chỉ cần thời gian quan sát. Railway project `random-thought-paper`, service `paper`, volume `paper-volume` gắn tại `/data`. Cập nhật code bằng `railway up --service paper` trong thư mục repo; dữ liệu trên volume được giữ nguyên.
- **Cập nhật lần cuối:** 2026-10-20 (GĐ 15–19: danh mục nến ngày)

### Quy tắc đánh dấu
- `[ ]` là chưa xong, kể cả đang làm dở, đang lỗi hoặc chưa test được (có thể kèm ghi chú ngắn). `[x]` là đã xong **và đã xác minh** theo tiêu chí `→` của task.
- Code viết xong chưa phải là hoàn thành. Task có test thì phải chạy test pass. Task backtest thì phải chạy thật trên dữ liệu thật.
- Không tick dựa trên giả định hay lời kể của phiên trước. Không xóa task chưa xong.
- Tỷ lệ hoàn thành = số `[x]` / tổng số task hiện có.

### Quy trình mỗi phiên
1. Đọc file này, kiểm tra trạng thái thực tế của repo, chạy `pytest` nếu đã có code.
2. Làm task `[ ]` đầu tiên không bị chặn, theo thứ tự.
3. Xác minh xong thì tick ngay và cập nhật mục A, C, D.
4. Cuối phiên, cập nhật lại mục A cho đúng thực tế.

---

## B. Checklist theo giai đoạn

### Giai đoạn 0 — Nền tảng dự án & môi trường (10/10) ✅
- [x] **P0.1** Rà soát 2 tài liệu yêu cầu và trạng thái repo; ghi mâu thuẫn và câu hỏi mở. → Mục D có danh sách Q-/N-.
- [x] **P0.2** Cài Python ≥ 3.11 và công cụ quản lý môi trường (đề xuất `uv`). → `python --version` ≥ 3.11 trong venv dự án.
- [x] **P0.3** Tạo khung dự án tại gốc repo:
  - `pyproject.toml` (package `quant_trading`, src-layout);
  - `.gitignore` (`data/`, `reports/`, `state/`, `.env`, `.venv`);
  - `.env.example` (chỉ tên biến);
  - các thư mục `configs/`, `src/quant_trading/`, `tests/{unit,integration,backtest_bias,fixtures}`.
  → Cài editable thành công.
- [x] **P0.4** Pin dependencies và tạo lock file (pandas, numpy, pyarrow, ccxt, pydantic, pyyaml, duckdb/sqlite, pytest, ruff). → Cài lại từ lock cho ra môi trường giống hệt.
- [x] **P0.5** Thiết lập pytest và ruff, thêm 1 smoke test. → `pytest` và `ruff check` đều pass.
- [x] **P0.6** Viết config loader và validate schema (pydantic) cho `data / costs / risk / backtest / evaluation / paper / strategies`. Cấu hình critical thiếu hoặc sai thì dừng với lỗi rõ ràng. Tính `config_hash` ổn định từ config đã resolve. → Unit test cho config hợp lệ, thiếu field, giá trị sai, hash ổn định.
- [x] **P0.7** Logging có cấu trúc dạng JSONL (severity, run_id, symbol, timeframe, candle_ts, strategy/version, reason_code), không log secret. → Unit test định dạng log.
- [x] **P0.8** Khung CLI `quant-trading` với các lệnh `data sync|validate`, `backtest`, `evaluate`, `paper`, `signals`, `report`. → `quant-trading --help` liệt kê đủ lệnh.
- [x] **P0.9** Ghi quy ước vào README:
  - mọi timestamp là UTC;
  - lưu `open_time_utc` và suy ra `close_time_utc`;
  - tham số tính theo số bar, luôn kèm thời gian tương ứng (1h/4h);
  - `data/` và `reports/` không commit.
  → README có mục "Quy ước".
- [x] **P0.10** Đánh giá Freqtrade so với backtester tự viết theo §4.1 của requirements; ghi quyết định và lý do vào README. → README có mục "Quyết định kiến trúc" (đề xuất ở N-09).

### Giai đoạn 1 — Dữ liệu thị trường: BTC/USDT, ETH/USDT × 1h, 4h (14/14) ✅
- [x] **P1.1** Schema nến gồm `exchange, symbol, timeframe, open/close_time_utc, OHLCV, is_final, source_id, ingested_at, data_version`, kèm kiểm tra dtype. → Unit test schema.
- [x] **P1.2** Interface exchange adapter và adapter Binance spot public qua ccxt (không cần API key), có phân trang và tôn trọng rate limit. → Unit test với client giả: nhiều trang, trang rỗng, đúng thứ tự.
- [x] **P1.3** Retry với bounded exponential backoff. Lỗi kéo dài thì raise, không bao giờ trả dữ liệu rỗng hoặc 0 như dữ liệu hợp lệ. → Unit test lỗi tạm thời và lỗi vĩnh viễn.
- [x] **P1.4** Đánh dấu nến chưa đóng (`is_final`) bằng cách so `close_time` với server time; nến chưa final không vào dataset validated. → Unit test.
- [x] **P1.5** Lưu Parquet theo exchange/symbol/timeframe, dedupe theo `(exchange, symbol, timeframe, open_time)`, ghi atomic. → Unit test dedupe và ghi lại.
- [x] **P1.6** Sync tăng dần (incremental): chỉ tải phần sau nến cuối đã lưu. Ghi metadata ingest gồm thời điểm tải, khoảng yêu cầu và khoảng nhận được, lỗi, hành động sửa. → Integration test với adapter giả.
- [x] **P1.7** Data validator kiểm tra:
  - timestamp tăng dần và không trùng;
  - ràng buộc OHLC, giá dương và hữu hạn, volume ≥ 0;
  - căn đúng biên timeframe;
  - gap, duplicate, sai thứ tự, nến bất thường.
  Validator sinh quality report và không forward-fill. → Mỗi loại lỗi có fixture test.
- [x] **P1.8** Chính sách gap: đánh dấu rõ các khoảng bị loại; run bị chặn hoặc bị đánh dấu invalid khi vượt tolerance. → Unit test.
- [x] **P1.9** Data manifest bất biến (hash nội dung, khoảng hiệu lực, nguồn, gap, phiên bản). → Test hash ổn định và đổi khi dữ liệu đổi.
- [x] **P1.10** Snapshot thông tin thị trường công khai (precision, min notional) của BTC/USDT và ETH/USDT vào config, ghi nguồn và ngày lấy. → File config và test loader.
- [x] **P1.11** CLI `data sync` và `data validate` báo rõ đã thay đổi gì. → Chạy được với adapter giả.
- [x] **P1.12** Tải thật toàn bộ lịch sử BTC/USDT và ETH/USDT ở 1h và 4h, chạy validate, ghi số nến, khoảng thời gian và gap vào mục D. → Có manifest và quality report thật.
- [x] **P1.13** Chạy sync lần 2 để xác nhận incremental: không tải lại toàn bộ, không sinh trùng. → So sánh log và số nến.
- [x] **P1.14** Kiểm tra chéo: nến 4h tự resample từ 1h phải khớp nến 4h của sàn trong dung sai; ghi các khác biệt. → Kết quả ghi vào mục D.

### Giai đoạn 2 — Indicator & feature pipeline (8/8) ✅
- [x] **P2.1** EMA (`adjust=False`, quy ước khởi tạo cố định). → Test với giá trị tính tay.
- [x] **P2.2** True Range và ATR Wilder (quy ước khởi tạo cố định). → Test với giá trị tính tay.
- [x] **P2.3** RSI Wilder: avg_loss = 0 thì RSI = 100; cả avg_gain và avg_loss = 0 thì RSI = 50. → Test các trường hợp biên.
- [x] **P2.4** Bollinger Bands với `ddof=0`. → Test với giá trị tính tay.
- [x] **P2.5** Donchian `prior_high_n` / `prior_low_n` loại nến hiện tại (`shift(1)`). → Test: đổi `high[t]` không làm đổi `prior_high[t]`.
- [x] **P2.6** Warm-up:
  - có cờ `features_ready`;
  - tối thiểu 5 × chu kỳ EMA dài nhất;
  - NaN/inf không bao giờ tạo entry;
  - nến warm-up bị loại khỏi metrics.
  → Unit test.
- [x] **P2.7** Feature pipeline chạy theo config chiến lược, xuất feature frame có thể kiểm tra (Parquet) kèm metadata quy đổi số bar ↔ thời gian. → Test cột và metadata.
- [x] **P2.8** Test leakage: thêm một spike ở tương lai, hoặc sửa từng nến tương lai, thì mọi feature quá khứ không đổi. → Test trong `tests/backtest_bias/`.

### Giai đoạn 3 — Mô hình quyết định, sổ cái danh mục, mô phỏng khớp lệnh (9/9) ✅
- [x] **P3.1** Schema decision/signal (pydantic strict):
  - action nội bộ `ENTER_LONG/HOLD/EXIT_LONG/NO_TRADE` ánh xạ sang hiển thị `BUY/HOLD/EXIT/NO_TRADE`;
  - giá trị không có thì để `null`, không thay bằng 0;
  - `signal_time`, `decision_time`, `fill_time` là các trường riêng.
  → Test validate schema.
- [x] **P3.2** Enum reason code đủ danh sách §7.5 của spec, thêm `ENTRY_CANCELLED_DATA_GAP`, `MAX_HOLDING_PERIOD` và các code cho luật vào/ra. → Test dùng enum thống nhất ở mọi nơi.
- [x] **P3.3** State machine vị thế: `FLAT / ENTRY_PENDING / OPEN / EXIT_PENDING / COOLDOWN / ENTRY_PAUSED`; chuyển trạng thái sai thì báo lỗi. → Unit test.
- [x] **P3.4** Cost model: phí và slippage tính theo từng chiều, mỗi chiều áp đúng một lần; chính sách Decimal/precision có test. → Test "charged exactly once per side".
- [x] **P3.5** Portfolio ledger: cash, qty, giá vào trung bình, PnL đã/chưa thực hiện, phí, equity mark-to-market theo close, exposure; reconcile sau mỗi sự kiện. → Unit test reconcile.
- [x] **P3.6** Khớp entry/exit ở open của nến hợp lệ kế tiếp:
  - nến kế tiếp thiếu thì hủy với `ENTRY_CANCELLED_DATA_GAP`;
  - exit đang chờ mà gặp gap trong backtest thì đánh dấu đoạn đó invalid.
  → Unit test.
- [x] **P3.7** Stop model:
  - `open ≤ S`: khớp tại open, có slippage bất lợi;
  - `low ≤ S`: khớp tại S, có slippage;
  - ngay nến vào lệnh cũng có thể dính stop.
  → Unit test gap stop và touch stop.
- [x] **P3.8** Event loop theo đúng thứ tự §6.1 của spec: exit ở open → entry ở open → stop trong nến → exit theo close → entry theo close → persist. → Test thứ tự sự kiện.
- [x] **P3.9** Idempotency key gồm symbol, timeframe, giờ đóng nến, strategy name/version, config hash; xử lý lại cùng một nến không sinh bản ghi trùng. → Unit test.

### Giai đoạn 4 — Strategy A: Trend-following breakout (6/6) ✅
- [x] **P4.1** Interface strategy: chỉ trả candidate intent và kết quả của từng điều kiện; không phụ thuộc exchange client, không đặt lệnh. → Test kiểu trả về và ranh giới module.
- [x] **P4.2** Config `trend_breakout` cho 1h và 4h đúng bảng §4.2 của spec, version `0.1.0`. → Test load đúng giá trị.
- [x] **P4.3** Điều kiện vào lệnh A (8 điều kiện ở §4.3) kèm giải thích điều kiện nào pass/fail. → Test §12.1 #1–#4.
- [x] **P4.4** Kiểm tra tại open kế tiếp (`BREAKOUT_FAILED_AT_NEXT_OPEN`, `ENTRY_GAP_TOO_LARGE`); stop = entry_fill − 2.0 × ATR[t]. → Test §12.1 #5–#6.
- [x] **P4.5** Thoát lệnh A1 (stop), A2 (Donchian), A3 (EMA chậm): stop được ưu tiên, các lý do được gộp, không tạo exit trùng. → Test §12.1 #7–#9.
- [x] **P4.6** Cooldown sau stop: chặn đánh giá tín hiệu ở close của nến k+1..k+3, tín hiệu sớm nhất ở k+4. → Test §12.1 #10.

### Giai đoạn 5 — Risk engine độc lập (8/8) ✅
- [x] **P5.1** File `configs/risk.yaml` theo §7.1 của spec, có validate; thiếu thì báo `INVALID_RISK_CONFIG`. → Unit test.
- [x] **P5.2** Sizing theo §7.2: risk budget, ước tính lỗ trên mỗi đơn vị đã gồm slippage và phí, log mọi giá trị trung gian. → Test lỗ đến stop ≤ 0.5% equity sau khi làm tròn và tính chi phí.
- [x] **P5.3** Các giới hạn: position notional, cash, gross exposure, open risk, max open positions; mỗi giới hạn có reason code riêng. → Test từng reason code.
- [x] **P5.4** Làm tròn xuống theo precision; dưới min notional thì báo `BELOW_MIN_NOTIONAL`, không làm tròn lên. → Unit test.
- [x] **P5.5** Circuit breaker drawdown:
  - tính theo high-water mark của equity mark-to-market theo ngày (UTC);
  - vượt ngưỡng thì báo `DRAWDOWN_CIRCUIT_BREAKER` nhưng vẫn cho phép exit;
  - paper mode cần reset thủ công.
  → Unit test.
- [x] **P5.6** Các chặn cứng khác (stale data, invalid stop, duplicate key, data gap) trả đúng reason code. Khi risk chặn, quyết định là `NO_TRADE` nhưng vẫn giữ nguyên các điều kiện ứng viên. → Unit test.
- [x] **P5.7** Tài khoản chung BTC+ETH cộng dồn cash, gross exposure và open risk. → Test §12.3 #2–#3.
- [x] **P5.8** Strategy không thể vượt qua risk engine: mọi entry đều phải đi qua risk. → Test.

### Giai đoạn 6 — Backtest engine, metrics, benchmark, báo cáo (14/14) ✅
- [x] **P6.1** Backtest runner nhận config và manifest, sinh decisions, orders/fills, trades, equity. Cổng chấp nhận dữ liệu (§5.4) chặn run không hợp lệ. → Integration test luồng load → validate → features → strategy → risk → decision.
- [x] **P6.2** Chia dữ liệu theo thời gian 60/20/20 với mốc timestamp chung cho mọi symbol/timeframe; báo cáo chính xác mốc chia và số mẫu. → Unit test.
- [x] **P6.3** Bảo vệ holdout:
  - chạy holdout phải bật cờ rõ ràng, mỗi lần truy cập được ghi vào ledger;
  - holdout có nhãn untouched hoặc `CONTAMINATED`;
  - hàm chọn tham số không nhận dữ liệu holdout.
  → Test.
- [x] **P6.4** Benchmark: cash, buy-and-hold BTC, buy-and-hold ETH (có phí), tùy chọn equal-weight; dùng cùng khoảng ngày và cùng vốn ban đầu. → Unit test.
- [x] **P6.5** Đủ metrics theo §8.3 (requirements) và §10.3 (spec); định nghĩa ghi rõ, Sharpe/Sortino nêu tần suất và giả định risk-free. → Test trên ledger dựng tay.
- [x] **P6.6** Experiment ledger (SQLite/DuckDB) lưu mọi run, kể cả run thất bại, với đủ trường §10.1 (git commit, cờ dirty, hash lock file). → Test ghi/đọc.
- [x] **P6.7** Xuất artifacts vào `reports/<experiment_id>/` theo §13.1: `summary.md`, `metrics.json`, `config.yaml`, `data_manifest.json`, `decisions.parquet`, `trades.csv`, `equity_curve.csv`, `drawdown.csv`, `monthly_returns.csv`, `logs.txt`. → Test đủ file và trades khớp với equity.
- [x] **P6.8** Regression fixture: replay một dataset nhỏ đã đóng băng phải khớp từng giao dịch mong đợi. → Integration test.
- [x] **P6.9** Tái lập: chạy hai lần với cùng data và config cho kết quả giống hệt. → Test.
- [x] **P6.10** Chi phí: tăng phí/slippage không bao giờ làm kết quả net tốt hơn; metrics "net" luôn đã trừ chi phí. → Test.
- [x] **P6.11** Bias: không có fill trước thời điểm signal, không vào lệnh trong cùng nến sinh tín hiệu. → Test trong `backtest_bias/`.
- [x] **P6.12** CLI `backtest` và `report --run-id`. → Chạy được trên fixture.
- [x] **P6.13** Chạy thật Strategy A trên development split cho 4 cấu hình (BTC/ETH × 1h/4h), mỗi cấu hình một tài khoản riêng. Kiểm tra sanity (reconcile, số lệnh, lý do bị chặn) và ghi tóm tắt vào mục D. → 4 report thật.
- [x] **P6.14** Chạy thật Strategy A với danh mục chung BTC+ETH (một tài khoản, risk dùng chung) cho mỗi timeframe trên development. → 2 report thật.

### Giai đoạn 7 — Strategy B: Mean reversion có lọc xu hướng (6/6) ✅
- [x] **P7.1** Config `mean_reversion` cho 1h và 4h theo §5.2 của spec. → Test load.
- [x] **P7.2** Điều kiện vào lệnh B theo §5.3. → Test §12.2 #1–#4.
- [x] **P7.3** Khớp lệnh B (không có gap filter); stop = entry_fill − 1.5 × ATR[t]. → Unit test.
- [x] **P7.4** Thoát lệnh B1–B4 theo quy ước đếm time stop (nến vào lệnh là nến số 1). → Test §12.2 #5–#8.
- [x] **P7.5** Chạy thật Strategy B trên development cho 4 cấu hình và danh mục chung của từng timeframe; ghi tóm tắt vào mục D. → Report thật.
- [x] **P7.6** Đo tương quan chuỗi lợi nhuận giữa A và B (không gộp kết quả). → Bảng tương quan trong report.

### Giai đoạn 8 — Đánh giá ngoài mẫu, walk-forward, robustness, promotion gate (12/12) ✅
- [x] **P8.1** Khai báo và đóng băng ma trận robustness cùng các kịch bản chi phí (§10.6, §6.3) trong config, ghi thời điểm đóng băng vào ledger, **trước** khi xem kết quả validation. → Có config và bản ghi trong ledger.
- [x] **P8.2** Runner cost sensitivity (slippage 5/10/20 bps, phí 10 bps) xuất `cost_sensitivity.csv`. → Có test và đã chạy thật.
- [x] **P8.3** Runner parameter robustness xuất `robustness_matrix.csv`. → Có test và đã chạy thật.
- [x] **P8.4** Walk-forward: train 24 tháng, test 3 tháng, bước 3 tháng; chỉ chọn tham số trên cửa sổ train; báo cáo từng cửa sổ vào `walk_forward_windows.csv`. → Test chứng minh cửa sổ test không được dùng để chọn tham số.
- [x] **P8.5** Phân tích theo giai đoạn và regime (nhãn định nghĩa không phụ thuộc kết quả), theo tháng và theo năm. → Bảng trong report.
- [x] **P8.6** Chẩn đoán độ tập trung lợi nhuận (bỏ lệnh thắng lớn nhất, bỏ tháng tốt nhất) và phân tích bất định bằng bootstrap, ghi rõ giả định. → Có test và bảng.
- [x] **P8.7** Promotion gate cấu hình được (`configs/evaluation.yaml`, ghi rõ là provisional), trả nhãn kèm lý do pass/fail; dưới 30 lệnh OOS thì nhãn là `INSUFFICIENT_EVIDENCE`. → Unit test cho từng nhãn.
- [x] **P8.8** Thí nghiệm chuẩn hóa theo thời gian giữa 1h và 4h (§6.4.4), ghi rõ đây là sensitivity. → Report.
- [x] **P8.9** Chạy validation cho 8 cấu hình (A/B × BTC/ETH × 1h/4h) và các danh mục chung; ghi nhãn vào mục D. → Report thật.
- [x] **P8.10** Đóng băng cấu hình ứng viên (version và hash) trước khi chạy holdout. → Bản ghi trong ledger.
- [x] **P8.11** Chạy final holdout **đúng một lần** cho các cấu hình đã đóng băng; ghi nhãn và trạng thái holdout. → Report thật.
- [x] **P8.12** Báo cáo nghiên cứu cuối cho mỗi cấu hình, đủ 12 mục của §13.2. Report phải trả lời: "Bằng chứng có đủ để paper test không? Còn thiếu gì?" → `summary.md` thật.

### Giai đoạn 9 — Paper trading: chỉ mô phỏng, không có lệnh thật (12/14)
- [x] **P9.1** File `paper.yaml` và kho trạng thái riêng (SQLite, transactional). Mọi output gắn nhãn `PAPER / SIMULATED`. Từ chối chạy nếu phát hiện credential giao dịch. → Unit test.
- [x] **P9.2** Market feed phát hiện nến 1h/4h vừa đóng, ghi thời điểm nhận, phát hiện dữ liệu stale. → Test với đồng hồ giả.
- [x] **P9.3** Paper loop dùng chung code feature/strategy/decision/risk với backtest, chỉ khác execution adapter. → Test: cùng chuỗi nến cho ra cùng quyết định.
- [x] **P9.4** Persist orders, fills, positions, equity, pending intents, cooldown và trạng thái breaker; khởi động lại không trùng lệnh, không mất stop. → Integration test restart.
- [x] **P9.5** Nến đến trễ hoặc được khôi phục được xử lý idempotent. Dữ liệu stale hoặc có gap thì chặn entry và cảnh báo; exit đang chờ gặp gap xử lý theo §6.5. → Integration test.
- [x] **P9.6** Sau mỗi sự kiện, cash + giá trị mark-to-market phải bằng equity; lệch thì bật circuit breaker. → Test.
- [x] **P9.7** Lệnh `signals --latest` và báo cáo vận hành paper theo §12.2. → Chạy được trên state thử.
- [x] **P9.8** So sánh paper với backtest trên cùng khoảng thời gian và cùng config, giải thích chênh lệch. → Test trên dữ liệu replay.
- [x] **P9.11** Dashboard local chỉ đọc (127.0.0.1): mỗi coin có gợi ý bằng lời (mua / giữ / bán / đứng ngoài / bị chặn) kèm các mức giá, khối lượng và stop; tài khoản ảo so với mua-và-giữ; lệnh ảo kèm lãi/lỗ đã chốt; nhật ký quyết định; cảnh báo; ghi chú độ tin cậy luôn hiển thị. → Unit + integration test, kiểm tra trên trình duyệt (desktop và mobile).
- [x] **P9.12** Vòng paper tự chạy cùng dashboard: chạy cycle khi có nến đến hạn, khi lần trước lỗi, và tối thiểu mỗi 15 phút; lỗi không làm dừng vòng (có alert `CYCLE_FAILED`). → Integration test với đồng hồ giả; chạy thật trên Mac.
- [x] **P9.13** Đóng gói container (Dockerfile + `deploy/start.sh` + `railway.toml`). `data/` và `state/` nằm trên volume; bind `0.0.0.0:$PORT`; có `/healthz`; `paper_start_utc` được cố định. → Chạy image thật trên volume trống: tự tải nến, dựng lại account từ mốc paper; restart và tạo lại container trên cùng volume không mất, không trùng bản ghi. Test: xóa `paper.sqlite` thì dựng lại giống hệt.
- [x] **P9.14** Deploy lên Railway: region Singapore, 1 replica, volume, domain công khai. Xác minh Binance truy cập được từ server và dashboard trả về đúng trạng thái. → Deploy `e157b33b` SUCCESS; log server: `sync done` 20.068 nến mỗi coin; trang hoạt động (C).
- [ ] **P9.9** Chạy paper liên tục ít nhất 4–8 tuần với các ứng viên đã đóng băng. Mục đích là kiểm tra vận hành, không phải chứng minh edge. *(Chạy 24/7 trên Railway từ 2026-10-16; mốc paper vẫn là 2026-10-15 16:00 UTC)*
- [ ] **P9.10** Review paper: nến thiếu/trùng, thời điểm tín hiệu, fill, restart, lệnh bị chặn, kết quả so với kỳ vọng; đạt thì cập nhật nhãn thành `PAPER_OBSERVED`. → Báo cáo review.

### Giai đoạn 10 — Biến thể đa khung thời gian, chỉ làm sau khi baseline đã chạy (3/3) ✅
- [x] **P10.1** Tải và validate nến `1d` làm ngữ cảnh cho chiến lược 4h. → Có manifest và quality report.
- [x] **P10.2** As-of join theo giờ đóng nến; test quyết định 1h trước và sau thời điểm nến 4h đóng. → Test leakage §12.3 #10.
- [x] **P10.3** Biến thể `trend_breakout_mtf` (version mới) chạy thật và so sánh với baseline 1h. → Report.

### Giai đoạn 11 — Tài liệu & nghiệm thu V1 (4/4) ✅
- [x] **P11.1** README gồm cài đặt, cấu hình, các lệnh từng bước, cách đọc report, và disclaimer "kết quả quá khứ hoặc paper không đảm bảo tương lai". → README hoàn chỉnh.
- [x] **P11.2** Chạy lại một report từ các lệnh trong README với config và data version đã biết. → Kết quả khớp report cũ.
- [x] **P11.3** Toàn bộ test suite (unit, integration, bias) pass. → Có output `pytest`.
- [x] **P11.4** Đối chiếu Definition of Done (§17 của requirements, §16 của spec); mỗi mục có bằng chứng. → Mọi mục DoD có bằng chứng.

### Giai đoạn 12 — Mở rộng sang coin khác với đúng luật Strategy A 4h (7/8)
Mục tiêu: có thêm lệnh paper (thêm bằng chứng) mà **không đổi luật** chiến lược. Luật chọn coin được khai báo trước ở D-08.
- [x] **P12.1** Khai báo trước luật chọn coin và quy trình (D-08), rồi ghi bản đóng băng `SYMBOL_UNIVERSE` vào ledger **trước** khi chạy bất kỳ backtest nào trên coin mới. → Có bản ghi freeze trong ledger, thời điểm sớm hơn mọi experiment của coin mới. *(Freeze `d648750115ea` lúc 15:41:19 UTC; experiment đầu tiên của coin mới lúc 15:46:03 UTC)*
- [x] **P12.2** Lệnh `data rank-universe`: xếp hạng coin theo luật D-08, chỉ dùng API công khai. → Unit test cho luật lọc và xếp hạng; chạy thật.
- [x] **P12.3** Snapshot filter sàn của các coin được chọn vào `markets.yaml`; tải và validate nến. → Manifest và quality report thật.
- [x] **P12.4** Benchmark chỉ gồm BTC, ETH và coin của chính run đó, để thêm coin không làm đổi benchmark của các run BTC/ETH. → Test; chạy lại một run BTC cũ cho kết quả giống hệt.
- [x] **P12.5** Backtest development cho từng coin, mỗi coin một tài khoản riêng (chỉ in-sample, để kiểm tra sanity). → Report thật.
- [x] **P12.6** Đánh giá validation cho từng coin với đúng protocol đã đóng băng; ghi nhãn. → Report thật.
- [x] **P12.7** Đóng băng danh sách ứng viên mới, rồi chạy holdout **đúng một lần** cho mỗi coin đạt validation. → Report thật. *(Không coin nào đạt validation, nên không có ứng viên mới và **không mở holdout**. Holdout của 7 coin vẫn `UNTOUCHED` theo từng coin.)*
- [ ] **P12.8** Thêm mỗi coin đạt holdout vào paper thành một tài khoản riêng; tài khoản BTC+ETH giữ nguyên; dashboard hiển thị nhiều tài khoản; deploy lên Railway. → Test, xem trang trên trình duyệt, deploy SUCCESS. *(Không có coin nào đạt nên chưa có gì để thêm. Đã làm sẵn và test: dashboard hỗ trợ nhiều tài khoản, có bảng tổng quan và tab; giá coin rẻ hiển thị đủ số lẻ. Phần này **chưa deploy**. Chờ bạn quyết định, xem mục D.)*

### Giai đoạn 13 — Đo lại A 4h và thử biến thể khai báo trước (8/8) ✅
Mục tiêu: biết điểm vào lệnh của A có giá trị thật không (ưu tiên 1), rồi thử 3 biến thể khai báo trước trên holdout của 7 coin chưa ai đụng (ưu tiên 2). Thiết kế và ngưỡng ở D-10.
- [x] **P13.1** Ghi D-10 (thiết kế + ngưỡng) **trước** mọi run của giai đoạn này. → Thời điểm ghi sớm hơn mọi experiment liên quan. *(Ghi D-10 trước khi viết code; ledger: `VARIANT_PLAN` `1155fe1d…` lúc 16:48:58 UTC, trước run biến thể đầu tiên; `BENCHMARK_PLAN` được ghi ở đầu lệnh benchmark)*
- [x] **P13.2** Benchmark vào lệnh ngẫu nhiên (cùng bộ lọc xu hướng, stop, cách thoát, phí, risk như A). → Unit test; chạy thật 1.000 lần cho mỗi giai đoạn (development, validation, holdout) của BTC+ETH 4h.
- [x] **P13.3** Benchmark tiền mặt có lãi (0/2/4/6%/năm, hai cách nhìn) và block bootstrap theo tháng. → Unit test; chạy thật cho các ứng viên A.
- [x] **P13.4** `holdout_status` tính theo từng nhóm coin, để chạy holdout của 7 coin không đánh dấu nhầm holdout BTC/ETH là `CONTAMINATED`. → Unit test.
- [x] **P13.5** Ghi đè risk theo từng run (cho tài khoản giỏ) và 2 chiến lược biến thể: lọc theo BTC (`trend_breakout_mkt`) và thoát kiểu chandelier (`trend_breakout_chandelier`). → Unit test luật + test leakage cho feature BTC.
- [x] **P13.6** Lệnh `variants freeze/run`: đóng băng kế hoạch biến thể vào ledger; holdout chạy đúng một lần cho mỗi biến thể. → Integration test.
- [x] **P13.7** Đóng băng rồi chạy V1–V3 (development, validation để tham khảo; holdout một lần) và ghi nhãn. → Report thật.
- [x] **P13.8** Cập nhật plan 1h (Strategy C) theo kết quả GĐ 13. Chưa viết code. → Plan đã sửa. *(Bản 2 của plan: bỏ `min_atr_pct`; không lọc theo BTC; giữ cả hai luật tập trung lợi nhuận; dùng block bootstrap theo tháng với P ≤ 0,05; thêm tiêu chí "hơn vào lệnh ngẫu nhiên"; cổng gộp theo tháng; holdout chính trên 5 coin sạch; ghi trước tiêu chí paper. Sẽ ghi thành D-11 khi được phép code.)*

### Giai đoạn 14 — Strategy C `trend_pullback` khung 1h (8/9)
Mục tiêu: một điểm vào lệnh 1h mới, kiểm định bằng tiêu chí riêng cho 1h và phải hơn vào lệnh ngẫu nhiên. Thiết kế, gate và quy trình ở D-11 (ghi trước khi viết code).
- [x] **P14.1** Ghi D-11 **trước** khi viết code của C. → Thời điểm ghi sớm hơn mọi code/experiment của C. *(D-11 ghi vào ledger `STRATEGY_PREREGISTRATION` lúc 17:21:40 UTC, trước mọi code của C; phần bổ sung ma trận robustness ghi lúc 17:4x UTC, trước mọi run)*
- [x] **P14.2** Config, feature (RSI3, min RSI trong cửa sổ setup, bối cảnh 4h as-of), chiến lược C, reason code. → Unit test cho từng luật; test leakage (nến tương lai, nến 4h đang hình thành). *(11 test luật + 2 test leakage + 2 integration; warm-up 2.000 nến 1h)*
- [x] **P14.3** Benchmark vào lệnh ngẫu nhiên cho C (giữ bộ lọc 4h, stop và cách thoát; hiệu chỉnh `p` lặp tới khi số lệnh lệch ≤ 5%). → Unit + integration test. *(`RandomEntryPullback`; hiệu chỉnh `p` lặp; tuần tự và song song cho kết quả giống hệt)*
- [x] **P14.4** Gate riêng cho C: gate validation từng coin, cổng gộp theo tháng, kiểm tra holdout sạch trên 5 coin, gate holdout từng ứng viên. Protocol v2 đóng băng **trước** validation. → Test cho từng nhãn; protocol v2 vẫn giữ nguyên phần v1. *(Protocol v2 `841de8a0…` đóng băng lúc 17:37:09 UTC, trước mọi run validation của C. Đã đối chiếu với ledger: phần v1 không đổi gì, gồm gate, baseline A/B và biến thể A/B)*
- [x] **P14.5** Development (in-sample) cho 14 coin và BTC+ETH chung, kèm chẩn đoán; tối đa 2 lần sửa, chỉ dựa trên development. → Report thật. *(v0.1.0 → v0.2.0: đổi `max_holding_bars` 72 → 240, lần sửa 1; không dùng lần sửa 2. Số liệu ở mục C.)*
- [x] **P14.6** Validation cho 14 coin, cổng gộp, đóng băng danh sách ứng viên. → Report thật. *(10 `REJECTED`, 4 `INSUFFICIENT_EVIDENCE`; cổng gộp P(≤ 0) = 0,9946 > 0,10 → trượt; `CANDIDATE_CONFIG` `validation-v3-pullback` `bafcd455…`: không có ứng viên)*
- [ ] **P14.7** Holdout: kiểm tra sạch trên ETC, TRX, DOT, ATOM, LINK, rồi chạy mỗi ứng viên đúng một lần. → Report thật. *(**Bỏ qua** theo quyết định của bạn ngày 2026-10-20: không có ứng viên, giữ holdout của 5 coin sạch chưa bị đụng. Lệch so với D-11, ghi ở D-12.)*
- [x] **P14.8** Paper chạy được C: đồng bộ nến 4h làm bối cảnh, cache feature, dashboard giải thích theo từng chiến lược. → Test: paper khớp backtest của C. *(Paper đồng bộ thêm nến 4h; cache feature; đối chiếu paper với backtest của C: 0 quyết định lệch, 0 lệnh lệch; dashboard có giải thích riêng cho C và hiện khung của từng tài khoản. Chưa deploy.)*
- [x] **P14.9** Đưa coin đạt lên paper và deploy; nếu không coin nào đạt thì ghi kết quả và hỏi bạn. → Deploy SUCCESS hoặc ghi nhận REJECTED. *(Ghi nhận REJECTED; bạn chọn chuyển sang danh mục GĐ 15–19. Không có tài khoản C trên paper.)*

### Giai đoạn 15 — Dữ liệu nến ngày cho danh mục, chỉ API công khai (4/4) ✅
Thiết kế và gate ở D-12 (ghi trước code).
- [x] **P15.1** Ghi D-12 (mục 0–4 của plan) và freeze vào ledger trước code. → Timestamp sớm hơn mọi code/run. *(`STRATEGY_PREREGISTRATION` `38256173…` lúc 16:13:58 UTC, gồm cả văn bản D-12 và `configs/portfolio.yaml`; chưa có dòng code danh mục nào)*
- [x] **P15.2** Kho nến ngày riêng có quote volume (`data/panel/`); sync 1d cho các cặp USDT đang giao dịch. → Manifest thật; dữ liệu cũ đọc lại vẫn đúng. *(Pool `PORTFOLIO_POOL`: 495 cặp; 560.202 nến; manifest `4c5215450b43161f`: 492 ACCEPTED, 3 REJECTED (CVC, FTT, LUNA). Kho nến cũ không bị đụng; test regression và account `…945247253b10` không đổi.)*
- [x] **P15.3** Lịch sử funding rate qua API. → Có test với adapter giả; dữ liệu thật đã validate. *(215 coin từng ở U3, 208 có perp; 1.135.853 dòng; thời gian tăng dần, không trùng, |funding| ≤ 5%)*
- [x] **P15.4** Universe point-in-time và luật stablecoin mới. → Test: không dùng dữ liệu sau `t`. *(Test: sửa mọi nến sau `t` và thêm coin niêm yết sau `t` thì U1/U2/U3 tại ≤ `t` không đổi)*

### Giai đoạn 16 — Công cụ cấp quỹ (4/4) ✅
- [x] **P16.1** `backtest/rebalance.py` và mở rộng `Portfolio` (mua thêm / bán một phần). → Test kế toán, next-open, buffer, giới hạn, breaker; reconcile.
- [x] **P16.2** `LiquidityCostModel`. → Test chi phí đơn điệu; stress.
- [x] **P16.3** `evaluation/overfitting.py`: DSR, PBO/CSCV, block bootstrap theo tuần. → Test với số liệu tính tay và chuỗi ngẫu nhiên đã biết đáp án. *(DSR khớp ví dụ của bài báo: SR0 = 0,1132, DSR = 0,9004; PBO ≈ 0,5 trên nhiễu, = 0 khi có tín hiệu cài sẵn)*
- [x] **P16.4** Benchmark danh mục ngẫu nhiên và các benchmark cố định. → Test tái lập; chạy tuần tự và song song cho kết quả giống hệt.

### Giai đoạn 17 — Chiến lược danh mục (2/2) ✅
- [x] **P17.1** Tín hiệu S1, S2, S3 và hàm gộp risk parity. → Test công thức tính tay và test leakage.
- [x] **P17.2** Development trên U1/U2/U3 cùng chẩn đoán (tối đa 2 lần sửa). → Report thật. *(Không dùng lần sửa nào; số liệu ở C)*

### Giai đoạn 18 — Kiểm định danh mục (2/2) ✅
- [x] **P18.1** Đóng băng protocol danh mục (lưới, gate, mốc chia); chạy validation một lần; PBO/DSR. → Report và nhãn thật. *(`PORTFOLIO_PROTOCOL` `858d6cd6…` lúc 16:41:44 UTC; P và P+S3 đều `REJECTED`)*
- [x] **P18.2** Pseudo-OOS, kiểm survivorship, so sánh với A 4h. → Report thật.

### Giai đoạn 19 — Paper danh mục và dashboard (3/3) ✅
- [x] **P19.1** Paper loại `portfolio`, kèm migration store. → Test: paper khớp backtest; restart không trùng.
- [x] **P19.2** Dashboard tab "Danh mục". → Test và xem trên trình duyệt. *(Desktop và mobile 375px, không cuộn ngang)*
- [x] **P19.3** Deploy. → Deploy SUCCESS. *(Railway `5e3fc38c` SUCCESS; live: `/healthz` 200, 14 tài khoản, cycle OK, không có alert, account danh mục `…a77d587f3b65` có mặt. Code chưa commit.)*

### Giai đoạn 20 — App iPhone và chứng khoán VN (9/12)
Bạn chọn (2027-01-01): chỉ iPhone, giữ cả crypto và chứng khoán VN, làm giao diện trước.
- [x] **P20.1** Giao diện app tại `/app` (3 mục: Hôm nay, Danh mục, Tài khoản; nút chuyển Crypto / Cổ phiếu VN), manifest, icon, service worker, API rút gọn `/app.json`. Chỉ đọc, không có nút đặt lệnh. → Test; xem trên trình duyệt ở 375px, sáng và tối. *(Gói dữ liệu 829 KB → 31 KB sau nén.)*
- [x] **P20.2** Chạy không cần server: GitHub Actions chạy `export-app` mỗi 4 giờ, đăng dữ liệu và trang tĩnh lên GitHub Pages (thay Railway). → Lần chạy thật thành công. *(2027-01-01: run `53130939324` thành công trong 1 phút 49 giây; `https://phduong21.github.io/random-thought/app.json` trả 200. GitHub tự tắt lịch nếu repo không có hoạt động trong 60 ngày.)*
- [x] **P20.7** Nghiên cứu thuật toán cổ phiếu VN (D-14, D-15). → Report thật. *(Cả hai `REJECTED`; số liệu ở C.)*
- [x] **P20.8** Paper `vn_blend` trong app: danh mục, việc của phiên tới, xếp hạng 15 mã kèm lý do. → Test: quyết định cũ không đổi khi dữ liệu bị sửa; mất state thì dựng lại giống hệt; thiếu một mã thì hoãn cả lượt. Xem trên giả lập.
- [x] **P20.9** Tín hiệu hành động: vùng mua, cắt lỗ, số lượng, hạn; thẻ "Việc cần làm"; "Sổ của tôi"; thông báo trong app. → Test; chạy trọn luồng trên giả lập (nhận thông báo → ghi đã mua → theo dõi). *(D-16)*
- [ ] **P20.10** Số liệu tự cập nhật đều. → Nhiều lượt tự động liên tiếp thành công. *(Lịch của GitHub chưa chạy lần nào đến 17:26 UTC ngày 2027-01-01, nên dùng thêm cron-job.org gọi workflow mỗi giờ ở phút 02; lượt bấm tay 17:42 UTC chạy được. Mã truy cập do bạn tạo, chỉ có quyền Actions của repo này, hết hạn 2028-01-01.)*
- [x] **P20.12** So sánh bản tính lại với bản đã lưu bỏ qua sai số dấu phẩy động (1 phần tỷ), vẫn báo lỗi khi lệch thật và ghi rõ trường nào lệch. → Test. *(Lỗi gặp thật trên GitHub: danh mục crypto quan sát lúc báo lệch lúc không. Giả thuyết là do máy chạy khác CPU, chưa chứng minh; thông báo mới sẽ cho biết nếu sai.)*
- [x] **P20.11** Bỏ dữ liệu tiền ảo khỏi app iOS: tab danh mục crypto (đã bị loại), 12 coin quan sát, vốn mẫu. Giữ các tín hiệu BTC/ETH đã qua, chỉ ghi giá và % lãi lỗ. → Build và xem từng màn hình trên giả lập với dữ liệu thật. *(Dữ liệu gốc, sổ ghi kiểm định và `app.json` không đổi.)*
- [ ] **P20.5** App iOS thật tên **Mướp** (SwiftUI, `ios/`, mã `com.duongpham.muop`), đọc `app.json` từ Pages, không có nút đặt lệnh. → Cài và mở được trên iPhone thật. *(Đã lên TestFlight 2027-01-01, nhóm nội bộ "Chu meo" chỉ có tài khoản của bạn; bản TestFlight hết hạn sau 90 ngày. Chờ bạn mở trên máy thật.)*
- [ ] **P20.3** Thông báo đẩy khi có tín hiệu. → Nhận được trên iPhone thật. *(Đã viết phần gửi qua APNs và test chữ ký; chờ bạn tạo khóa và nhập vào GitHub Secrets.)*
- [x] **P20.4** Chứng khoán VN khung ngày: nguồn dữ liệu, luật khớp lệnh, khai báo trước chiến lược rồi mới kiểm định. → D-13 và report thật. *(`REJECTED` ngay ở development; validation và holdout 2020–2026 **chưa mở**. Số liệu ở C.)*
- [x] **P20.6** Phân tích thị trường HOSE hằng ngày trong app (chỉ mô tả, không phải tín hiệu). → Test; chạy thật với dữ liệu 2026-12-31; xem trên giả lập.

---

## C. Test đã chạy & kết quả đáng chú ý

- **Validation (2023-02-14 → 2024-12-14), 12 cấu hình, protocol đã đóng băng trước:**
  - A 4h BTC, A 4h BTC+ETH và A 1h BTC đạt `PAPER_CANDIDATE`.
  - A 4h ETH bị `REJECTED`: lệnh thắng lớn nhất chiếm 89% lợi nhuận.
  - A 1h ETH bị `REJECTED`: expectancy âm.
  - A 1h BTC+ETH bị `REJECTED`: âm ở chi phí stress, và lệnh thắng lớn nhất chiếm 65% lợi nhuận.
  - Cả 6 cấu hình B đều `INSUFFICIENT_EVIDENCE`: chỉ 1–24 lệnh, phần lớn có expectancy âm.
  - Các ứng viên đều kém xa buy-and-hold BTC (+364%) nhưng có DD thấp hơn nhiều. Lợi nhuận đến gần như hoàn toàn từ tháng bull; tháng bear và sideways đều âm.
  - Bootstrap trên validation cho P(expectancy ≤ 0) từ 5% đến 14%.
  - A 1h BTC chuyển sang âm khi slippage 20 bps.
- **Holdout cuối (2024-12-14 → 2026-10-15, thị trường giảm: BTC −20%, ETH −38%), chạy đúng một lần cho 3 ứng viên đã đóng băng:**
  - A 4h BTC → `REJECTED`: +0,5%, expectancy +1,33 USDT/lệnh nhưng −0,39 khi chịu chi phí stress.
  - A 1h BTC → `REJECTED`: −10,0%, PF 0,73, expectancy −7,87 USDT/lệnh.
  - **A 4h BTC+ETH → `PAPER_CANDIDATE`**: +3,75%, DD −9,0%, 80 lệnh, PF 1,15, expectancy +4,69 USDT/lệnh (+3,09 khi chịu chi phí stress).
    - Bootstrap 90% CI của expectancy là [−13,0; +25,6] và P(≤ 0) = 36%, tức chưa có ý nghĩa thống kê.
    - Lãi chủ yếu đến từ ETH (+333 so với BTC +42 USDT).
  - Trạng thái holdout của A 1h và A 4h giờ là `EVALUATED_ONCE`; của B là `UNTOUCHED`.
- **So sánh horizon (P8.8):** horizon thời gian của tham số giải thích phần lớn khác biệt giữa 1h và 4h, nhiều hơn kích thước nến. Xem `reports/comparisons/horizon_normalized_validation/`.
- **GĐ 10 (MTF):**
  - Nến 1d: BTC và ETH mỗi cặp 3.346 nến, không thiếu nến nào, ACCEPTED (manifest `a8b4c209b9f841f5`).
  - As-of join qua 6 test leakage, gồm: quyết định 1h trước và sau lúc nến 4h đóng; nến 4h đang hình thành không ảnh hưởng tới quá khứ; nến 4h bị thiếu thì chặn entry.
  - **Biến thể `trend_breakout_mtf` 1h không cải thiện được** ở cả 6 phép so sánh (development và validation, với BTC, ETH, BTC+ETH) và không giảm DD, nên không được dùng. Chi tiết ở `reports/comparisons/mtf_vs_baseline_1h/`.
  - Baseline 1h chạy lại trên manifest mới cho kết quả giống hệt, xác nhận tái lập được.
- **2026-10-15 (GĐ 9):** `uv run pytest`: 328 passed (14 test paper). Đã kiểm:
  - từ chối chạy khi có credential (cả biến môi trường lẫn `.env`);
  - lưu kết quả idempotent; restart không sinh trùng; entry đang chờ ở cuối cycle được fill đúng một lần ở cycle sau, tại open của nến tiếp theo;
  - paper khớp hoàn toàn với backtest trên cùng tập nến (0 decision lệch, 0 order lệch);
  - có cảnh báo khi dữ liệu stale hoặc fetch lỗi; nến sau gap bị chặn entry (`DATA_GAP`);
  - phát hiện DIVERGENCE và lỗi kế toán (alert CRITICAL); reset breaker thủ công được áp dụng đúng khi replay.
- **Paper thật (một cycle thử):** sync Binance OK, dữ liệu không stale, đã tạo account `PAPER:trend_breakout:0.1.0:4h:BTC+ETH:945247253b10`. Paper bắt đầu sau nến đóng lúc 2026-10-15 16:00 UTC; chưa có decision nào vì chưa có nến mới đóng.
- **2027-01-01 (nghiên cứu thuật toán cổ phiếu VN, D-14 và D-15):** ba giả thuyết, cả ba đều trượt. Dữ liệu lịch sử VN đã dùng hết.

    | Chiến lược | Giai đoạn kiểm (chưa dùng để thiết kế) | Lãi | Sharpe | Max DD | Giỏ đều | VNINDEX + cổ tức | Phân vị so với ngẫu nhiên |
    |---|---|---:|---:|---:|---:|---:|---:|
    | D-14 `vn_leaders` | 2020-01 → 2023-06 | +32,9% | 0,70 | −30,9% | +65,8% / 0,72 | +24,7% / 0,41 | 77,2 |
    | D-15 `vn_blend` | 2023-07 → 2026-12 | +18,9% | 0,43 | −19,3% | +10,8% / 0,25 | +51,2% / 0,74 | **99,3** |

  - **D-14 → `REJECTED`:** hơn VNINDEX nhưng không hơn giỏ đều (bootstrap 0,51); chỉ 33% luật lân cận đạt; chi phí 31% lợi nhuận gộp.
  - **D-15 → `REJECTED`:** hơn giỏ đều và hơn hẳn ngẫu nhiên, nhưng thua VNINDEX (bootstrap 0,83); không luật lân cận nào hơn VNINDEX; chi phí 34%.
  - **Diễn giải:** cách chọn mã có vẻ có tác dụng so với chọn bừa trong cùng nhóm. Nhưng danh mục 10 mã chia đều không theo kịp VNINDEX khi chỉ số được kéo bởi vài mã vốn hóa rất lớn (2025: +44%). Với người có thể mua quỹ ETF theo chỉ số, thuật toán này **chưa chứng minh được lý do để dùng**.
  - **Yếu tố đã xem** trên 2014–2023: chỉ ghép nhiều nhóm mới dương ở cả 4 giai đoạn con; P/E và P/B rẻ không có tác dụng.
  - **Tiếp theo:** chỉ paper mới cho bằng chứng mới. `vn_blend` chạy paper dạng quan sát từ 2026-12-31, lần chọn đầu 2027-01-04. Quyết định mỗi tuần được lưu lại và không bao giờ tính lại. Không kết luận trước 52 tuần.
- **2027-01-01 (chứng khoán VN, D-13 đóng băng lúc 11:31 UTC, trước mọi code chiến lược):**
  - **Dữ liệu:** VNDirect, 1.976 mã (461 mã đã hủy niêm yết), từ 2013-01-02; 831 mã từng giao dịch trên HOSE. Chỉ 15 bước giá vượt biên độ trong cả lịch sử, không mã nào đủ thanh khoản để vào universe.
  - **Development 2014-06-30 → 2019-12-31:**

    | | Lợi nhuận | Sharpe | Max DD |
    |---|---:|---:|---:|
    | Chiến lược momentum | −8,6% | −0,03 | −33,6% |
    | Slippage ×2 | −11,8% | −0,07 | −34,1% |
    | Giỏ đều cùng universe | −16,8% | −0,15 | −36,0% |
    | VNINDEX | +66,2% | 0,68 | −27,1% |

    - Tính độc lập, không phí, không lô: chiến lược −2,8%, giỏ đều −4%. Vậy lỗ không phải do phí hay do lỗi mô phỏng.
    - VNINDEX tăng nhờ vài mã vốn hóa rất lớn (VIC, VCB, BID); nhóm giao dịch sôi động có nhiều mã rơi sâu (HAG, HAI, OGC).
    - Một mã (BHS, sáp nhập 2017) bị tính mất trắng theo luật đã khai báo, nên kết quả hơi bi quan.
  - **Quyết định:** `REJECTED`. Không dùng lần sửa nào, không mở validation và holdout, để dành cho giả thuyết khác.
- **2026-10-20 (GĐ 15–19, danh mục nến ngày; thiết kế D-12 khai báo trước):**
  - `uv run pytest`: **453 passed** (37 test mới); `ruff check` và `ruff format --check` sạch.
  - **Dữ liệu:** 495 cặp USDT; 492 qua cổng chất lượng; funding 208 perp. Universe trung bình: U2 9,4 coin, U3 24,1 coin.
  - **Development 2018-01 → 2023-01 (in-sample, không phải bằng chứng):**

    | Run | Lợi nhuận | CAGR | Vol | Sharpe | Max DD | Đầu tư TB |
    |---|---:|---:|---:|---:|---:|---:|
    | P U2 | +75,5% | 11,9% | 18,9% | 0,69 | −28,5% | 20% |
    | P U1 (BTC+ETH) | +80,9% | 12,6% | 18,5% | 0,73 | −23,6% | 21% |
    | P U3 | +36,3% | 6,4% | 17,5% | 0,44 | −34,3% | 18% |
    | Giỏ đều U2 | −48,6% | −12,5% | 85% | 0,28 | −84,9% | 96% |
    | BTC mua và giữ | +23,4% | 4,3% | 75% | 0,44 | −81,2% | 100% |
    | Tiền mặt 4% | +21,7% | | | | | |

    - Theo năm, P U2: 2018 −15%, 2019 +15%, 2020 +47%, 2021 +63%, 2022 −26%.
    - Không dùng lần sửa nào.
  - **Validation 2023-01 → 2024-12-14** (một lần; `PORTFOLIO_PROTOCOL` `858d6cd6…`; N = 49 cấu hình đã thử):

    | Run | Lợi nhuận | Sharpe | Max DD | Chi phí / gộp |
    |---|---:|---:|---:|---:|
    | **P U2** | +84,0% | 1,65 | −19,1% | 3,9% |
    | P+S3 U2 | +82,0% | 1,78 | −17,4% | 3,9% |
    | P U2, slippage ×2 | +82,3% | 1,62 | −19,3% | 5,2% |
    | Giỏ đều U2 | +341% | 1,49 | −45,3% | 1,4% |
    | Giỏ theo thanh khoản U2 | +443% | 1,90 | −33,6% | |
    | BTC mua và giữ | +509% | 2,14 | −26,2% | |
    | Tiền mặt 4% | +8,0% | | | |

    - **P → `REJECTED`.**
      - Qua: DSR 0,953; Sharpe 1,65 > 1,49; DD 19% ≤ 60% × 45%; chi phí 3,9%; phân vị ngẫu nhiên 91,4; tháng giảm −4,9% so với −15,1%; Sharpe(U3) − Sharpe(U2) = −0,42.
      - Trượt: **PBO 0,32** (cần < 0,20); **bootstrap P(hiệu Sharpe ≤ 0) = 0,28** (cần ≤ 0,10); **tháng tăng TB +7,0% so với +22,0%** của giỏ đều.
    - **P+S3 → `REJECTED`** (cùng 3 lý do; bootstrap 0,17). So với P: P(Sharpe không hơn) = 0,18 > 0,10, nên **S3 không bật**.
    - 36 cấu hình của lưới có Sharpe validation từ 1,12 đến 1,97 (trung vị 1,59). Danh mục ngẫu nhiên: p5 / p50 / p95 Sharpe = 0,93 / 1,33 / 1,72.
    - Diễn giải: danh mục giảm rủi ro rất tốt (DD ≈ 40% của giỏ đều), nhưng chỉ đầu tư trung bình 30% vốn nên bỏ lỡ phần lớn đà tăng. Lợi thế về Sharpe nhỏ và không có ý nghĩa thống kê. PBO 0,32 cho thấy lưới tham số không ổn định.
  - **Pseudo-OOS 2024-12-14 → 2026-10-15** (đã "biết", chỉ báo cáo; cùng cửa sổ với holdout của A):
    - P U2 −5,4%, DD −27,3%; P U1 −8,8%; P U3 −24,8%.
    - Cùng kỳ: giỏ đều U2 −48,7% (DD −64,6%), BTC −19,6% (DD −53%), A 4h BTC+ETH +3,75%, tiền mặt 4% +7,5%.
    - Survivorship U3: 36/64 coin từng nắm giữ niêm yết từ 2021 trở đi, đóng góp −1.762 trên tổng −2.478 USDT.
  - **Paper (P19.1):** tài khoản `PAPER:portfolio_tsmom_xsmom:0.1.0:1d:U2:a77d587f3b65`, role `observation`, mốc 2026-10-20 00:00 UTC. Lần cân lại đầu tiên: thứ Hai 2026-10-26. Tập 125 coin chốt lúc đóng băng.
    - Test: paper khớp từng ngày với backtest; restart không trùng; xóa SQLite thì dựng lại giống hệt; nến bị sửa thì báo DIVERGENCE.
    - Chạy thử cục bộ (state tạm, mốc 2026-08-03 chỉ để xem): 11 lần cân lại, 31 lệnh. Account BTC+ETH vẫn là `…945247253b10`.
- **2026-10-16 (bước 0 trước GĐ 14, sửa vận hành theo review):**
  - **Git:** commit baseline đầu tiên `57d8f71` (mã cũ `7a5f380`; 2027-01-01 viết lại 3 commit đầu để đổi sang email ẩn của GitHub, nội dung không đổi; ledger vẫn ghi mã cũ) (146 file; `data/`, `reports/`, `state/` không commit). Tên tác giả `phduong21` chỉ đặt trong cấu hình git của repo này. Các thay đổi của bước 0 **chưa commit**.
  - **Watchdog và `/healthz` thật:**
    - Railway chỉ gọi healthcheck lúc deploy, không theo dõi liên tục (đã đối chiếu tài liệu của Railway).
    - Vì vậy tiến trình tự thoát khi luồng của vòng tự chạy chết, hoặc khi quá 45 phút không có tick nào (riêng lúc khởi động được chờ 20 phút). Railway sẽ khởi động lại theo `restartPolicy: ALWAYS`; replay idempotent nên không mất gì.
    - `/healthz` trả 503 kèm lý do khi vòng tự chạy không khỏe. Khi thoát, hệ thống ghi alert `LOOP_UNHEALTHY`.
  - **Mốc bắt đầu riêng cho từng tài khoản** (`paper_start_utc` trong `paper.yaml`):
    - Tài khoản mới sẽ không replay những nến đóng trước khi nó được thêm.
    - Đổi mốc của một tài khoản đã có dữ liệu thì tài khoản đó bị chặn (`FAILED` kèm alert `PAPER_START_CHANGED`), thay vì lệch âm thầm.
    - 13 tài khoản hiện có vẫn dùng mốc chung 2026-10-15 16:00 UTC (N-36).
  - `uv run pytest`: **384 passed**; `ruff` sạch. Chạy thử dashboard cục bộ: `/healthz` trả 200 cả lúc khởi động lẫn sau tick đầu; 13 tài khoản OK, không có alert.
  - Đã gửi deploy lên Railway (`13d2cc04`). Theo yêu cầu của bạn, **chưa kiểm tra trạng thái live sau deploy này**.
- **2026-10-16 (GĐ 13: đo lại A 4h và biến thể; thiết kế khai báo trước ở D-10):**
  - `uv run pytest`: **379 passed**; `ruff` sạch. Chạy lại backtest BTC 4h development: các file kết quả giống hệt từng byte sau mọi thay đổi code.
  - **Benchmark vào lệnh ngẫu nhiên** (BTC+ETH 4h; mỗi giai đoạn 1.000 lần, chạy xong trong khoảng 10 phút). File: `reports/benchmarks/trend_breakout-4h-BTC+ETH-20261016T164906/`.
    - Bản replay của A trong benchmark khớp đúng kết quả đã lưu: validation 81 lệnh / 1.928,42 USDT; holdout 80 lệnh / 375,34 USDT.

    | Giai đoạn | A: lệnh / net | Ngẫu nhiên: số lệnh TB; net p5 / p50 / p95 | Phân vị của A (net / expectancy) | Kết luận theo D-10 | Block bootstrap P(≤ 0) |
    |---|---|---|---|---|---:|
    | Development (in-sample) | 194 / +13.773 | 170; +3.261 / +6.027 / +9.434 | 99,9 / 99,6 | ENTRY_HAS_VALUE | 0,0002 |
    | Validation | 81 / +1.928 | 71; −225 / +772 / +1.799 | 96,3 / 91,5 | ENTRY_HAS_VALUE (theo expectancy chỉ ở mức "yếu") | 0,055 |
    | Holdout | 80 / +375 | 70; −627 / +323 / +1.457 | 53,6 / 50,6 | **NO_EVIDENCE_OVER_RANDOM** | 0,382 |

    - Hạn chế: chỉ hiệu chỉnh `p` một lần, nên số lệnh ngẫu nhiên thấp hơn A khoảng 12%. Điều này hơi nghiêng phân vị net về phía A; phân vị expectancy không bị ảnh hưởng.
    - Diễn giải: 68% số lần chạy ngẫu nhiên trên holdout cũng có lãi. Phần lãi của A trên holdout đến từ bộ lọc xu hướng, stop và cách thoát lệnh, không phải từ breakout. Lợi thế của breakout giảm dần qua các giai đoạn: 99,9 → 96 → 54.
  - **Tiền mặt có lãi** (holdout, 1,83 năm):
    - Cách (a), tiền nhàn rỗi không sinh lãi: A +3,75% so với tiền mặt +7,46% ở mức 4%/năm → A **thua 3,7%**.
    - Cách (b), tiền nhàn rỗi cũng sinh lãi: A cộng lãi tiền nhàn rỗi = +10,85% → **hơn tiền mặt 3,4%**.
    - Kết luận: nhận định "A thua tiền mặt (Critical)" ở bản review trước chỉ đúng với cách (a); đã hạ xuống mức Medium.
  - **Block bootstrap theo tháng** cho các cấu hình từng đạt `PAPER_CANDIDATE`, đều trên validation + holdout gộp:
    - A 4h BTC+ETH: P(≤ 0) = 0,090 (bootstrap i.i.d. trên riêng holdout trước đây là 0,36);
    - A 4h BTC: 0,104;
    - A 1h BTC: 0,438.
  - **Biến thể (holdout 2024-12-14 → 2026-10-15 của 7 coin, chạy đúng một lần; kế hoạch đóng băng `1155fe1d…`) — cả 3 đều `REJECTED`:**

    | Biến thể | Lệnh | Net | DD | Expectancy (cơ bản / 10 bps) | Lệnh thắng lớn nhất | Block P(≤ 0) | Trượt ở |
    |---|---:|---:|---:|---|---:|---:|---|
    | V1 giỏ | 194 | +13,5% | −14,4% | +6,95 / +4,50 | 56% | 0,284 | tập trung lợi nhuận; không có ý nghĩa thống kê |
    | V2 + lọc BTC | 157 | +5,5% | −12,8% | +3,51 / +1,03 | 131% | 0,406 | tập trung lợi nhuận; không có ý nghĩa thống kê |
    | V3 chandelier | 161 | −8,4% | −16,2% | −5,20 / −6,69 | — | 0,723 | lỗ; vượt DD |

    - Tham khảo (không phải gate): development V1 / V2 / V3 = +181% / +377% / +300%; validation = +76% / +31% / −15%. Breaker 15% khóa entry đến hết giai đoạn, nên chi phối mạnh kết quả của giỏ nhiều vị thế.
    - Lọc theo BTC và thoát chandelier **không cải thiện** kết quả trên dữ liệu sạch.
- **2026-10-16 (mở rộng coin, GĐ 12):**
  - **Chọn coin** (`data rank-universe --freeze`): xếp hạng 511 cặp USDT đang giao dịch theo quote volume giai đoạn 2022-02-14 → 2023-02-14. Chọn 8 coin: BNB, SOL, XRP, LUNA, DOGE, AVAX, ADA, NEAR. File: `reports/universe/ranking.csv`.
  - **LUNA bị cổng chất lượng dữ liệu loại** (thiếu 0,80% số nến, ngưỡng 0,5%). Mã `LUNA/USDT` trên Binance thực ra là hai tài sản nối nhau: LUNA cũ đến 2022-05-13, rồi trống 18 ngày, rồi LUNA 2.0 từ 2022-05-31. Coin này không được thay bằng coin khác. Còn lại **7 coin**, manifest `5e8601dbbd2bdcc6`.
  - **P12.4:** chạy lại backtest BTC 4h development. `trades.csv`, `equity_curve.csv`, `drawdown.csv`, `monthly_returns.csv` giống hệt từng byte so với run trước; benchmark và mọi metric đều trùng.
  - **Development (in-sample, không phải bằng chứng):** cả 7 coin đều có lãi (từ +4% NEAR đến +54% DOGE), 43–91 lệnh. Reconcile khớp (< 1e-11). Breaker của BNB kích hoạt 2021-02-23 (−17,1%, giá gap qua stop) và khóa entry đến hết giai đoạn, đúng thiết kế D-04.
  - **Validation (2023-02-14 → 2024-12-14), protocol đóng băng `547e68a5…`, mỗi coin một tài khoản riêng — cả 7 đều `REJECTED`:**

    | Coin | Lệnh | Net | PF | Lệnh thắng lớn nhất / lợi nhuận | Bỏ lệnh thắng lớn nhất | Bootstrap P(≤ 0) | Lý do trượt |
    |---|---:|---:|---:|---:|---:|---:|---|
    | BNB | 52 | −4,7% | 0,73 | — | −927 | — | expectancy âm (cả base lẫn stress); WF 48% |
    | SOL | 46 | +10,7% | 1,90 | 65% | +373 | 0,10 | tập trung lợi nhuận |
    | XRP | 31 | +18,2% | 2,66 | 91% | +167 | 0,14 | tập trung lợi nhuận |
    | DOGE | 37 | +14,5% | 2,22 | 54% | +674 | 0,10 | tập trung lợi nhuận; WF 48% |
    | AVAX | 35 | +14,7% | 2,47 | 50,35% | +731 | 0,07 | tập trung lợi nhuận (vượt ngưỡng 50% rất sát; không chỉnh cổng) |
    | ADA | 41 | +8,7% | 1,66 | 81% | +167 | 0,18 | tập trung lợi nhuận |
    | NEAR | 39 | +4,7% | 1,46 | 95% | +21 | 0,25 | tập trung lợi nhuận |

    - Cùng giai đoạn, buy-and-hold từng coin đạt +146% đến +979%; strategy kém xa.
    - Kiểu kết quả lặp lại: 6/7 coin có expectancy dương nhưng lợi nhuận dồn vào 1 lệnh thắng lớn. Đây đúng là điểm yếu mà gate được đặt ra để chặn, và cũng là điểm yếu của ứng viên BTC+ETH.
  - `uv run pytest`: **361 passed**; `ruff check` và `ruff format --check` sạch.
  - Dashboard nhiều tài khoản: chạy thử với state tạm (BTC+ETH cùng hai tài khoản thử SOL và DOGE, không phải đề xuất). Kiểm tra trên trình duyệt: bảng tổng quan, chuyển tab, tab đã chọn vẫn giữ sau khi tải lại, mobile 375px không cuộn ngang. Account BTC+ETH vẫn giữ mã `…945247253b10`.
- **2026-10-16 (Railway, P9.14):**
  - Tạo project `random-thought-paper`, service `paper` ở region `sin` (Singapore), 1 replica. Volume 5 GB gắn tại `/data`; volume được tạo ở `sfo` rồi tự chuyển sang `sin` ở lần deploy đầu.
  - Deploy `e157b33b` → SUCCESS. Log: tải 20.068 nến 4h cho BTC và ETH từ Binance (Singapore không bị chặn); `paper cycle` OK.
  - Kiểm tra công khai: `/healthz` 200, `/` 200, POST 501 (chỉ đọc). `/api/state`: cùng account `…945247253b10`, mốc 2026-10-15 16:00 UTC, 5 nến, equity 10.000, cả hai coin đứng ngoài, không có alert. Đã xem trang trên trình duyệt.
- **2026-10-16 (container, P9.13):**
  - `uv run pytest`: **351 passed**; `ruff` sạch.
  - Docker image (python:3.12-slim + uv 0.13.1) chạy thật trên volume trống: tải 20.068 nến 4h mỗi coin, dựng account `…945247253b10` từ 2026-10-15 16:00 UTC, gồm 5 nến và 10 quyết định (cả hai coin đứng ngoài), không có alert.
  - Sau `docker restart` và sau khi tạo container mới trên cùng volume: vẫn 10 quyết định với 10 key khác nhau, không chạy cycle thừa.
  - Thử cài trong container sạch đã tìm ra 2 lỗi thật, đều đã sửa:
    - `.gitignore` (và mẫu loại trừ khi copy) dùng `data/` không neo, nên loại nhầm cả `src/quant_trading/data/`. Đã neo thành `/data/`, `/state/`, `/reports/`, `/logs/`.
    - Linux tối giản thiếu dữ liệu múi giờ IANA nên pyarrow lỗi. Đã thêm dependency `tzdata`.
- **2026-10-15 (dashboard, P9.11–P9.12):**
  - `uv run pytest`: **348 passed**, gồm 12 test mới:
    - gợi ý cho từng loại quyết định;
    - vị thế suy ra từ lệnh đã khớp;
    - lãi/lỗ đã chốt khớp với vốn ảo;
    - server chỉ bind 127.0.0.1; POST trả về 501, đường dẫn lạ trả về 404;
    - vòng chỉ chạy khi đến hạn và vẫn tiếp tục khi gặp lỗi.
  - `ruff check` và `ruff format --check` sạch.
  - Đã xem trang trên trình duyệt (desktop và mobile 375px, không cuộn ngang).
  - Chạy thật trên Mac: sync Binance OK; trang hiển thị account thật, chưa có quyết định vì nến 4h đầu tiên sau mốc bắt đầu paper đóng lúc 2026-10-15 20:00 UTC.
  - Ghi chú độ tin cậy trong `paper.yaml` đã đối chiếu với `summary.md` của holdout: +3,75%, DD −8,98%, 80 lệnh, PF 1,15, win rate 28,7%, P(≤ 0) = 0,3614.
- **Cuối GĐ 11 (nghiệm thu):**
  - `uv run pytest`: **336 passed** (276 unit, 41 integration, 18 backtest_bias); `ruff check` và `ruff format --check` đều sạch.
  - **P11.2:** chạy lại `backtest --strategy configs/strategies/trend_breakout_4h.yaml --symbols BTC/USDT --period development` theo đúng README. `trades.csv` và `equity_curve.csv` giống hệt từng byte so với run trước, mọi metric trùng, dù manifest dữ liệu đã đổi từ `a319…` sang `a8b4…`.
  - **P11.4:** cả 14 mục DoD ở §17 của requirements và 13 mục ở §16 của spec đều có bằng chứng (bảng trong README). Mục duy nhất còn mở là giai đoạn quan sát paper (P9.9–P9.10).
- **2026-10-15 (cuối GĐ 8):** `uv run pytest`: 315 passed. `ruff check` sạch. Ledger có 2.529 experiment (không xóa run nào).
- **2026-10-15 (cuối GĐ 7):** `uv run pytest`: 295 passed. `ruff check` sạch. Strategy B pass §12.2 #1–#8 (16 test), gồm quy ước đếm time stop (nến vào lệnh = 1, intent tại close của e+19, fill ở open e+20).
- **2026-10-15 (cuối GĐ 6):** 277 passed.
  - Đã có test cho các phần: pipeline đầu-cuối, chặn holdout, tái lập, chi phí đơn điệu, leakage ở cấp decision, CLI.
  - Regression fixture đóng băng (`tests/fixtures/regression/`, 51 giao dịch) khớp từng giao dịch. Giao dịch đầu tiên đã kiểm tay: giá khớp, stop, quantity (lỗ đến stop = đúng 50 USDT) và net PnL.
- **Backtest thật Strategy A, giai đoạn DEVELOPMENT (2017-08-17 → 2023-02-14):** **chỉ là kết quả in-sample, KHÔNG phải bằng chứng edge.** Phí 10 bps và slippage 5 bps mỗi chiều; vốn ảo 10.000 USDT.

  | Cấu hình | Net return | Max DD | Số lệnh đóng | Profit factor | Sharpe | Thời gian trong thị trường |
  |---|---:|---:|---:|---:|---:|---:|
  | 1h BTC | +56,8% | −13,1% | 314 | 1,45 | 0,99 | 20% |
  | 1h ETH | +48,1% | −9,7% | 353 | 1,38 | 0,84 | 20% |
  | 1h BTC+ETH chung | +95,0% | −15,3% | 614 | 1,31 | 0,95 | 26% |
  | 4h BTC | +71,1% | −5,9% | 85 | 3,89 | 1,66 | 23% |
  | 4h ETH | +41,4% | −6,1% | 109 | 2,16 | 1,10 | 24% |
  | 4h BTC+ETH chung | +137,7% | −8,2% | 194 | 2,76 | 1,59 | 31% |

  - Cùng khoảng thời gian, buy-and-hold BTC đạt +409% với DD −84%; ETH đạt +398% với DD −94%. Strategy chỉ dùng trung bình 3–8% equity làm exposure, do risk 0,5% mỗi lệnh.
  - 1h tốn nhiều phí hơn hẳn: BTC 1h phí 2.276 + slippage 1.138 USDT, so với 4h là 316 + 158.
  - Breaker drawdown của danh mục chung 1h kích hoạt ngày 2022-08-10 (−15,17%) và khóa entry đến hết giai đoạn (154 ứng viên bị chặn), đúng thiết kế D-04.
  - Reconcile khớp ở cả 6 run (sai lệch < 1e-10). Không có đoạn nào bị invalid. Chạy lại cho kết quả giống hệt.
- **Backtest thật Strategy B, giai đoạn DEVELOPMENT (in-sample):**

  | Cấu hình | Net return | Số lệnh đóng | Ghi chú |
  |---|---:|---:|---|
  | 1h BTC | −3,5% | 28 | |
  | 1h ETH | −1,7% | 26 | run **INVALID** |
  | 1h BTC+ETH chung | −5,1% | 54 | run **INVALID** |
  | 4h BTC | 0% | 0 | |
  | 4h ETH | +0,15% | 1 | |
  | 4h BTC+ETH chung | +0,15% | 1 | |

  - Luật chính xác của B (RSI < 30 **và** close dưới BB dưới ở nến trước, trong xu hướng tăng) rất hiếm khi thỏa mãn; spec đã cảnh báo trường hợp này. **Không nới luật.** Nhiều khả năng nhãn sẽ là `INSUFFICIENT_EVIDENCE`.
  - Hai run INVALID là do một exit đang chờ rơi đúng vào gap dữ liệu thật của Binance ngày 2021-08-13 02:00–05:00 UTC (xem N-25).
- **Tương quan A–B (P7.6, lợi nhuận ngày, giai đoạn development):** từ −0,008 đến +0,0001. Tuy vậy B chỉ có 0–73 ngày hoạt động trên khoảng 2007 ngày, nên ước lượng rất yếu và không chứng minh được tính bổ trợ giữa A và B. File: `reports/comparisons/A_vs_B_development/`.
- **2026-10-15 (cuối GĐ 5):** 244 passed.
  - Strategy A pass toàn bộ §12.1 #1–#10 (19 test).
  - Risk engine pass §12.3 #1–#4 (19 test): lỗ đến stop ≤ 0,5% sau khi làm tròn và tính chi phí; tổng open risk ≤ 1%; cash và exposure BTC/ETH dùng chung; đủ các reason code chặn; drawdown breaker theo HWM ngày được latch lại; mọi entry đều đi qua risk.
- **2026-10-15 (cuối GĐ 3):** 206 passed. `ruff check` sạch.
  - Engine được test bằng strategy/risk giả lập: khớp lệnh ở next open, stop trong chính nến vào lệnh, stop gap, stop ưu tiên hơn close-exit.
  - Thứ tự 5 sự kiện trong một nến đúng §6.1.
  - Entry bị hủy khi thiếu nến kế tiếp; exit chờ mà gặp gap thì run bị đánh dấu invalid.
  - Cooldown chặn k+1..k+3; idempotency hoạt động; reconcile kế toán đúng.
- **2026-10-15 (cuối GĐ 2):** 146 passed (unit, integration, backtest_bias).
  - Indicator được kiểm bằng giá trị tính tay.
  - Test leakage: thêm spike tương lai, nối thêm nến tương lai, sửa từng nến tương lai. Feature quá khứ không đổi trong cả 4 config chiến lược.
- **Lock file:** xóa `.venv` rồi `uv sync --locked` lại cho ra package giống hệt (40 package).
- **Môi trường:** Python 3.12.15, uv 0.13.1, pandas 3.0.6, numpy 2.5.4, pyarrow 26.0.0, ccxt 4.5.88, pydantic 2.14.1.
- **Dữ liệu thật (P1.12), manifest `a319186c79f9f257`, cả 4 dataset ACCEPTED:**

  | Dataset | Số nến | Khoảng thời gian (UTC) | Nến thiếu | Số gap | Số đoạn |
  |---|---:|---|---:|---:|---:|
  | BTC/USDT 1h | 80.187 | 2017-08-17 04:00 → 2026-10-15 14:00 | 128 (0,16%) | 28 | 2 |
  | ETH/USDT 1h | 80.187 | 2017-08-17 04:00 → 2026-10-15 14:00 | 128 (0,16%) | 28 | 2 |
  | BTC/USDT 4h | 20.062 | 2017-08-17 04:00 → 2026-10-15 08:00 | 16 (0,08%) | 8 | 2 |
  | ETH/USDT 4h | 20.062 | 2017-08-17 04:00 → 2026-10-15 08:00 | 16 (0,08%) | 8 | 2 |

  - Gap lớn nhất là sự cố Binance 2018-02-08 (33 giờ); đây cũng là điểm tách đoạn duy nhất. Các gap còn lại ≤ 10 giờ.
  - Cảnh báo (không phải lỗi): nến volume = 0 (BTC 1h: 4, ETH 1h: 6, 4h: 1 mỗi cặp); nến có biên độ > 25% (BTC 1h: 5, ETH 1h: 10, BTC 4h: 9, ETH 4h: 20).
- **Sync lần 2 (P1.13):** chỉ yêu cầu từ sau nến cuối đã lưu; nhận 1 nến đang hình thành (bị loại); `added=0`, không trùng; 5 giây so với 51 giây ở lần đầu.
- **Đối chiếu 4h với 1h resample (P1.14):** so 20.024 nến 4h mỗi cặp (38 bucket thiếu nến 1h nên bỏ qua). BTC khớp 100%. ETH lệch 1 nến: 2017-09-09 20:00, open 298,62 (sàn) so với 298,76 (resample). Giữ nguyên dữ liệu sàn, không sửa.

## D. Ghi chú ngắn

### Việc cần bạn quyết định
- **Q-08 (P12.8):** Không coin mới nào đạt. Có muốn thêm vài coin đã bị loại thành tài khoản paper **"chỉ quan sát"** không? Nếu có, mỗi tài khoản ghi rõ nhãn `REJECTED`, gợi ý trên trang không đáng tin, và kết quả paper của chúng không được dùng làm bằng chứng để "cứu" chiến lược. Nếu không, giữ nguyên chỉ BTC+ETH.

### Quyết định đã chốt (2026-10-15; bạn đồng ý theo đề xuất)
- **D-01 (Q-01):** Dùng uv cài qua Homebrew và Python 3.12, pin trong `.python-version`; dependency khóa trong `uv.lock`.
- **D-07 (Q-07, cập nhật 2026-10-16):** Chạy paper 24/7 trên Railway, dashboard công khai và chỉ đọc (bạn chọn; số liệu chỉ là ảo). Ban đầu chọn chạy trên Mac, nhưng tiến trình trên Mac đã dừng sau ~20 phút. Đã cân nhắc Oracle Free rồi bỏ.
- **D-02 (Q-02):** Nguồn dữ liệu là Binance spot public API qua ccxt, không cần API key. Đã kiểm tra: BTCUSDT có nến từ 2017-08-17.
- **D-03 (Q-03):** Bộ nhãn đánh giá hợp nhất:
  - `RESEARCH_ONLY`
  - `INSUFFICIENT_EVIDENCE`
  - `REJECTED`
  - `PAPER_CANDIDATE` (tương đương `RESEARCH_CANDIDATE` trong requirements)
  - `PAPER_OBSERVED`
  - `LIVE_REVIEW_REQUIRED` (chỉ dự phòng, không bao giờ tự cấp quyền trade thật)
- **D-04 (Q-04):** Drawdown breaker trong backtest giữ đúng spec: đã kích hoạt thì khóa entry đến hết run, vẫn cho exit, và report ghi rõ thời điểm kích hoạt.
- **D-05 (Q-05):** Walk-forward dùng cửa sổ rolling 24/3/3 tháng và báo cáo cả (a) baseline cố định theo từng cửa sổ lẫn (b) tham số chọn trong ma trận khai báo trước, chỉ trên cửa sổ train. Walk-forward chỉ chạy trên development + validation (`include_holdout: false`).
- **D-06 (Q-06):** Mỗi experiment ghi git commit (nếu có), cờ dirty và hash nội dung mã nguồn. Tôi chỉ commit khi bạn yêu cầu.

- **D-08 (2026-10-16, bạn chọn "cách 1"; khai báo trước khi xem bất kỳ kết quả nào của coin mới):**
  - **Chiến lược:** Strategy A 4h `trend_breakout` v0.1.0. Tham số giống hệt baseline đã đóng băng; không chạy biến thể mới, không nới luật. Dùng file config riêng (`trend_breakout_4h_alts.yaml`) vì danh sách coin hợp lệ nằm trong config hash; file BTC/ETH không đổi, nên protocol và account paper hiện tại cũng không đổi.
  - **Vũ trụ coin:** cặp spot `*/USDT` đang giao dịch trên Binance hôm nay, bỏ stablecoin, tiền pháp định, tài sản neo giá (vàng) và token wrapped. Coi là stablecoin nếu nằm trong danh sách loại trừ, hoặc nếu trung vị giá đóng cửa ngày trong cửa sổ xếp hạng nằm trong khoảng 0,95–1,05 USDT.
  - **Điều kiện lịch sử:** nến ngày đầu tiên phải có từ 2021-02-14 trở về trước, để có ít nhất 2 năm dữ liệu development trước mốc 2023-02-14.
  - **Xếp hạng:** tổng khối lượng giao dịch quy ra USDT (quote volume, từ nến ngày) trong 12 tháng ngay trước validation, 2022-02-14 → 2023-02-14. Chỉ dùng thông tin đã có tại thời điểm đó. Lấy **8 coin đứng đầu**, không tính BTC và ETH.
  - **Quy trình:** mỗi coin là một tài khoản ảo riêng (N-05). Dùng cùng mốc chia, cùng gate, cùng ma trận robustness và cùng luật holdout. Holdout chạy đúng một lần cho mỗi coin đạt validation. **Không** ghép giỏ coin hay chọn lại sau khi đã thấy kết quả.
  - **Kết quả:** coin đạt cả validation lẫn holdout được thêm vào paper, mỗi coin một tài khoản riêng. Paper vẫn replay từ mốc cố định 2026-10-15 16:00 UTC; luật chọn coin không dùng dữ liệu nào sau mốc đó.
  - **Hạn chế đã biết:**
    - Survivorship: chỉ xét coin còn giao dịch hôm nay (cần cho paper). Coin đã bị gỡ như LUNA, hoặc đã đổi mã như MATIC → POL và FTM → S, bị loại ngay từ đầu.
    - Kiểm định nhiều lần: thử 8 coin thì vài coin có thể qua chỉ do may mắn.
    - Altcoin tương quan rất cao với BTC, nên các lệnh không độc lập.

- **D-10 (2026-10-16, bạn chọn "chạy ưu tiên 1 và 2"; khai báo trước khi chạy):**
  - **Ưu tiên 1 — đo lại A 4h, không đổi luật nào.**
    - **Đối tượng:** tài khoản chung BTC+ETH 4h (ứng viên đang paper), trên 3 giai đoạn development, validation và holdout.
    - **Benchmark vào lệnh ngẫu nhiên:**
      - Luật vào: bộ lọc xu hướng của A (close > EMA100, EMA20 > EMA100, feature hữu hạn), rồi vào lệnh ngẫu nhiên với xác suất `p` ở mỗi nến đủ điều kiện.
      - Giống hệt A ở: luật hủy khi gap ở open kế tiếp (`ENTRY_GAP_TOO_LARGE`), stop 2·ATR, thoát A2/A3, cooldown, risk và phí.
      - `p` hiệu chỉnh **chỉ theo số lệnh**: qua 200 lần chạy thử, sao cho số lệnh trung bình bằng số lệnh của A cùng giai đoạn.
      - Chạy 1.000 lần (seed 0–999) cho mỗi giai đoạn.
    - **Thống kê và cách đọc:**
      - Đo phân vị của A về net PnL và về expectancy trong phân phối ngẫu nhiên.
      - ≥ 95 nghĩa là điểm vào có giá trị; 75–95 là yếu, chưa kết luận; < 75 là không có bằng chứng điểm vào tốt hơn ngẫu nhiên.
    - **Tiền mặt có lãi:** r = 0/2/4/6%/năm, hai cách nhìn:
      - (a) tiền nhàn rỗi không sinh lãi, như backtest hiện tại; so A với chỉ giữ tiền mặt có lãi;
      - (b) tiền nhàn rỗi sinh lãi ở cả hai phía; khi đó phần A làm thêm = lãi từ giao dịch − phần lãi bỏ lỡ trên vốn đang đầu tư.
    - **Block bootstrap:**
      - Gom lệnh theo tháng thoát lệnh, lấy mẫu lại theo tháng 5.000 lần, tính P(expectancy ≤ 0).
      - Áp cho validation, holdout và validation + holdout của mọi cấu hình từng đạt `PAPER_CANDIDATE`.
  - **Ưu tiên 2 — 3 biến thể A 4h, đánh giá chính trên holdout (2024-12-14 → 2026-10-15) của 7 coin BNB, SOL, XRP, DOGE, AVAX, ADA, NEAR.**
    - **Biến thể:**
      - **V1 giỏ:** đúng luật A, một tài khoản chung cho 7 coin, `max_open_positions` 4 và `max_portfolio_open_risk_pct` 2%; các giới hạn khác giữ nguyên.
      - **V2 = V1 + lọc BTC:** chỉ vào lệnh khi BTC 4h tại cùng giờ đóng nến có close > EMA100 và EMA20 > EMA100. Thiếu nến BTC thì chặn entry.
      - **V3 = V1 + thoát chandelier:** thay A2 bằng "close < max(high của 22 nến gần nhất, tính cả nến t) − 3·ATR14". Giữ A3 và stop.
    - **Gate holdout cho mỗi biến thể** (chạy đúng một lần, nhãn `PAPER_CANDIDATE` chỉ khi qua hết):
      - ≥ 30 lệnh;
      - expectancy > 0 ở chi phí cơ bản và ở slippage 10 bps;
      - DD ≤ 15%;
      - lệnh thắng lớn nhất ≤ 50% net profit của holdout;
      - block bootstrap theo tháng P(≤ 0) ≤ 0,033, tức 0,10 chia cho 3 biến thể (Bonferroni).
    - **Ngoài gate:** development và validation chỉ để tham khảo, không dùng làm gate, vì validation của từng coin đã được xem ở GĐ 12.
    - Nếu nhiều biến thể cùng qua thì tất cả đều là ứng viên; không chọn "cái tốt nhất". Không sửa gì sau khi đóng băng.

- **D-11 (2026-10-16, bạn chọn "làm D11 và code thuật toán 1h"; khai báo trước khi viết code của C):**
  - **Chiến lược C `trend_pullback` v0.1.0**, khung 1h, bối cảnh từ nến 4h **đã đóng** (as-of join):
    - Tham số:
      - 4h EMA 20/100;
      - RSI(3), ngưỡng quá bán 15, cửa sổ setup 3 nến;
      - ATR(14);
      - gap tối đa 0,5·ATR; stop 2,0·ATR;
      - kênh thoát 12 nến; giữ tối đa 72 nến; cooldown 3.
    - **Vào lệnh tại close `t`:**
      - feature sẵn sàng, không ngay sau gap, đang flat, không cooldown;
      - 4h: `htf_close > htf_EMA100` và `htf_EMA20 > htf_EMA100` (thiếu hoặc cũ thì chặn);
      - `min(RSI3[t−3..t−1]) ≤ 15`;
      - `close[t] > high[t−1]` và `close[t] > open[t]`.
    - **Open `t+1`:** hủy nếu `open > close[t] + 0,5·ATR[t]` (`ENTRY_GAP_TOO_LARGE`) hoặc `open ≤ low[t]` (`PULLBACK_TRIGGER_FAILED_AT_NEXT_OPEN`). Stop = fill − 2·ATR[t].
    - **Thoát lệnh:** stop (ưu tiên); close < đáy 12 nến trước (`DONCHIAN_EXIT`); `htf_close < htf_EMA100` (`HTF_REGIME_EXIT`); giữ đủ 72 nến (`MAX_HOLDING_PERIOD`, nến vào lệnh = 1).
    - Risk dùng `risk.yaml` không đổi.
  - **Vũ trụ:** 14 coin, mỗi coin một tài khoản riêng: BTC, ETH, BNB, SOL, XRP, DOGE, AVAX, ADA, NEAR, ETC, TRX, DOT, ATOM, LINK. Thêm tài khoản chung BTC+ETH để tham khảo, không dùng làm gate.
  - **Sửa ở development:** tối đa 2 lần (v0.2, v0.3), **chỉ dựa trên development**, mỗi lần ghi freeze `STRATEGY_REVISION` vào ledger. Sau khi đóng băng protocol v2 thì không sửa nữa.
  - **Gate validation, mỗi coin** (2023-02-14 → 2024-12-14):
    1. ≥ 100 lệnh;
    2. expectancy > 0 ở chi phí cơ bản và ở slippage 20 bps;
    3. lợi nhuận gộp trước phí ≥ 2 × (phí + slippage);
    4. block bootstrap theo tháng P(≤ 0) ≤ 0,05;
    5. max DD ≤ 15%;
    6. lệnh thắng lớn nhất ≤ 50% net **và** bỏ 3 lệnh thắng lớn nhất vẫn còn lãi;
    7. walk-forward: hơn 50% cửa sổ dùng được có lãi, cần ≥ 6 cửa sổ;
    8. phân vị expectancy so với vào lệnh ngẫu nhiên ≥ 90.
    Mẫu không đủ thì nhãn là `INSUFFICIENT_EVIDENCE`; trượt khi mẫu đủ thì `REJECTED`.
  - **Benchmark ngẫu nhiên của C:**
    - Giữ bộ lọc 4h, feature sẵn sàng, luật gap, stop, cách thoát, risk và phí. Thay setup và trigger bằng một lần bốc ngẫu nhiên với xác suất `p`.
    - Hiệu chỉnh `p` lặp: 100 lần chạy thử, tối đa 6 vòng, tới khi số lệnh lệch ≤ 5%.
    - 500 lần chạy cho mỗi coin, mỗi giai đoạn. Thống kê là phân vị expectancy.
  - **Cổng gộp validation:**
    - Mỗi tháng lấy trung bình net PnL của 14 coin (coin không có lệnh tính là 0).
    - Block bootstrap theo tháng, 5.000 lần: P(≤ 0) ≤ 0,10.
    - Trượt thì không coin nào thành ứng viên.
  - **Kiểm tra holdout sạch** (2024-12-14 → 2026-10-15):
    - Chạy holdout một lần cho cả 5 coin ETC, TRX, DOT, ATOM, LINK, bất kể nhãn validation.
    - Trung bình tháng của 5 coin: block bootstrap P(≤ 0) ≤ 0,10, và tổng net > 0 ở slippage 20 bps.
    - Trượt thì không coin nào được lên paper.
  - **Holdout từng ứng viên** (đúng một lần; coin sạch dùng luôn lần chạy ở bước trên):
    - ≥ 40 lệnh;
    - expectancy > 0 ở chi phí cơ bản và ở 20 bps;
    - DD ≤ 15%;
    - lệnh thắng lớn nhất ≤ 50% và bỏ 3 lệnh lớn nhất vẫn lãi;
    - phân vị so với ngẫu nhiên ≥ 75.
    Ứng viên thuộc BTC, ETH hoặc 7 coin của GĐ 13 được ghi chú "holdout đã bị biết".
  - **Paper:** coin đạt chạy với role `candidate` và `paper_start_utc` riêng. Chỉ đánh giá hiệu quả khi đủ ≥ 30 lệnh mỗi coin. Tiêu chí vận hành: 0 lệch so với replay, 0 nến thiếu mà không có cảnh báo.
  - **Số lần thử:** ghi số experiment trong ledger lúc đóng băng vào báo cáo.
  - **Lần sửa 1 (v0.1.0 → v0.2.0), dựa trên development (in-sample) của 14 coin, trước khi đóng băng protocol v2:**
    - Đổi `max_holding_bars` từ 72 lên **240**; các biến thể robustness của tham số này thành 160 / 400. Không đổi gì khác.
    - Lý do:
      - 200 lệnh thoát do time stop có lợi nhuận gộp trung bình +16% và đóng góp +44.351 USDT, tức time stop đang cắt mất đuôi lãi. Điều này trái với giả thuyết "để lệnh thắng chạy".
      - Trung bình mỗi lệnh chỉ +0,39%, trong khi phí một vòng mua–bán khoảng 0,30%; lợi nhuận gộp chỉ bằng 1,26 lần chi phí.
    - Đã ghi `STRATEGY_REVISION` vào ledger trước khi chạy lại.
  - **Không dùng lần sửa 2.**
    - Kết quả development của v0.2.0 trên 14 coin (3.230 lệnh): net +13.700 USDT; 11/14 coin có lãi; lợi nhuận gộp bằng 1,8 lần chi phí; tỷ lệ lệnh thắng 28,6%.
    - Chẩn đoán theo ATR%, độ sâu RSI và khoảng cách giá 4h so với EMA không cho mẫu hình đơn điệu nào có lý do kinh tế: ATR% hình chữ U; nhịp càng sâu càng kém, ngược giả thuyết.
    - Chọn nhóm từ các bảng này là overfit, nên giữ nguyên v0.2.0.
  - **Bổ sung (17:4x UTC, trước mọi run của C; chép từ plan bản 2):**
    - **Ma trận robustness**, mỗi lần chỉ đổi một tham số:
      - `rsi_oversold` 10 / 20;
      - `setup_window` 2 / 5;
      - `exit_channel_lookback` 8 / 18;
      - `initial_stop_atr_multiple` 1,5 / 2,5;
      - `max_holding_bars` 48 / 120.
    - **Kịch bản chi phí:** slippage 5 / 10 / 20 bps.
    - **Walk-forward:** chọn tham số trong {baseline + các biến thể trên}, chỉ dựa trên cửa sổ train. Gate tính trên baseline.

- **D-12 (2026-10-20, bạn duyệt plan GĐ 15–19 và nói "OK, xong deploy luôn"; khai báo trước khi viết code chiến lược hay chạy bất kỳ run danh mục nào):**
  - **Phạm vi:** danh mục nến ngày, spot long/flat, không đòn bẩy, không bán khống. Dữ liệu chỉ lấy qua API công khai. Mọi tham số nằm trong `configs/portfolio.yaml`; file này được ghi vào ledger (`STRATEGY_PREREGISTRATION`) trước mọi code chiến lược.
  - **Đóng GĐ 14:** C bị loại ở cổng gộp validation (P(≤ 0) = 0,9946, ngưỡng 0,10), không có ứng viên. Theo lựa chọn của bạn, **không chạy** bước kiểm tra holdout sạch P14.7, để giữ holdout của ETC/TRX/DOT/ATOM/LINK chưa bị đụng. Đây là một lệch so với D-11.
  - **Dữ liệu (lệch có chủ đích so với plan):**
    - Nến ngày kèm quote volume được lưu vào **kho riêng** `data/panel/`, không sửa schema nến cũ. Lý do: sửa schema sẽ đổi manifest và hash của mọi run cũ và của tài khoản paper đang chạy.
    - Tập coin: danh sách mọi cặp spot `*/USDT` đang giao dịch tại thời điểm đóng băng (511 cặp), trừ `excluded_bases` của `universe.yaml`. Danh sách được ghi vào ledger.
    - Funding: chỉ tải cho coin từng nằm trong U3 ở bất kỳ lần cân lại nào. Phạm vi này chỉ tính từ khối lượng, không dùng kết quả chiến lược. Perp được ghép theo `BASEUSDT`, nếu không có thì `1000BASEUSDT`.
  - **Universe tại close `t`:**
    - đủ ≥ 180 nến ngày đến `t` và có nến đóng đúng lúc `t`;
    - ADV30 (trung bình quote volume 30 nến gần nhất) ≥ 5 triệu USDT;
    - độ lệch chuẩn lợi nhuận ngày 30 ngày ≥ 0,5%/ngày (dưới mức này coi là stablecoin);
    - xếp theo ADV30: U2 = top 10, U3 = top 30; U1 = BTC+ETH.
  - **Tín hiệu** (tính ở close thứ Hai 00:00 UTC, khớp ở open ngay sau; σ quy năm theo √365):
    - **S1:** điểm = trung bình 1[r20 > 0], 1[r60 > 0], 1[r120 > 0]; tỷ trọng thô = điểm / σ60.
    - **S2:** xếp hạng theo close[t−1] / close[t−29] − 1. Giữ n = min(N, max(3, ⌈0,2·N⌉)) coin đứng đầu, chỉ coin có giá trị > 0; tỷ trọng thô = 1 / σ60.
    - Mỗi sleeve được nhân hệ số để σ danh mục (theo hiệp phương sai 90 ngày) bằng 20%.
    - **P = gộp risk parity:** a·σ_S1 = b·σ_S2 với a + b = 1. Sleeve nào toàn tiền mặt thì P = sleeve còn lại; cả hai trống thì giữ tiền mặt. Sau đó scale lại về σ 20%, cắt 25% mỗi coin, rồi cắt tổng ≤ 100% theo tỷ lệ.
    - **S3 (biến thể bật/tắt):** F7 = funding trung bình 7 ngày. Nếu F7 > phân vị 90 của F7 hằng ngày trong 365 ngày trước (cần ≥ 180 giá trị) thì tỷ trọng coin × 0,5, phần cắt để tiền mặt. Coin không có perp thì không áp.
    - Thiếu dữ liệu cho một feature thì coin đó bị loại khỏi sleeve tương ứng ở lần cân lại đó.
  - **Khớp và chi phí:**
    - Cân lại hằng tuần, hoặc 2 tuần một lần tính từ thứ Hai 2018-01-01. Bỏ lệnh khi |Δ tỷ trọng| < 2% vốn; lệnh đưa tỷ trọng về 0 luôn được thực hiện.
    - Bán trước, mua sau. Lệnh mua được thu nhỏ theo tỷ lệ nếu thiếu tiền mặt; lệnh dưới 5 USDT bị bỏ.
    - Chi phí: phí 10 bps; slippage = 5 bps + 10 bps·√(lệnh / ADV30), trần 50 bps. Kịch bản stress nhân đôi slippage.
    - Khối lượng không làm tròn theo bước của sàn, vì `markets.yaml` không có filter cho hàng trăm coin; ảnh hưởng không đáng kể với vốn 10.000 USDT.
    - **Breaker:** sụt 25% so với đỉnh vốn ngày thì về tiền mặt ở open hôm sau, đến lần cân lại kế tiếp. Lúc đó đỉnh được đặt lại bằng vốn hiện tại.
    - Mỗi giai đoạn bắt đầu bằng tiền mặt 10.000 USDT.
  - **Lưới biến thể:** full factorial 3 × 3 × 2 × 2 = **36 cấu hình**:
    - S1 {10/30/60, **20/60/120**, 40/120/240};
    - S2 {14, **28**, 56};
    - cân lại {**tuần**, 2 tuần};
    - σ {15%, **20%**}.
    - Plan ghi N = 12 là tính nhầm; dùng 36 chặt hơn cho DSR. Gate tính trên baseline (giá trị in đậm); lưới chỉ dùng để đo overfit.
  - **Mốc chia** (close time, khoảng (start, end]):
    - development 2018-01-01 → 2023-01-01;
    - validation 2023-01-01 → 2024-12-14;
    - pseudo-OOS 2024-12-14 → 2026-10-15, chỉ báo cáo vì đã bị "biết";
    - paper sau đó.
  - **Gate** (U2, baseline P, validation, chi phí cơ bản; `PAPER_CANDIDATE` chỉ khi qua tất cả):
    1. **DSR** ≥ 0,95. N = max(12, số cấu hình đã chạy của họ này trong ledger); V[SR] là phương sai Sharpe ngày của 36 cấu hình trên validation.
    2. **PBO** < 0,20, bằng CSCV với S = 16 khối trên lợi nhuận ngày của 36 cấu hình, chạy liền một mạch development + validation.
    3. Sharpe(P) > Sharpe(giỏ đều U2). Block bootstrap theo tuần trên hiệu Sharpe (5.000 lần): P(hiệu ≤ 0) ≤ 0,10. Plan ghi "lợi nhuận vượt trội"; ở đây chốt là **hiệu Sharpe** cho đúng mục tiêu "hơn sau điều chỉnh rủi ro".
    4. Max DD ≤ 60% DD của giỏ đều U2, và ≤ 35%.
    5. Chi phí (phí + slippage) ≤ 20% lợi nhuận gộp trước chi phí. Gộp ≤ 0 thì trượt.
    6. Phân vị Sharpe so với 1.000 danh mục ngẫu nhiên ≥ 90. Danh mục ngẫu nhiên:
       - cùng U2 và cùng lịch cân lại;
       - tỷ trọng Dirichlet(1), cắt 25%;
       - tổng đầu tư cố định bằng mức đầu tư trung bình của P;
       - mỗi lần cân lại đổi tỷ trọng với xác suất q, hiệu chỉnh q để turnover trung bình bằng của P.
    7. **Regime** (tháng của giỏ đều U2: > +5% là bull, < −5% là bear):
       - lợi nhuận trung bình tháng bull của P ≥ của giỏ đều − 10 điểm %;
       - lợi nhuận trung bình tháng bear của P > của giỏ đều.
    8. **Survivorship:** Sharpe(U3) − Sharpe(U2) ≤ 0,5, nếu vượt thì nhãn là `INSUFFICIENT_EVIDENCE`. Cũng là `INSUFFICIENT_EVIDENCE` nếu dữ liệu bị loại hoặc có < 52 lần cân lại.
  - **S3** chỉ được bật nếu P+S3 qua mọi gate **và** block bootstrap theo tuần cho P(Sharpe(P+S3) − Sharpe(P) ≤ 0) ≤ 0,10.
  - **Quy trình:**
    - Development được sửa tối đa 2 lần, mỗi lần ghi `STRATEGY_REVISION`.
    - Đóng băng `PORTFOLIO_PROTOCOL`, rồi chạy validation đúng một lần cho phiên bản đóng băng.
    - Pseudo-OOS và U1/U3 chỉ để báo cáo. So sánh với A 4h chỉ để tham khảo.
  - **Paper:**
    - **Qua gate:** role `candidate`, `paper_start_utc` riêng. Đánh giá sau ≥ 26 tuần:
      - 0 lệch so với replay;
      - lợi nhuận 26 tuần nằm trong khoảng p5–p95 của lợi nhuận 26 tuần cuốn chiếu ở development + validation.
    - **Trượt gate:** theo lựa chọn trước đây của bạn ("nó cũng sẽ được action"), baseline P vẫn chạy paper với role `observation`, ghi rõ nhãn. Kết quả không dùng làm bằng chứng.
    - Tập coin cho paper: coin từng nằm trong U3 ở bất kỳ lần cân lại nào của pseudo-OOS, chốt lúc đóng băng. Hạn chế: coin ngoài tập này nhảy thẳng vào top 10 trong vòng 6 tháng sẽ bị bỏ sót.

- **D-13 (2027-01-01, bạn yêu cầu "làm phân tích cho chứng khoán VN"; khai báo trước khi viết code chiến lược hay chạy bất kỳ phép thử nào):**
  - **Phạm vi:** cổ phiếu HOSE, khung ngày, chỉ mua, không margin, chỉ paper. Mọi tham số và ngưỡng ở `configs/vn_momentum.yaml`.
  - **Dữ liệu:** VNDirect, từ 2013-01-02, gồm cả mã đã hủy niêm yết. Giá gốc dùng cho trần/sàn và lô; giá điều chỉnh dùng cho lợi nhuận.
  - **Giả thuyết:** cổ phiếu mạnh tiếp tục mạnh trong vài tháng (momentum); đứng ngoài khi VNINDEX dưới trung bình 200 ngày để tránh các đợt giảm lớn. Hỏng khi thị trường đảo chiều nhanh hoặc đi ngang quanh đường 200 ngày.
  - **Luật, mỗi tháng một lần, tính ở close ngày giao dịch đầu tháng:**
    - Chọn top 50 mã theo giá trị giao dịch 60 ngày, đạt điều kiện của universe tại đúng ngày đó.
    - Nếu VNINDEX > SMA200: giữ 10 mã có lợi nhuận 126 ngày (bỏ 5 ngày gần nhất) cao nhất và dương; tỷ trọng theo nghịch đảo biến động, trần 15%. Chỗ trống để tiền mặt. Ngược lại: bán hết.
  - **Khớp lệnh:** bán ở open hôm sau; mua khi tiền bán đã về (T+2). Mua không được nếu open ở giá trần, bán không được nếu open ở giá sàn; thử lại tối đa 10 phiên. Lô 100. Cổ phiếu hết dữ liệu hẳn khi đang giữ thì tính mất trắng.
  - **Chi phí:** phí 0,15% mỗi chiều, thuế bán 0,1%, slippage 0,1% + phần theo cỡ lệnh. Stress nhân đôi slippage.
  - **Kiểm định:** development được sửa tối đa 1 lần; validation một lần. So với giỏ đều cùng universe và 1.000 danh mục chọn mã ngẫu nhiên (cùng lúc vào/ra thị trường, cùng số mã, cùng cách chia tỷ trọng). Qua mọi gate thì mới mở holdout, đúng một lần.
  - **Trượt:** ghi `REJECTED`, giữ nguyên holdout. App chỉ hiện phần mô tả thị trường, kèm nhãn, không gọi là tín hiệu.
  - **Đã thấy trước:** VNINDEX và vài mã (FPT, VCB, HPG…) ở mức giá đầu/cuối lịch sử khi thử API; chưa xem kết quả chiến lược nào.

- **D-14 (2027-01-01, bạn yêu cầu "nghiên cứu xây dựng thuật toán"; khai báo trước khi mở dữ liệu 2020–2026):** chiến lược `vn_leaders` v1.0.0, cấu hình ở `configs/vn_leaders.yaml`.
  - **Cách tìm ra:** chỉ dùng dữ liệu đến hết 2019. Đã thử khoảng 27 yếu tố (17 yếu tố giá, 6 yếu tố báo cáo tài chính với độ trễ 90 ngày, 5 cách ghép), 11 luật chọn thời điểm trên VNINDEX 2003–2019, và khoảng 110 phiên bản danh mục. Vì thử nhiều nên số liệu development **không phải bằng chứng**.
  - **Giả thuyết:** (1) cổ phiếu ít biến động bị định giá thấp vì nhà đầu tư cá nhân trả giá cao cho cổ phiếu kiểu xổ số; (2) cổ phiếu gần đỉnh 1 năm đi tiếp vì người giữ bán lời quá sớm. Hỏng khi dòng tiền chạy theo cổ phiếu đầu cơ, hoặc khi thị trường đảo chiều rất nhanh.
  - **Luật:** close phiên đầu tuần, trong tối đa 100 mã HOSE có giá trị giao dịch ≥ 10 tỷ/phiên; điểm = trung bình hai thứ hạng phần trăm (độ biến động 250 phiên thấp, giá so với đỉnh 250 phiên cao). Giữ 10 mã, tỷ trọng đều; mã đang giữ chỉ bị bán khi rơi khỏi top 15. VNINDEX dưới trung bình 50 phiên thì chỉ đầu tư 50%. Khớp lệnh và chi phí như D-13.
  - **Đã loại ở development, có lý do:** P/E và P/B rẻ (thua), lọc SMA200 (chỉ tốt trước 2008), ngưỡng khoảng cách tới đỉnh (kết quả lộn xộn), cân lại theo tháng (kết quả phụ thuộc ngày, 10–20%/năm).
  - **Gate validation (2020-01 → 2023-06, một lần):** lãi; Sharpe hơn giỏ đều và hơn VNINDEX cộng 2% cổ tức; bootstrap P ≤ 0,10; phân vị ≥ 95 so với 1.000 danh mục chọn mã ngẫu nhiên cùng mức đầu tư; DD ≤ 35%; chi phí ≤ 25%; ≥ 80% trong 24 luật lân cận và ≥ 4/5 ngày trong tuần cũng hơn giỏ đều.
  - **Gate holdout (2023-07 → 2026-12, một lần, chỉ khi qua validation):** lãi; Sharpe hơn cả hai benchmark; phân vị ≥ 90; DD ≤ 35%. Gộp 7 năm: bootstrap P ≤ 0,05 và xác suất Sharpe thật > 0 là ≥ 0,95.
  - **Khác D-13:** bỏ PBO và DSR theo lưới. Hai số này phạt việc chọn cấu hình tốt nhất trên chính dữ liệu kiểm định; ở đây chỉ một cấu hình được kiểm, trên dữ liệu chưa dùng để chọn. Thay bằng yêu cầu các luật lân cận cũng phải đạt.
  - **Đã thấy trước:** màn hình phân tích của app cho biết VNINDEX 12 tháng gần nhất và vài mã mạnh/yếu cuối 2026, nên holdout không hoàn toàn "mù".
  - **Trượt thì** ghi `REJECTED` và không sửa luật rồi chạy lại trên cùng dữ liệu.

- **D-15 (2027-01-01; khai báo trước khi mở 2023-07 → 2026-12):** chiến lược `vn_blend` v1.0.0, cấu hình ở `configs/vn_blend.yaml`. Đây là **giả thuyết thứ ba** cho cổ phiếu VN, sau khi D-13 và D-14 trượt.
  - **Dữ liệu thiết kế:** 2014-06-30 → 2023-06-30, gồm cả giai đoạn validation mà D-14 đã trượt. Giai đoạn đó vì vậy không còn là bằng chứng cho chiến lược này.
  - **Bài học từ D-14:** từng yếu tố đơn lẻ đều có lúc gãy. Ít biến động thua nặng trong sóng 2020–2021 nhưng thắng lớn khi sập 2022; lợi nhuận tăng + đà giá thì ngược lại.
  - **Luật:** như D-14, nhưng điểm = trung bình ba nhóm: (1) lợi nhuận quý tăng so với cùng kỳ, chia vốn chủ sở hữu, chỉ dùng sau khi quý kết thúc 90 ngày; (2) xu hướng: gần đỉnh 250 phiên và tăng đều trong 120 phiên; (3) ít biến động.
  - **Đã thử thêm** khoảng 19 yếu tố, 8 cách ghép và 50 lần mô phỏng trên dữ liệu thiết kế.
  - **Kiểm cuối, đúng một lần:** lãi; Sharpe hơn VNINDEX cộng cổ tức và hơn giỏ đều; bootstrap so với VNINDEX P ≤ 0,20; phân vị ≥ 90 so với ngẫu nhiên; DD ≤ 35%; chi phí ≤ 30%; ≥ 80% luật lân cận và ≥ 4/5 ngày trong tuần hơn VNINDEX.
  - **Ngưỡng bootstrap 0,20 là lỏng**, vì 3,5 năm quá ngắn để đạt mức chặt hơn. Do đó qua được cũng chỉ là `PAPER_CANDIDATE`, không phải đã chứng minh có lãi.
  - **Đã thấy trước:** VNINDEX 12 tháng gần nhất và vài mã mạnh/yếu cuối 2026 (màn hình app).
  - **Trượt thì** ghi `REJECTED`. Khi đó không còn dữ liệu VN sạch nào; mọi ý tưởng sau chỉ kiểm được bằng paper.

- **D-16 (2027-01-01, bạn quyết định dùng một khoản tiền nhỏ của mình để tự đặt lệnh theo tín hiệu):**
  - **Ai làm gì:** hệ thống chỉ báo tín hiệu. Bạn tự đặt lệnh trên sàn. Vẫn không có API key giao dịch và không có đường nào để hệ thống đặt lệnh.
  - **Nguồn tín hiệu:** BTC+ETH 4h (tài khoản ứng viên) và cổ phiếu VN `vn_blend`. Các coin quan sát và danh mục crypto top 10 (`REJECTED`) **không** báo, trừ `vn_blend` do bạn chọn theo dõi; app ghi rõ nó đã trượt kiểm định.
  - **Nhãn bằng chứng không đổi.** Việc dùng tiền thật không làm thuật toán đáng tin hơn.
  - **Mỗi tín hiệu mua gồm:** vùng giá còn đáng mua, cắt lỗ, tỷ lệ vốn, hạn chót. Crypto: vùng mua = [mức phá đỉnh, close + 0,5·ATR], đúng luật đã kiểm định; cắt lỗ = giá mua − 2·ATR.
  - **Không đặt giá chốt lời cố định**, vì đã đo là có hại. Lãi trung bình mỗi lệnh (tính theo số lần rủi ro) của A 4h ở validation: 0,52 theo luật gốc; −0,04 nếu chốt ở 2R; 0,26 nếu chốt ở 5R. Development và holdout cũng cùng chiều. Với cổ phiếu VN, mọi mức chốt từ 10% đến 50% đều giảm lãi (13,8%/năm → 9,8–12,5%). Thay vào đó app hiện mức bán dời theo giá (BTC/ETH) hoặc báo khi mã rớt khỏi top 15 (VN).
  - **Cắt lỗ −15% cho cổ phiếu VN** (thêm trước quyết định đầu tiên của tài khoản paper): tính theo giá đóng cửa, bán phiên sau, không mua lại trong 20 phiên. Đo trên 2014–2026: mất khoảng 0,6%/năm, tháng tệ nhất từ −20% còn −16%. Đây là giới hạn rủi ro, không phải nguồn lãi. Dữ liệu này đã dùng hết nên con số chỉ để tham khảo.
  - **Thông báo:** GitHub Actions đẩy qua Apple (APNs), khóa nằm trong GitHub Secrets do bạn tự nhập. Khi chưa cài, app tự kiểm tra nền theo lịch của iOS nên có thể trễ nhiều giờ.
  - **Sổ của tôi:** giá mua, số lượng, vốn chỉ lưu trên iPhone.

### Ghi chú kỹ thuật
- **N-01:** Code dựng ngay tại gốc repo (`src/quant_trading`, `configs/`, `tests/`), không có thư mục con `quant-trading/`.
- **N-02:** Chi tiết chiến lược ở §6.2 của requirements (EMA(20) exit, N=20, "RSI < 30") khác STRATEGY_SPEC (EMA 50/200 và 20/100, breakout 24/20, Donchian exit; Strategy B dùng thêm Bollinger). Dùng STRATEGY_SPEC, vì requirements tự dẫn chiếu sang spec.
- **N-03:** Requirements đặt `max_total_exposure_pct = 100%`, spec đặt `max_gross_exposure_pct = 90%` và `max_position_notional_pct = 50%`. Dùng giá trị của spec vì chặt hơn.
- **N-04:** `cooldown_after_stop_bars` có ở cả tham số chiến lược và risk config. Risk config là nguồn chính; `check_strategy_against_risk` báo lỗi khi hai giá trị khác nhau.
- **N-05:** Mặc định mỗi (strategy, symbol, timeframe) chạy trên một tài khoản ảo riêng. Thêm một run danh mục chung BTC+ETH cho mỗi (strategy, timeframe). Không bao giờ cộng kết quả các tài khoản riêng lại với nhau.
- **N-06:** Warm-up 5 × EMA dài nhất: 1h khoảng 1000 nến (~42 ngày), 4h khoảng 500 nến (~83 ngày), biến thể MTF dùng EMA200 khung ngày khoảng 1000 ngày.
- **N-07:** 4h holdout nhiều khả năng có dưới 30 lệnh, nên nhãn sẽ là `INSUFFICIENT_EVIDENCE`. Đó là kết quả hợp lệ; không nới luật.
- **N-08:** Exit đang chờ mà gặp gap trong backtest thì đánh dấu đoạn đó invalid (`pending_exit_data_gap: invalidate_segment`).
- **N-09:** Chọn backtester event-driven tự viết; lý do ghi trong README, mục "Architecture decisions".
- **N-10:** Telegram/email, dashboard, .NET và Flutter được hoãn theo §18 của requirements, không có trong checklist.
- **N-11:** Ngưỡng exit B3 (RSI ≥ 55) được đưa vào config thành `rsi_exit_level: 55`, giá trị cố định theo spec, để nằm trong định danh experiment.
- **N-12:** Các ngưỡng gate trong `configs/evaluation.yaml` là provisional. `max_drawdown_pct` của gate đặt bằng ngưỡng risk 15%; cần xem lại trước khi chạy validation (P8.1).
- **N-13:** Dùng pandas 3.0 (copy-on-write mặc định). Indicator sẽ được test bằng giá trị tính tay, không dựa vào hành vi mặc định của thư viện.
- **N-14 (chính sách gap):** Nến thiếu không bao giờ được fill; mỗi gap thành một khoảng bị loại (`excluded_ranges`). Gap dài hơn **24 giờ thực** tách dữ liệu thành các đoạn độc lập, mỗi đoạn warm-up lại từ đầu.
  - Ban đầu ngưỡng là 3 nến, nhưng với 1h nó cắt dữ liệu thành 12 đoạn (có đoạn ngắn hơn cả warm-up) và xử lý cùng một sự cố sàn khác nhau giữa 1h và 4h.
  - Quyết định này chỉ dựa trên chất lượng dữ liệu, đưa ra trước khi có bất kỳ kết quả chiến lược nào.
  - Dataset bị loại nếu thiếu > 0,5% số nến.
- **N-15:** `manifest_id` gồm cả hash nội dung dữ liệu lẫn quality policy. Snapshot lưu theo địa chỉ nội dung tại `data/snapshots/`; khi load, hash được kiểm tra lại.
- **N-16 (hạn chế):** `configs/markets.yaml` là bộ filter **hiện tại** của Binance (step BTC 0,00001, ETH 0,0001; min notional 5 USDT), nhưng được áp cho toàn bộ lịch sử. Trước đây filter đã khác (ví dụ min notional từng là 10 USDT). Ảnh hưởng nhỏ với vốn ảo 10.000 USDT; sẽ ghi vào report.
- **N-18 (quy ước indicator, pin trong `features/indicators.py`):**
  - EMA: `adjust=False`, seed bằng giá trị đầu tiên, NaN cho `n-1` nến đầu.
  - ATR/RSI Wilder: giá trị đầu tại nến `n` = trung bình của thay đổi 1..n.
  - Bollinger dùng `ddof=0`.
  - Donchian: `rolling(n).max().shift(1)`.
  - Mỗi đoạn dữ liệu tính indicator lại từ đầu.
  - `features_ready` chỉ true sau warm-up: 1h 1000 nến, 4h 500 nến.
  - Nến ngay sau một nến bị thiếu được đánh dấu `after_gap`; tầng chiến lược sẽ chặn entry ở các nến này.
- **N-19 (độ chính xác số):** Giá, cash và PnL dùng float64. Quantity được làm tròn xuống theo bước của sàn bằng `Decimal` (ở risk engine). Sổ cái kiểm tra đẳng thức kế toán sau mỗi sự kiện với sai số tuyệt đối 1e-6 USDT.
- **N-20 (engine):**
  - Trong tài khoản chung, mỗi pha được xử lý cho mọi symbol trước khi sang pha tiếp theo, theo thứ tự symbol cố định (BTC rồi ETH). Nhờ vậy exit giải phóng cash trước khi entry dùng tới.
  - Hết cửa sổ đánh giá: entry đang chờ bị hủy; vị thế còn mở được đóng tại close của nến cuối, có tính phí và slippage, lý do `END_OF_DATA`.
  - Mỗi symbol mỗi nến có đúng 1 decision. Nến warm-up được ghi `NO_TRADE / INDICATOR_WARMUP` và không tính vào metrics.
  - Id của decision là tất định để có thể tái lập.
- **N-21 (risk engine):**
  - Open risk của vị thế đang mở được tính từ giá khớp vào lệnh tới stop cố định, có ước tính phí và slippage. Không dùng giá mark.
  - Khi một giới hạn làm quantity rơi xuống dưới mức tối thiểu, reason code là của giới hạn đó (ví dụ `INSUFFICIENT_CASH`). Nếu chính ngân sách rủi ro mỗi lệnh làm quantity quá nhỏ, reason là `BELOW_MIN_NOTIONAL`.
  - Giới hạn lỗ ngày/tuần là tùy chọn (mặc định tắt) và reset lúc 00:00 UTC (tuần reset sáng thứ Hai).
  - Reset thủ công breaker (chỉ dùng cho paper) sẽ đặt lại HWM bằng equity hiện tại.
- **N-22 (phát hiện từ dữ liệu):** Thị trường crypto chạy 24/7, nên open của nến sau ≈ close của nến trước (BTC 4h: median 0 bps, p99 ≈ 19 bps). Hai luật hủy lệnh `BREAKOUT_FAILED_AT_NEXT_OPEN` / `ENTRY_GAP_TOO_LARGE` của Strategy A vì vậy hầu như không kích hoạt (0–5 lần hủy mỗi run). Đây là hành vi đúng theo spec, không phải bug.
- **N-23:** `risk_blocks` chỉ đếm **ứng viên entry** bị chặn bởi từng cổng. Khi bị chặn, engine vẫn đánh giá luật để chẩn đoán nhưng không hành động theo kết quả đó. Đã sửa sau khi phát hiện bản đầu đếm mọi nến; các run cũ vẫn giữ trong ledger.
- **N-24:** Ledger nằm ở `reports/ledger.sqlite`, report ở `reports/<experiment_id>/`. Repo chưa có commit nên `git_commit` để trống; tái lập dựa vào `source_hash` cộng `lock_hash`.
- **N-25 (cần lưu ý):** Theo N-08, khi một exit đang chờ gặp nến bị thiếu, backtest khớp lệnh ở open hợp lệ đầu tiên sau gap (ghi lý do `EXIT_DELAYED_DATA_GAP`) và đánh dấu **cả run** là INVALID. Ở dữ liệu thật, các đoạn sau 2018 đều nằm trong một segment lớn, nên "invalidate segment" thực chất là invalidate cả run. Cách này bảo thủ và đúng spec, nhưng hiếm gặp: mới xảy ra 1 lần trên 12 run. Promotion gate sẽ coi run INVALID là `INSUFFICIENT_EVIDENCE`.
- **N-26 (giao thức đánh giá, đóng băng 2026-10-15 16:22 UTC, hash `547e68a5…`):**
  - Đóng băng trước khi chạy bất kỳ run validation/holdout nào (đã kiểm tra trong ledger). Gồm `configs/robustness.yaml` (biến thể đổi từng tham số một: 6 cho A, 7 cho B; kịch bản slippage 5/10/20 bps), `configs/evaluation.yaml` (gate) và hash của 4 baseline. Nếu protocol thay đổi sau đó, lệnh `evaluate` sẽ từ chối chạy.
  - Gate, với mẫu OOS chính là giai đoạn validation:
    - ≥ 30 lệnh;
    - expectancy > 0 ở chi phí cơ bản;
    - expectancy > 0 ở slippage 10 bps;
    - max DD ≤ 15%;
    - hơn 50% số cửa sổ walk-forward dùng được có lãi (cần ≥ 4 cửa sổ dùng được);
    - lệnh thắng lớn nhất ≤ 50% net profit.
  - Kết luận gate: thiếu mẫu, ít cửa sổ hoặc run INVALID → `INSUFFICIENT_EVIDENCE`; trượt gate khi mẫu đủ → `REJECTED`; qua hết → `PAPER_CANDIDATE`.
  - Walk-forward báo cáo cả baseline cố định lẫn tham số được chọn trên cửa sổ train. Gate dùng baseline.
  - Regime: phân loại tháng theo lợi nhuận tháng của buy-and-hold (> +5% bull, < −5% bear). Bootstrap 5000 mẫu, giả định các lệnh độc lập.
  - Holdout chỉ chạy cho ứng viên đã qua validation và đã được đóng băng.
- **N-27 (diễn giải kết quả, quan trọng):**
  - Đã thử 12 cấu hình; 3 qua validation và 1 qua holdout. Với số lần thử như vậy, việc 1 cấu hình qua được có thể chỉ là may mắn.
  - Hiệu quả giảm mạnh từ development sang validation rồi sang holdout. Đây là dấu hiệu điển hình của edge yếu hoặc không ổn định.
  - Ứng viên còn lại chỉ đáng được paper trading như một **bước kiểm tra vận hành** cộng thêm quan sát thêm. Không phải bằng chứng lợi nhuận, cũng không phải lý do để dùng tiền thật.
- **N-28:** Luật holdout (`configs/holdout.yaml`) được đóng băng cùng danh sách ứng viên (ledger `CANDIDATE_CONFIG` `9bac5249…`) trước khi mở holdout. Lệnh `evaluate --stage holdout` từ chối chạy với cấu hình không phải ứng viên, khi luật đã bị đổi, hoặc khi đã chạy holdout trước đó.
- **N-29 (thiết kế paper):** Mỗi cycle gồm các bước:
  1. sync nến **đã đóng** từ API công khai;
  2. validate dữ liệu;
  3. kiểm tra stale (> 1,5 nến);
  4. **replay tất định** đúng `BacktestEngine` (mode PAPER) từ thời điểm paper bắt đầu, không đóng vị thế ở cuối;
  5. lưu vào `state/paper.sqlite` theo idempotency key. Bản ghi đã tồn tại mà khác nội dung thì báo `DIVERGENCE`.

  Hệ quả:
  - Restart chỉ cần replay lại, không mất stop hay vị thế và không sinh lệnh trùng.
  - Fill ở open t+1 chỉ được ghi khi nến t+1 đã đóng: trễ một nến về mặt ghi nhận, nhưng giá fill là open thật lúc đó, không fill hồi tố.
  - Reset breaker thủ công: `quant-trading paper --reset-breaker <account>`.
  - Lệnh: `quant-trading paper` (một cycle), `paper --loop`, `paper --report`, `signals --latest`.
- **N-30 (đóng băng mốc chia):** `configs/splits.yaml` cố định các mốc 2017-08-17 / 2023-02-14 / 2024-12-14 / 2026-10-15. Đây đúng là các mốc mọi run trong ledger đã dùng (đã kiểm tra); bản đóng băng `SPLIT_BOUNDARIES` cũng đã được ghi vào ledger. Lý do: trước đây mốc chia được tính từ dữ liệu, nên sẽ trôi khi dữ liệu tăng. Dữ liệu sau 2026-10-15 là giai đoạn tương lai mới, chưa ai đụng tới (§8.1).
- **N-31:** Biến thể MTF được chạy **sau khi** holdout đã dùng, nên không chạy trên holdout để tránh làm nhiễm holdout. Validation đã được xem nhiều lần, nên kết quả MTF chỉ mang tính tham khảo.
- **N-32 (dashboard):** Gợi ý trên trang chỉ diễn giải quyết định đã lưu của thuật toán, không tính lại hay đưa thêm ý kiến. Khối lượng là của tài khoản ảo 10.000 USDT; trang hiện thêm tỷ lệ % vốn để dễ quy đổi. Trang không có nút hay endpoint nào đặt lệnh.
- **N-33 (mốc paper cố định):** `paper_start_utc: 2026-10-15T16:00:00Z` trong `paper.yaml`, đúng bằng mốc đã lưu ở lần chạy đầu. Vì replay là tất định, account (quyết định, lệnh, equity) dựng lại được từ nến + config, kể cả khi mất file SQLite. Chỉ mất log vận hành và các lần reset breaker thủ công.
- **N-34 (GĐ 12):**
  - Kiểu `Symbol` giờ chấp nhận mọi cặp `XXX/USDT`. Coin nào được dùng do `data.yaml`, `markets.yaml` và danh sách coin của từng chiến lược quyết định. File baseline BTC/ETH không đổi; test khóa hash `945247253b10` để account paper đang chạy không bị đổi ngầm.
  - Mã run (`run_hash`) của các run BTC/ETH đổi vì `markets.yaml` có thêm coin; kết quả thì giống hệt (C).
  - Manifest giờ có `accepted=False` ở cấp tổng vì LUNA bị loại. Mỗi run vẫn chỉ kiểm tra dataset của chính nó.
  - Coin có lịch sử ngắn (SOL, AVAX, NEAR từ 2020) có development ngắn hơn. Buy-and-hold của chúng bắt đầu từ nến đầu tiên của coin, nên không so trực tiếp được với BTC từ 2017.
  - Luật nhận diện stablecoin theo dải giá (0,95–1,05) loại nhầm SAND (hạng 19) và OP (hạng 29). Cả hai đều nằm ngoài top 8 nên không ảnh hưởng tới danh sách chọn; đã ghi lại thay vì sửa luật sau khi đóng băng.
- **N-35 (GĐ 13):**
  - `holdout_status` giờ tính theo từng nhóm coin.
  - Holdout của 7 coin BNB, SOL, XRP, DOGE, AVAX, ADA, NEAR **đã được dùng** cho `trend_breakout`, `trend_breakout_mkt` và `trend_breakout_chandelier`, mỗi cái đúng một lần.
  - Coin chưa có kết quả holdout nào của bất kỳ chiến lược nào: ETC, TRX, DOT, ATOM, LINK.
  - Benchmark ngẫu nhiên và các biến thể đều là phép đo, không đổi luật của A hay tài khoản paper đang chạy.
- **N-36:** 12 tài khoản quan sát được thêm ngày 2026-10-16 nhưng vẫn dùng mốc chung 2026-10-15 16:00 UTC, nên có khoảng 1 ngày replay trước lúc chúng được thêm. Không đổi mốc của chúng, vì đổi thì sẽ bị chặn (`PAPER_START_CHANGED`). Từ nay mọi tài khoản mới phải đặt `paper_start_utc` riêng.
- **N-37 (GĐ 15–19):**
  - Kho `data/panel/` (nến ngày + quote volume) và `data/panel/funding/` tách khỏi kho nến cũ.
  - Lệnh: `data sync-panel`, `data sync-funding`, `portfolio develop | freeze | validate | pseudo-oos`. Report ở `reports/portfolio/`.
  - Validation danh mục chỉ chạy được một lần cho mỗi phiên bản protocol.
  - Mã coin trong pool có thể không phải ASCII (một meme coin tên tiếng Trung từng vào top 30), nên paper dùng kiểu `PoolSymbol` riêng.
  - Hạn chế:
    - Funding của một số perp đổi chu kỳ (8h → 4h/1h), nên so sánh với phân vị của chính coin đó bị lệch nhẹ.
    - Paper chỉ xếp hạng trong 125 coin đã chốt.
    - Lệnh không làm tròn theo bước giá của sàn.
- **N-17:** Quy ước timestamp: `close_time_utc = open_time_utc + timeframe` (biên mở). Close time của Binance (open + tf − 1 ms) không được dùng.
