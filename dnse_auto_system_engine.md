# DNSE Auto System Engine

Hướng dẫn ngắn về `dnse_auto_bot/engine`: phạm vi, cách dựng bot, tham số theo mode, và đánh giá sau nâng cấp.

> Engine phục vụ **phái sinh DNSE (VN30F\*)**. Stock/cash không phải first-class path.

---

## 1. Engine làm gì?

`DerivativeAutoBot` ghép config → strategy → gates/risk → OMS → paper|live|smoke → TP/SL (exchange hoặc bot) → session forever → alerts/metrics.

```text
load_config → DerivativeAutoBot
  ├─ TokenManager (OTP email + backoff)
  ├─ SessionWatcher / MarketGates / CircuitBreaker
  ├─ PortfolioRisk + PositionRisk (key theo trading/contract)
  ├─ Strategy.evaluate → TradeSignal
  ├─ ExecutionPipeline + OMS (persist active intents)
  ├─ PaperBroker | DerivativeTrading
  └─ health / journal / events / state (versioned)
```

**Module chính**

| Vai trò | File |
|---------|------|
| Facade | `engine/bot.py` (~450 LOC) |
| Eval / OHLC | `engine/eval_cycle.py` |
| Place/close | `engine/live_executor.py` |
| Forever loops | `engine/runtime_loops.py` |
| Config / registry | `engine/config.py`, `registry.py` |
| OMS / paper / backtest | `oms.py`, `paper_broker.py`, `backtest.py` |
| An toàn | `market_gates.py`, `circuit_breaker.py`, `affordability.py`, `token_manager.py` |

Giữ nguyên API public: `DerivativeAutoBot`, `load_config`, `run_backtest` / `run_backtest_portfolio`, `TradeSignal` / `Strategy`.

---

## 2. Tạo auto-bot mới (checklist)

| Bước | Việc | Class / file |
|------|------|----------------|
| 1 | Viết tín hiệu | `class MyStrategy(Strategy)` trong `strategies/<tên>.py` |
| 2 | Đăng ký | `@register("my_strategy")` + import trong `strategies/__init__.py` |
| 3 | Config | `configs/my_paper.json`, `configs/my_live.json` |
| 4 | Runner | `examples/my_bot_example.py` → `DerivativeAutoBot(load_config(...))` |
| 5 | Secrets | `.env`: `api-key`, `secret-key`; live thêm `EMAIL_*` |

**Không cần** sửa `bot.py` / SDK nếu chỉ đổi chiến lược.

```python
from dnse_auto_bot import DerivativeAutoBot, load_config
cfg = load_config("dnse_auto_bot/configs/my_paper.json")
report = DerivativeAutoBot(cfg).run()
# forever: asyncio.run(DerivativeAutoBot(cfg).run_forever())
```

Tham chiếu đầy đủ: `examples/smc_full_bot_example.py`.

**Contract tín hiệu:** `evaluate(ctx) → TradeSignal` với `BUY|SELL|HOLD|CLOSE*`, optional `stop_loss` / `take_profit` / `meta` (trail, max_hold).

---

## 3. Tham số & điều kiện theo mode

| | Backtest | Paper | Smoke | Live / Forever |
|--|----------|-------|-------|----------------|
| API keys | nếu lấy OHLC live | bắt buộc | bắt buộc | bắt buộc |
| EMAIL IMAP | không | không | bắt buộc | bắt buộc |
| `mode` | `run_backtest*` | `paper` | `smoke` | `live` |
| `obtain_token` | — | `false` | `true` | `true` |
| Lệnh DNSE thật | không | không | LO xa+cancel | có |
| Ký quỹ / qmax≥lot | không | `paper_qmax` | nên có | **bắt buộc** (hoặc `arm_when_funded`) |
| `use_exchange_tp_sl` | không | `false` | tuỳ | `true` |
| `wait_for_session` | không | tắt OK | tuỳ | `true` forever |
| `gate_fail_closed` | — | `false` | `true` | `true` |
| `ohlc_ws_buffer` | — | tắt | tuỳ | `true` (live configs) |

**Luôn nên có trong JSON:** `symbols`, `strategy.name`, `risk_profile`, `runtime_dir`, `lookback_days`.

**Live an toàn:** `require_tradable`, `symbol_allowlist`, `flatten_on_kill`, `max_places_per_hour`, `reconcile_fail_threshold`, `arm_when_funded`.

Ladder: **backtest → paper/verify → smoke → live qty=1 → forever**.

---

## 4. Đánh giá tính năng (sau nâng cấp)

| Nhóm | Mức | Ghi chú |
|------|-----|---------|
| Orchestrator (facade + mixins) | mạnh | Tách eval/exec/loops; API giữ nguyên |
| Config + registry | mạnh | JSON + env; strategy pluggable |
| Token OTP + backoff | mạnh | Ít spam OTP; alert critical sau N fail |
| Session + gates | mạnh | Fail-closed live/smoke khi tradable lỗi |
| Portfolio + position risk | mạnh | Bracket key theo trading/contract |
| Affordability / arm-when-funded | mạnh | Skip `underfunded` rõ; optional size theo qmax |
| Reconcile circuit breaker | mạnh | Pause place khi API outage liên tiếp |
| OMS | mạnh hơn | `oms_active.json`, `client_order_id`, partial→chase→cancel |
| Paper + backtest | mixed→khá | Portfolio + rate-gate; vẫn ≠ exchange TP/SL |
| Alerts | mạnh hơn | Queue + worker thread (không block eval) |
| State persist | mạnh hơn | `state_version` + migrate v0→v1 |
| Observability | mạnh | health có `trading_paused`, circuit, token, affordability |

---

## 5. Đã khắc phục / còn chủ đích

### Đã làm trong đợt nâng cấp

- Fail-closed tradable (live/smoke); circuit breaker reconcile
- Affordability preflight + `arm_when_funded` / `dynamic_size_to_qmax`
- Token refresh exponential backoff
- OMS active persist + partial policy rõ + client_order_id audit
- Tách monolith `bot.py` → mixins
- `run_backtest_portfolio` + rate-limit giả lập
- Alert non-blocking; state migration; bracket key; live defaults (`ohlc_ws_buffer`, gates)

### Còn lại (không làm / chấp nhận)

| Mục | Lý do |
|-----|--------|
| IMAP vẫn SPOF một phần | DNSE chỉ OTP email; backoff giảm hại, không thay kênh |
| Backtest ≠ nested exchange TP/SL | Document gap; research dùng paper path |
| Prometheus HTTP / remote-kill API / hot-reload strategy | Ngoài phạm vi; file kill + textfile đủ ops cơ bản |
| StockAutoBot | Engine = phái sinh; document rõ |

---

## 6. So sánh trước / sau

| Chỉ số | Trước | Sau |
|--------|-------|-----|
| `bot.py` | ~1600 LOC monolith | ~450 LOC facade + 3 mixins |
| Tradable exception | fail-open | live/smoke fail-closed |
| Reconcile outage | soft-fail im lặng | circuit → `trading_paused` + alert |
| Underfunded | reject/mơ hồ | event `underfunded` / arm |
| OTP fail spam | refresh mỗi vòng | backoff + critical alert |
| OMS restart | mất open intents | `oms_active.json` reload |
| Alerts | blocking urllib | worker queue |
| state.json | không version | `state_version` + migrate |

**Residual risk:** thiếu ký quỹ vẫn không place được (đúng thiết kế); IMAP down dài → không refresh token đến khi backoff hết; backtest không chứng minh live fill/TP-SL sàn.

---

## 7. Test xác nhận

Unit (chạy local):

```text
python -m unittest discover -s dnse_auto_bot/tests -p "test_*.py" -q
```

Suite mới / mở rộng: `test_circuit_breaker`, `test_affordability`, `test_token_backoff`, `test_oms_persist`, `test_alert_bus_async`, `test_state_migrate`, backtest portfolio trong `test_live_ready_modules`.

Live opt-in: `test_live_dnse_integration.py` (cần credentials).

---

## 8. Tham chiếu nhanh

| Mục đích | Path |
|----------|------|
| Facade | `dnse_auto_bot/engine/bot.py` |
| Example SMC | `dnse_auto_bot/examples/smc_full_bot_example.py` |
| Config live/paper | `configs/smc_live.json`, `smc_paper.json`, `live_conservative.json` |
| Strategy contract | `dnse_auto_bot/strategy.py` |
| Tutorial | `tutorial_create_dnse_auto_bot_derivative.md` |
