# DNSE Auto System Engine

Hướng dẫn ngắn về `dnse_auto_bot/engine`: phạm vi, cách dựng bot, tham số theo mode, và đánh giá sau nâng cấp.

> Engine phục vụ **phái sinh DNSE (VN30F\*)**. Stock/cash không phải first-class path.

---

## 1. Engine làm gì?

`DerivativeAutoBot` ghép config → strategy → gates/risk → OMS → paper|live|smoke → TP/SL (exchange hoặc bot) → session forever → alerts/metrics.

```text
load_config → DerivativeAutoBot
  ├─ restore_session (OMS + state + OHLC persist) — freeze eval đến khi ready
  ├─ TokenManager (OTP email + backoff)
  ├─ SessionWatcher / MarketGates / CircuitBreaker / RiskGateway
  ├─ PortfolioRisk + PositionRisk (key theo trading/contract)
  ├─ Strategy.evaluate → TradeSignal  (isolate exception per-symbol)
  ├─ ExecutionPipeline + OMS (persist active intents)
  ├─ PaperBroker | DerivativeTrading
  ├─ StrategySwitcher (flat only: runtime/SWITCH hoặc Telegram /switch)
  └─ health / journal / events / state / ohlc/*.json (versioned)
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
| An toàn | `risk_gateway.py`, `market_gates.py`, `circuit_breaker.py`, `affordability.py`, `token_manager.py` |
| Switch | `strategy_switch.py` — chỉ khi flat |
| Strategy packages | `strategies/smc/`, `strategies/_template/`; shim `smc_lq_ob.py` |
| Viết strategy (backtest + live) | [`dnse_auto_bot/strategies/README.md`](dnse_auto_bot/strategies/README.md) |

Giữ nguyên API public: `DerivativeAutoBot`, `load_config`, `run_backtest` / `run_backtest_portfolio`, `TradeSignal` / `Strategy`.

### Strategy packaging

```text
strategies/
  README.md         # hướng dẫn viết strategy mới (backtest → paper → live)
  __init__.py       # ema / hold builtins + import smc
  smc/              # canonical SMC (strategy.py + joshua.py + README)
  smc_lq_ob.py      # shim — examples cũ không gãy
  _template/        # skeleton (không auto-register)
```

Registry names không đổi: `smc_lq_ob`, `smc`, `ema`, …

Cùng `evaluate()` cho backtest (`run_backtest`) và live (`DerivativeAutoBot`). Chi tiết: [`strategies/README.md`](dnse_auto_bot/strategies/README.md).

---

## 2. Tạo auto-bot mới (checklist)

| Bước | Việc | Class / file |
|------|------|----------------|
| 1 | Viết tín hiệu | `strategies/<tên>/strategy.py` (`class MyStrategy(Strategy)`) — copy `_template/` |
| 2 | Đăng ký | `@register("my_strategy")` + `strategies/<tên>/__init__.py` import strategy |
| 3 | Config | `configs/my_paper.json`, `configs/my_live.json` |
| 4 | Runner | `examples/my_bot_example.py` → `DerivativeAutoBot(load_config(...))` |
| 5 | Secrets | `.env`: `api-key`, `secret-key`; live thêm `EMAIL_*` |

**Strategy packaging:** mỗi chiến thuật = một folder dưới `strategies/` (ví dụ `strategies/smc/`). Builtin `ema`/`hold` vẫn trong `strategies/__init__.py`. Import cũ `strategies.smc_lq_ob` được giữ bằng shim.

**Không cần** sửa `bot.py` / SDK nếu chỉ đổi chiến lược. Hướng dẫn từng bước (contract, package, backtest, paper, live, SWITCH): [`dnse_auto_bot/strategies/README.md`](dnse_auto_bot/strategies/README.md).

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
| `ohlc_persist` | — | `true` | `true` | `true` — cache `runtime/ohlc/` |

**Luôn nên có trong JSON:** `symbols`, `strategy.name`, `risk_profile`, `runtime_dir`, `lookback_days`.

**Live an toàn:** `require_tradable`, `symbol_allowlist`, `flatten_on_kill`, `max_places_per_hour`, `reconcile_fail_threshold`, `arm_when_funded`.

Ladder: **backtest → paper/verify → smoke → live qty=1 → forever**.

---

## 4. Đánh giá tính năng (sau P0–P3)

| Nhóm | Mức | Ghi chú |
|------|-----|---------|
| Orchestrator (facade + mixins) | mạnh | Tách eval/exec/loops; `_runtime_lock` quanh OMS/bracket/reconcile |
| Config + registry | mạnh | JSON + env; unknown keys warn / `strict_config`; `config_hash` |
| Token OTP + backoff | mạnh | Ít spam OTP; alert critical sau N fail |
| Session + gates | mạnh | Fail-closed live/smoke; `paper.session_ok` sync SessionWatcher |
| RiskGateway | mạnh | Một cổng: remote_kill → circuit → session → gates → kill → pretrade → afford → OMS rate |
| Restore / stop | mạnh | `restore_session` freeze eval; atomic `state.json`; pipeline drain + lock release |
| Strategy switch | mạnh | Chỉ khi flat; file `SWITCH`; isolate exception per-symbol |
| Affordability | mạnh | Eval + live cùng gateway; reason `underfunded` |
| Reconcile circuit | mạnh | Half-open: cooldown hết → cho place/probe |
| OMS | mạnh | `oms_active.json` + resume lúc startup |
| Pipeline | mạnh | Queue fallback; drain khi stop |
| Alerts / Telegram | mạnh | Outbound + inbound `/status /kill /pause /switch`; quiet hours |
| Observability | mạnh | health: `session_ready`, `config_hash`, `restore`; log rotate/redact |
| Deploy | đủ | `deploy/Dockerfile`, systemd, `watch_health` TTL |

---

## 5. Đã khắc phục / còn chủ đích

### Đã làm (safety + connectivity)

- Fail-closed tradable; circuit breaker + half-open pause sync
- **RiskGateway** `evaluate_entry` — eval và live cùng thứ tự / reason code
- **restore_session** trước place; eval freeze `session_not_ready`; atomic state save
- Graceful stop: drain pipeline → persist → `bot_stopped` → release lock
- StrategySwitcher (flat only) + file `runtime/SWITCH`; `evaluate` try/except per-symbol
- Telegram inbound `/status /kill /pause /switch`; quiet hours chặn info, giữ critical
- `watch_health` TTL (`3 * heartbeat_seconds`); EventLogger rotate 20MB + redact secrets
- Deploy: `deploy/Dockerfile`, `deploy/dnse-auto-bot.service`, `deploy/HEALTHCHECK.md`
- Affordability preflight thống nhất eval/live + `arm_when_funded` / `dynamic_size_to_qmax`
- Token refresh exponential backoff
- OMS active persist + **startup resume/adopt** + orphan cancel có kiểm soát (`oms_resume_on_startup`)
- Tách monolith → mixins + RLock critical sections
- Pipeline queue fallback; paper tôn trọng session
- Backtest hooks: `require_affordable`, `ppse_by_symbol`, `session_open_fn`
- `risk_api` + config unknown-key warn/strict; `correlation_id`
- **OHLC persist** `runtime/ohlc/{SYMBOL}_{tf}.json` — cache nến, REST reconcile sau load; fallback khi REST seed lỗi

### Config / env mới (connectivity)

| Key / env | Mặc định | Ý nghĩa |
|-----------|----------|---------|
| `oms_resume_on_startup` / `BOT_OMS_RESUME` | `true` | Startup map OMS ↔ exchange orders |
| `strict_config` / `BOT_STRICT_CONFIG` | `false` | Unknown config/risk keys → ValueError |
| `reconcile_cancel_orphans` | `false` | Hủy open order không khớp OMS khi resume |
| `alerts.quiet_hours` | `""` | Ví dụ `22:00-06:00` — chặn Telegram info |
| `alerts.commands` | `true` | Poll `getUpdates` khi có token+chat_id |
| `BOT_HEALTH` | `runtime/health.json` | Path cho `python -m dnse_auto_bot.ops.watch_health` |
| `ohlc_persist` / `BOT_OHLC_PERSIST` | `true` | Lưu nến vào `runtime/ohlc/`; tắt nếu không cần cache |

### Còn lại (chấp nhận)

| Mục | Lý do |
|-----|--------|
| IMAP vẫn SPOF một phần | DNSE chỉ OTP email; backoff giảm hại |
| Backtest ≠ nested exchange TP/SL | Document gap; opt-in hooks gần paper live hơn |
| Prometheus HTTP / hot-reload strategy | Ngoài phạm vi |
| StockAutoBot | Engine = phái sinh |

---

## 6. So sánh trước / sau

| Chỉ số | Trước | Sau |
|--------|-------|-----|
| `bot.py` | ~1600 LOC monolith | ~450 LOC facade + 3 mixins |
| Afford dual-path | `underfunded` vs `insufficient_margin` | Cùng `evaluate_affordability` |
| OMS restart | reload file, không adopt sàn | `resume_with_exchange_orders` |
| Circuit cooldown | sticky `_trading_paused` câm place | Sync half-open |
| Paper ngoài giờ | force `session_ok=True` | Theo SessionWatcher |
| Queue đầy | `queue_error` skip | Sync fallback + metric |
| Config typo | im lặng | warn / strict |
| Risk dual-path | eval ≠ live blockers | RiskGateway một thứ tự |
| Restart | place trước khi OMS map | `restore_session` + freeze eval |
| Đổi strategy | sửa JSON + restart | SWITCH / Telegram khi flat |
| Health chết | không TTL | `watch_health` exit 2 |

**Residual risk:** thiếu ký quỹ vẫn không place (đúng thiết kế); IMAP down dài → backoff token; backtest không chứng minh live fill/TP-SL sàn.

---

## 7. Test xác nhận

```text
python -m unittest discover -s dnse_auto_bot/tests -p "test_*.py" -q
```

Connectivity + upgrade suites: `test_risk_gateway`, `test_restore_session`, `test_strategy_switch`, `test_telegram_commands`, `test_watch_health_logs`, `test_system_session`, `test_affordability_live_path`, `test_oms_resume`, `test_runtime_lock`, `test_circuit_breaker`, `test_execution_pipeline`, `test_paper_session`, `test_backtest_hooks`, `test_risk_api`, `test_correlation_id`.

Live opt-in: `test_live_dnse_integration.py` (cần credentials).

---

## 8. File runtime (store)

Mặc định `dnse_auto_bot/runtime/` (`runtime_dir` trong JSON):

| File | Vai trò |
|------|---------|
| `state.json` | Pause, bar time, brackets — **atomic** (temp + `os.replace`) |
| `oms_active.json` | Intent chưa terminal; `restore_session` resume/adopt |
| `oms_intents.jsonl` | Audit OMS append-only |
| `journal.csv` | Place / close / paper fills |
| `events.jsonl` | Sự kiện; rotate ~20MB; redact `token`/`otp`/`password`/`secret` |
| `health.json` | Heartbeat, `config_hash`, `session_ready`; TTL `watch_health` = 3× heartbeat |
| `metrics.prom` | Prometheus textfile |
| `ohlc/{SYMBOL}_{tf}.json` | Cache nến (`ohlc_persist`; REST vẫn reconcile) |
| `bot.lock` | Một instance |
| `KILL` | Remote kill (Telegram `/kill` cũng tạo file) |
| `SWITCH` | JSON `{name, params}` — đổi strategy khi **flat** |

---

## 9. Tham chiếu nhanh

| Mục đích | Path |
|----------|------|
| Facade | `dnse_auto_bot/engine/bot.py` |
| RiskGateway | `dnse_auto_bot/engine/risk_gateway.py` |
| Strategy switch | `dnse_auto_bot/engine/strategy_switch.py` |
| Viết strategy mới | [`dnse_auto_bot/strategies/README.md`](dnse_auto_bot/strategies/README.md) |
| Health TTL | `python -m dnse_auto_bot.ops.watch_health` |
| Deploy | `deploy/Dockerfile`, `deploy/dnse-auto-bot.service`, `deploy/HEALTHCHECK.md` |
| Risk overrides API | `dnse_auto_bot/engine/risk_api.py` |
| Example SMC | `dnse_auto_bot/examples/smc_full_bot_example.py` |
| Config live/paper | `configs/smc_live.json`, `smc_paper.json`, `live_conservative.json` |
| Strategy contract | `dnse_auto_bot/strategy.py` |
| Tutorial | `tutorial_create_dnse_auto_bot_derivative.md` |
