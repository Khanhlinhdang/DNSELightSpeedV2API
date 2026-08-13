# Hướng dẫn dnse_auto_bot

Tài liệu tiếng Việt để **hiểu và dùng ngay** gói auto-trade phái sinh DNSE trong repo này.

- Bản tổng quan SDK: [README.vi.md](README.vi.md) · [README.md](README.md)
- Engine sau P0–P3: [dnse_auto_system_engine.md](dnse_auto_system_engine.md)
- Tutorial đầy đủ: [tutorial_create_dnse_auto_bot_derivative.md](tutorial_create_dnse_auto_bot_derivative.md)
- **Viết strategy mới (backtest + live):** [dnse_auto_bot/strategies/README.md](dnse_auto_bot/strategies/README.md)
- API đã kiểm chứng live: [dnse-documents-api.md](dnse-documents-api.md)
- Template môi trường: [.env.example](.env.example)

---

## 1. Mục đích

`dnse_auto_bot` giúp bạn:

1. Gọi DNSE OpenAPI (REST + WebSocket) qua lớp **SDK** ổn định (`DNSEClientV2`, `DerivativeTrading`).
2. Chạy bot phái sinh với **strategy pluggable**, **risk**, **OMS**, **paper/backtest**.
3. Vận hành dài hạn: **email OTP → trading token**, exchange TP/SL, alerts, metrics, reconcile, remote kill.

**Không** phải nền tảng backtest đa sàn; tập trung **DNSE index futures** (`VN30F1M`, …).

---

## 2. Kiến trúc nhanh

```text
dnse_auto_bot/
  sdk/           # DNSEClientV2, order_utils, DerivativeTrading
  engine/        # config, registry, bot, RiskGateway, OMS, gates, paper, backtest, SWITCH
  strategies/    # ema, hold, smc_lq_ob, … — xem strategies/README.md
  configs/       # default | paper | live_conservative | smc_paper | smc_live
  ops/           # watch_health (TTL health.json)
  examples/      # CLI bot + OTP / TP-SL / affordability helpers
  tests/         # unit + live suite
  runtime/       # state, OMS, journal, events, health, ohlc/, KILL, SWITCH, lock
```

Luồng chính:

```text
Config/env → DerivativeAutoBot
  → restore_session (OMS + state + OHLC persist; freeze eval)
  → TokenManager (live/smoke: send_email_otp → IMAP → create_trading_token)
  → RiskGateway (kill / circuit / session / gates / afford / OMS rate)
  → Strategy.evaluate → TradeSignal
  → OMS / PaperBroker → DNSE
  → sau fill (live): set_tp_sl_position (nested pnl-configs + GET verify)
  → PositionRisk (trail / time-stop; hard SL/TP khi tắt exchange TP/SL)
  → Reconcile + Telegram (/status /kill /pause /switch) + health.json
```

---

## 3. Cài đặt nhanh

```console
cd DNSELightSpeedV2API
pip install urllib3 websockets certifi python-dotenv msgpack
cp .env.example .env
# Điền api-key, secret-key
# Live/smoke: EMAIL_ADDRESS + EMAIL_PASSWORD (IMAP / Gmail App Password)
```

Kiểm tra import:

```python
from dnse_auto_bot import DNSEClientV2, DerivativeTrading, DerivativeAutoBot, load_config
```

---

## 4. Chạy bot

### CLI

```console
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
python dnse_auto_bot/examples/derivative_auto_trade_bot.py live
python dnse_auto_bot/examples/derivative_auto_trade_bot.py forever

# SMC đầy đủ (verify / paper / live / forever)
python dnse_auto_bot/examples/smc_full_bot_example.py verify
python dnse_auto_bot/examples/smc_full_bot_example.py paper

# hoặc
python -m dnse_auto_bot paper
```

### Python API

```python
from dnse_auto_bot import DerivativeAutoBot, load_config

cfg = load_config("dnse_auto_bot/configs/paper.json")
bot = DerivativeAutoBot(cfg)
bot.run()                 # finite loops
# await bot.run_forever() # long-running
```

### Modes

| Mode | Ý nghĩa |
|------|---------|
| `paper` | Mô phỏng fill (PaperBroker), không đặt lệnh DNSE, không OTP |
| `smoke` | Đặt LO sàn/trần rồi cancel/flatten — tập **email OTP** + API |
| `live` | Place/close theo tín hiệu + risk/OMS + exchange TP/SL (mặc định) |
| `forever` | `run_forever()` (WS + eval + reconcile + token refresh) |

---

## 5. Trading token (canonical — auto-bot)

Live / smoke **luôn** lấy token qua:

```text
send_email_otp → IMAP đọc OTP → create_trading_token
```

Yêu cầu trong `.env`:

```env
EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=your_gmail_app_password
IMAP_HOST=imap.gmail.com
```

**Không dùng** `SKIP_TOKEN` / `TRADING_TOKEN` làm shortcut chính cho auto-bot (đã bỏ seed token trong `TokenManager`).  
Debug IMAP thủ công: có thể set `TRADING_OTP` / `DNSE_OTP` khi gọi `obtain_trading_token`.

Paper mode: `obtain_token=false` — không gửi OTP.

---

## 6. Config JSON

File mẫu:

- [`configs/default.json`](dnse_auto_bot/configs/default.json)
- [`configs/paper.json`](dnse_auto_bot/configs/paper.json)
- [`configs/live_conservative.json`](dnse_auto_bot/configs/live_conservative.json)
- [`configs/smc_paper.json`](dnse_auto_bot/configs/smc_paper.json) / [`smc_live.json`](dnse_auto_bot/configs/smc_live.json)

```env
BOT_CONFIG=dnse_auto_bot/configs/live_conservative.json
```

| Trường | Mô tả |
|--------|-------|
| `mode` | paper / live / smoke |
| `symbols[]` | `symbol`, `resolution`, `enabled`, `strategy`, `max_qty`, `max_loss_points`, `weight` |
| `strategy.name` | Registry: `ema`, `ema_with_bracket`, `hold`, `smc_lq_ob`, … |
| `strategy.params` | Tham số factory |
| `risk_profile` | Preset danh mục — xem [§9 Portfolio risk](#9-risk-gates-oms-remote-kill) |
| `risk_overrides` | Ghi đè field `PortfolioRiskConfig` (sizing, kill, spread, bracket…) |
| `obtain_token` | Live/smoke: `true` → email OTP |
| `use_exchange_tp_sl` | Live: `true` → đẩy SL/TP lên sàn (nested pnl-configs + verify) |
| `require_session` / `symbol_allowlist` | Market gates |
| `max_places_per_hour` / `order_timeout_sec` / `chase_ticks` | OMS |
| `event_driven_bars` | Đánh giá sớm khi nhận nến đóng (WS) |
| `flatten_on_kill` | Đóng vị thế khi kill |
| `min_strategy_bars` | Warmup trước entry |
| `ohlc_persist` | Cache nến `runtime/ohlc/` (mặc định `true`; `BOT_OHLC_PERSIST=0` tắt) |
| `oms_resume_on_startup` | Resume OMS lúc start (`BOT_OMS_RESUME`) |
| `alerts.*` | Telegram / Discord; `quiet_hours`; `commands` (`/status /kill /pause /switch`) |

Env ghi đè: xem [README.vi.md — Biến môi trường](README.vi.md#biến-môi-trường).  
Quan trọng: `BOT_USE_EXCHANGE_TP_SL=0|1`, `BOT_OHLC_PERSIST=0|1`.

---

## 7. Exchange TP/SL vs PositionRisk

### Exchange (`use_exchange_tp_sl=true`, mặc định live)

Sau khi fill, bot neo theo **`averagePrice`** của deal rồi gọi:

```text
POST /accounts/positions/{id}/pnl-configs?marketType=DERIVATIVE
GET  /accounts/positions/{id}/pnl-configs   # verify ACTIVE
```

Body nested OpenAPI:

```json
{
  "takeProfit": {
    "enabled": true,
    "strategy": "DELTA_PRICE",
    "deltaPrice": 10.0,
    "orderMethod": "FASTEST",
    "orderDeltaPrice": 0
  },
  "stopLoss": {
    "enabled": true,
    "strategy": "DELTA_PRICE",
    "deltaPrice": 5.0,
    "orderMethod": "FASTEST",
    "orderDeltaPrice": 0
  },
  "trailingEnabled": false
}
```

Absolute SL/TP từ `TradeSignal` được đổi thành **deltaPrice dương** qua `entry_price` + `side` (`DNSEClientV2.build_pnl_config_body`).  
Chỉ đánh dấu OK khi GET verify thành công; reconcile sẽ retry nếu chưa verify.

Khi exchange TP/SL bật, `PositionRiskEngine` giữ **trailing / time-stop**; hard SL/TP để sàn xử lý.

### Local PositionRisk (`use_exchange_tp_sl=false` hoặc paper)

Bot poll giá và emit `CLOSE` khi chạm SL/TP / trail / max hold.

SDK trực tiếp:

```python
from dnse_auto_bot import DerivativeTrading

trader = DerivativeTrading(default_symbol="VN30F1M")
trader.ensure_trading_token()
trader.set_tp_sl_position(
    position_id,
    stop_loss=1900.0,
    take_profit=1920.0,
    entry_price=1910.0,
    side="NB",
    verify=True,
)
```

---

## 8. Soft-fail orders / positions

`get_orders` / `get_positions` hỗ trợ `raise_on_error=False`.  
`snapshot()` và `reconcile_exchange` dùng soft-fail: HTTP 400 tạm thời **không** làm chết eval loop (đã thấy trên monitor SMC dài).

---

## 9. Risk, gates, OMS, remote kill

### Portfolio risk (chi tiết)

Nguồn: [`dnse_auto_bot/risk.py`](dnse_auto_bot/risk.py).

Đây là lớp **pre-trade + kill-switch danh mục** — chạy trong `DerivativeAutoBot` mỗi vòng eval / trước khi OMS place.  
**Không nhầm** với:

| Lớp | Module | Vai trò |
|-----|--------|---------|
| Portfolio risk | `risk.py` | Lỗ ngày / DD pause, max vị thế, spread, sizing, flatten tín hiệu ngược |
| Order risk (SDK) | `OrderRiskConfig` | `qmax` / `require_affordable` ngay trước `place` |
| Position risk | `position_risk.py` | SL/TP / trail / time-stop từng deal |
| Market gates | `market_gates.py` | Allowlist, phiên, tradable, quote age |

#### Luồng kiểm tra

```text
eval loop
  → check_kill(remainSecure, open_positions, pnl…)
       nếu fail + pause_on_kill → entries_paused (có thể flatten_on_kill)
  → strategy.evaluate
  → size_quantity(signal.quantity)
  → check_pretrade(qty, spread, deviation, one_position…)
  → OMS / Paper place
```

**PnL ngày dùng cho kill**

- Mặc định: thay đổi `remainSecure` so với đầu ngày UTC (`day_start_secure`).
- `use_position_pnl_for_kill=true`: dùng `realized_pnl + unrealized_pnl` (quy đổi điểm × `point_value_vnd`).

#### Năm profile hỗ trợ

| Profile | Khi nào dùng | Qty max / open | Lỗ ngày / DD | Spread max | Điểm khác |
|---------|--------------|----------------|--------------|------------|-----------|
| `conservative` | **Live tiền thật**, SMC live | 1 / 1 | 2% / 5% | 1.0 | Closed-bar, không add vị thế |
| `balanced` | Mặc định paper / tổng quát | 2 / 2 | 5% / 10% | 2.0 | Closed-bar |
| `aggressive` | Research / nhiều deal | 5 / 5 | 10% / 20% | 5.0 | Cho phép add vị thế; **intrabar** (`closed_bar_only=false`) |
| `fixed_qty` | Smoke / size cố định tối giản | 1 / 1 | **tắt** | **tắt** | Vẫn `require_affordable` + closed-bar |
| `custom` | Tự thiết kế hoàn toàn | default dataclass | **tắt** | **tắt** | Bắt buộc `risk_overrides` |

**Giải thích từng loại**

1. **`conservative`** — Bảo toàn vốn: 1 lot, 1 vị thế, spread ≤ 1 điểm, chỉ vào khi nến đóng, pause khi lỗ ngày ~2% hoặc DD ~5% secure. Nên dùng với `live_conservative.json` / `smc_live.json`.
2. **`balanced`** — Cân bằng: cho tới 2 lot / 2 vị thế, ngưỡng lỗ ngày / DD rộng hơn; vẫn an toàn tương đối cho paper và demo.
3. **`aggressive`** — Chấp nhận rủi ro cao hơn: tới 5 vị thế, có thể **cộng thêm** vào vị thế đang mở, và có thể tín hiệu **trong nến** (nhiều hơn, nhiễu hơn). Không khuyến nghị live nếu chưa hiểu.
4. **`fixed_qty`** — Chỉ khóa size (1); **không** bật kill % / DD / spread sẵn. Vẫn chặn khi `qmax` không đủ nếu `require_affordable`. Muốn kill thì thêm trong `risk_overrides`.
5. **`custom`** — Nền trống (hầu hết giới hạn = 0/tắt). Bạn phải khai báo đủ tham số trong `risk_overrides` hoặc code `PortfolioRiskConfig.from_profile(CUSTOM, ...)`.

#### Ghi đè

```json
"risk_profile": "conservative",
"risk_overrides": {
  "default_quantity": 1,
  "max_quantity_per_order": 1,
  "daily_loss_limit_pct": 2.0,
  "max_drawdown_pct": 5.0,
  "max_spread_points": 1.0,
  "use_position_pnl_for_kill": true,
  "max_loss_per_trade_points": 8,
  "max_hold_seconds": 7200,
  "trailing_stop_points": 3,
  "flatten_on_opposite_signal": true,
  "closed_bar_only": true
}
```

Env: `BOT_RISK_PROFILE=conservative` · `BOT_QTY=1` · `BOT_MAX_QTY=1` · `BOT_REQUIRE_AFFORDABLE=1`.

Chi tiết song ngữ đầy đủ: [README.vi.md — Portfolio risk](README.vi.md#portfolio-risk) · [README.md](README.md#portfolio-risk).

### Market gates

Allowlist, tradable, session, stale quote (`BOT_MAX_QUOTE_AGE_MS`).

### OMS

Intent → Submitted → Ack → Filled / Rejected / Timeout.  
Journal: `runtime/oms_intents.jsonl`.

### Remote kill

```text
dnse_auto_bot/runtime/KILL
```

hoặc `BOT_KILL=1`, hoặc Telegram `/kill` → pause entries và (nếu bật) flatten.

### Đổi strategy khi đang chạy

Chỉ apply khi **flat** (không vị thế / OMS open):

- File `runtime/SWITCH`: `{"name": "hold", "params": {}}`
- Telegram: `/switch hold`

Còn vị thế → queued. Chi tiết: [strategies/README.md](dnse_auto_bot/strategies/README.md).

---

## 10. Ký quỹ / leverage (VN30)

- Leverage sản phẩm ≈ `1 / initialRate` (vd. `0.1848` → ~5.4×).
- Nạp tiền tăng **qmax**, không đổi leverage sản phẩm.
- Ước initial margin 1 lot: `price × 100_000 × initialRate` ≈ **35–40M VND**.
- `remainSecure ≈ 500k` → `qmax=0` → paper/OTP/route OK, **live fill sẽ Reject**.

---

## 11. Tạo và đăng ký strategy

Hướng dẫn đầy đủ (contract, copy-folder, **backtest rồi paper rồi live**):  
[dnse_auto_bot/strategies/README.md](dnse_auto_bot/strategies/README.md).

Tóm tắt: copy `strategies/_template/` → `strategies/foo/`, viết `evaluate` → `TradeSignal` (`BUY`/`SELL`/`HOLD`/`CLOSE*`), `@register("foo")`, `__init__.py` import `strategy`. Cùng class cho `run_backtest` và `DerivativeAutoBot`.

```python
from dnse_auto_bot.strategy import Strategy, StrategyContext, TradeSignal, ACTION_BUY
from dnse_auto_bot.engine.registry import register

@register("my_strategy")
def build_my(**params):
    class MyStrategy(Strategy):
        name = "my_strategy"
        def evaluate(self, ctx: StrategyContext) -> TradeSignal:
            if ctx.last_price and ctx.last_price > 0:
                return TradeSignal(
                    ACTION_BUY,
                    reason="demo",
                    quantity=1,
                    stop_loss=ctx.last_price - 5,
                    take_profit=ctx.last_price + 8,
                )
            return TradeSignal.hold("no_price")
    return MyStrategy()
```

`TradeSignal.action`: `BUY` / `SELL` / `HOLD` / `CLOSE` / `CLOSE_LONG` / `CLOSE_SHORT` → DNSE `NB` / `NS`.

Built-in: `ema`, `ema_with_bracket`, `hold`, `smc_lq_ob` (alias `smc`).

Per-symbol:

```json
"symbols": [{
  "symbol": "VN30F1M",
  "resolution": "5",
  "strategy": "smc_lq_ob",
  "strategy_params": { "risk_reward_ratio": 2.0, "min_bars": 100 },
  "max_qty": 1
}]
```

---

## 12. Paper & backtest

```python
from dnse_auto_bot import create_strategy, run_backtest, DerivativeTrading

trader = DerivativeTrading()
ohlc = trader.get_ohlc("VN30F1M", resolution="5", lookback_days=10)
result = run_backtest(
    create_strategy("ema_with_bracket", {"fast": 9, "slow": 21, "sl_points": 5, "tp_points": 8}),
    symbol="VN30F1M",
    contract=trader.contract_of("VN30F1M"),
    ohlc=ohlc,
    fee_points=0.05,
    min_bars=30,
)
print(result.winrate, result.max_drawdown, result.realized_pnl_points)
```

Live `evaluate` của SMC giới hạn `max_context_bars` (~1500) để giữ tốc độ trên lịch sử dài.

Cùng `evaluate()` cho backtest và live — xem [strategies/README.md](dnse_auto_bot/strategies/README.md). Backtest **không** mô phỏng OTP / OMS / nested TP-SL sàn.

---

## 13. Live checklist

1. Paper forever vài phiên → `runtime/events.jsonl` + `journal.csv`.
2. `configs/live_conservative.json` hoặc `smc_live.json` (qty=1, require_affordable, allowlist).
3. Đủ ký quỹ (`qmax ≥ 1`, ~35–40M remainSecure).
4. IMAP OTP trong `.env` (không dựa `TRADING_TOKEN`).
5. `use_exchange_tp_sl=true` (mặc định live) — hiểu nested TP/SL + verify.
6. Biết remote kill (`runtime/KILL`).
7. Suite:

```console
python -m unittest discover -s dnse_auto_bot/tests -v
python dnse_auto_bot/tests/run_live_suite.py
```

Helpers:

| Script | Mục đích |
|--------|----------|
| `examples/test_otp_email_token_flow.py` | OTP → token |
| `examples/test_set_tp_sl_nested.py` / `test_set_tp_sl_position.py` | Nested TP/SL |
| `examples/check_derivative_affordability.py` | qmax / margin ước lượng |
| `examples/smc_m5_long_backtest.py` | Backtest SMC M5 dài |

---

## 14. Runtime artifacts

Trong `dnse_auto_bot/runtime/` (hoặc `runtime_dir`):

| File | Nội dung |
|------|----------|
| `events.jsonl` | Sự kiện; rotate ~20MB; redact secret |
| `journal.csv` | Place/close/paper fills |
| `state.json` | Pause, bar time, brackets — atomic write |
| `health.json` | Heartbeat, `config_hash`, `session_ready` |
| `oms_intents.jsonl` | Audit OMS |
| `oms_active.json` | Intent chưa terminal (`restore_session`) |
| `ohlc/{SYMBOL}_{tf}.json` | Cache nến (`ohlc_persist`) |
| `metrics.prom` | Prometheus textfile |
| `bot.lock` | Single instance |
| `KILL` | Remote kill / Telegram `/kill` |
| `SWITCH` | Đổi strategy khi flat |

---

## 15. Troubleshooting

| Hiện tượng | Gợi ý |
|------------|--------|
| `STOCK_PRICE_UNDEFINED` | Lệnh phải dùng **mã hợp đồng** — dùng `DerivativeTrading` |
| `PURCHASING_POWER_NOT_ENOUGH` / `qmax=0` | Thiếu ký quỹ (~35–40M / lot) |
| `INVALID_TRADING_TOKEN` | Token hết hạn — TokenManager refresh qua email OTP |
| `INVALID_OTP` / `OA-301` | OTP sai / hết hạn — kiểm tra IMAP |
| `waiting_new_bar` | Closed-bar gate |
| `gate_block` | Session / allowlist / tradable |
| Loop chết vì get_orders 400 | Đã soft-fail — cập nhật SDK nếu còn bản cũ |
| TP/SL không ACTIVE | Xem GET verify; reconcile retry; cần deal mở + token |
| Bot không start | Xóa `bot.lock` nếu process cũ chết |

---

## 16. Facade SDK nhanh (không cần bot)

```python
from dnse_auto_bot import DerivativeTrading

trader = DerivativeTrading(default_symbol="VN30F1M")
print(trader.resolve("VN30F1M"))
trader.ensure_trading_token()   # email OTP only
snap = trader.snapshot()        # positions/orders soft-fail
# trader.buy(price=snap["quote"]["ask"], quantity=1)
```

---

## 17. Ví dụ SMC (Smart Money Concepts)

- Script: [`examples/smc_full_bot_example.py`](dnse_auto_bot/examples/smc_full_bot_example.py)
- Strategy: [`strategies/smc_lq_ob.py`](dnse_auto_bot/strategies/smc_lq_ob.py) (`smc_lq_ob`)
- Config: `configs/smc_paper.json`, `configs/smc_live.json`

```console
python dnse_auto_bot/examples/smc_full_bot_example.py verify
python dnse_auto_bot/examples/smc_full_bot_example.py paper
python dnse_auto_bot/examples/smc_full_bot_example.py forever
```

Logic: Liquidity Sweep → Order Block retest → SL/TP cấu trúc → engine đầy đủ (gates, OMS, exchange TP/SL khi live).

---

## 18. Đọc thêm trong code

1. Live profile: `configs/live_conservative.json`, `configs/smc_live.json`
2. Strategy mẫu: `strategies/README.md`, `strategies/_template/`, `strategies/smc/`
3. Engine: `engine/bot.py`, `engine/risk_gateway.py`, `engine/oms.py`, `engine/strategy_switch.py`, `engine/token_manager.py`
4. TP/SL: `sdk/client.py` (`set_tp_sl_position`, `build_pnl_config_body`), `sdk/trading.py`
5. Health: `python -m dnse_auto_bot.ops.watch_health` · `deploy/HEALTHCHECK.md`
6. Live suite: `tests/run_live_suite.py`
