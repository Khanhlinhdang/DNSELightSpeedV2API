# Tutorial: Tạo DNSE Auto Bot phái sinh từ đầu đến live

Tài liệu này hướng dẫn **hiểu hệ thống** `dnse_auto_bot` và **tự viết một bot phái sinh DNSE đạt chuẩn** (paper → smoke → live forever), lấy `dnse_auto_bot/examples/smc_full_bot_example.py` làm mẫu tham chiếu chính.

| Tài liệu liên quan | Vai trò |
|--------------------|---------|
| [dnse_auto_bot_tutorial.md](dnse_auto_bot_tutorial.md) | Hướng dẫn dùng nhanh / tham số |
| [README.vi.md](README.vi.md) | SDK + biến môi trường |
| [dnse-documents-api.md](dnse-documents-api.md) | API đã verify live |
| [.env.example](.env.example) | Template secrets |

---

## Mục lục

1. [Mục đích của `dnse_auto_bot`](#1-mục-đích-của-dnse_auto_bot)
2. [Kiến trúc & thành phần hệ thống](#2-kiến-trúc--thành-phần-hệ-thống)
3. [Cơ chế hoạt động tổng thể](#3-cơ-chế-hoạt-động-tổng-thể)
4. [Flow xử lý data](#4-flow-xử-lý-data)
5. [Flow Strategy → tín hiệu](#5-flow-strategy--tín-hiệu)
6. [Flow thực thi lệnh khi có tín hiệu](#6-flow-thực-thi-lệnh-khi-có-tín-hiệu)
7. [OTP email (gửi / đọc / nhận)](#7-otp-email-gửi--đọc--nhận)
8. [Cảnh báo Telegram / Discord](#8-cảnh-báo-telegram--discord)
9. [Tạo bot cá nhân từ đầu đến live](#9-tạo-bot-cá-nhân-từ-đầu-đến-live)
10. [Checklist live](#10-checklist-live)

---

## 1. Mục đích của `dnse_auto_bot`

`dnse_auto_bot` là lớp **auto-trade phái sinh DNSE** (VN30 futures: `VN30F1M`, …) trong repo này. Mục tiêu:

1. **SDK ổn định** — gọi OpenAPI REST + WebSocket qua `DNSEClientV2` / `DerivativeTrading` (resolve `VN30F1M` → contract sàn, PPSE, order, position, TP/SL sàn).
2. **Engine bot** — strategy pluggable, market gates, portfolio risk, position risk, OMS, paper/backtest, reconcile, remote kill, metrics/health.
3. **Vận hành dài hạn** — email OTP → trading token, chờ phiên (T7/CN/ngày nghỉ), exchange TP/SL, alerts Telegram/Discord.

**Không phải:** nền tảng đa sàn / copy nguyên bot CCXT. Tập trung **DNSE index futures + tiêu chuẩn `TradeSignal`**.

Example chuẩn end-to-end:

```console
python dnse_auto_bot/examples/smc_full_bot_example.py verify
python dnse_auto_bot/examples/smc_full_bot_example.py paper
python dnse_auto_bot/examples/smc_full_bot_example.py smoke
python dnse_auto_bot/examples/smc_full_bot_example.py forever
```

---

## 2. Kiến trúc & thành phần hệ thống

### 2.1 Cây thư mục

```text
dnse_auto_bot/
  sdk/                 # DNSEClientV2, DerivativeTrading, order_utils
  engine/              # bot, config, registry, gates, OMS, paper, backtest,
                       # token_manager, position_risk, session_watch, alerts, metrics
  strategy.py          # Contract: Strategy / StrategyContext / TradeSignal
  strategies/          # ema, ema_with_bracket, hold, smc_lq_ob, …
  risk.py              # PortfolioRiskConfig + PortfolioRiskManager
  configs/             # default | paper | live_conservative | smc_*
  examples/            # smc_full_bot_example.py, derivative_auto_trade_bot.py, …
  runtime/             # health.json, events.jsonl, journal.csv, state, lock
```

### 2.2 Vai trò từng thành phần

| Thành phần | Module | Tính năng chính |
|------------|--------|-----------------|
| **Config** | `engine/config.py` | Load JSON + merge env (`BOT_*`); `symbols[]`, strategy, risk, OMS, session wait |
| **Registry** | `engine/registry.py` | `@register("name")` → `create_strategy(name, params)` |
| **Strategy** | `strategy.py` + `strategies/*` | `evaluate(ctx) → TradeSignal` |
| **DerivativeAutoBot** | `engine/bot.py` | Orchestrator: `run()` / `run_forever()` |
| **TokenManager** | `engine/token_manager.py` | `send_email_otp` → IMAP → `create_trading_token` |
| **SessionWatcher** | `engine/session_watch.py` | Lịch làm việc + đồng hồ FIO + soft API phiên; chờ T7/CN/ngày nghỉ |
| **MarketGates** | `engine/market_gates.py` | allowlist, session, tradable, tuổi quote |
| **PortfolioRisk** | `risk.py` | Sizing, affordable, kill daily/drawdown, spread, flatten opposite |
| **PositionRisk** | `engine/position_risk.py` | Bracket SL/TP/trail/time-stop; soft khi exchange TP/SL bật |
| **OMS** | `engine/oms.py` | Rate limit place/giờ, timeout, chase ticks |
| **ExecutionPipeline** | `engine/execution.py` | Hàng đợi async Intent → fill/reject |
| **PaperBroker** | `engine/paper_broker.py` | Fill giả trong `mode=paper` |
| **DerivativeTrading** | `sdk/trading.py` | Place/modify/cancel/close + `set_tp_sl_position` |
| **AlertBus** | `engine/alerts.py` | Log + Telegram + Discord (cooldown) |
| **Metrics / Health** | `engine/metrics.py`, runtime | `health.json`, `metrics.prom`, journal |

### 2.3 Sơ đồ tương tác

```text
┌──────────────────────── .env + configs/*.json ────────────────────────┐
│  api-key, EMAIL_*, BOT_*, risk_profile, symbols, strategy, alerts     │
└───────────────────────────────┬───────────────────────────────────────┘
                                │ load_config()
                                ▼
┌──────────────────── DerivativeAutoBot (engine/bot.py) ────────────────┐
│  run() | run_forever()                                                │
│                                                                       │
│  TokenManager ──► email OTP ──► trading_token                         │
│  SessionWatch ──► chờ phiên / resume                                  │
│  MarketGates  ──► cho phép đánh giá / chặn entry                      │
│  Strategy     ──► TradeSignal                                         │
│  PortfolioRisk──► qty / kill                                          │
│  OMS+Pipeline ──► OrderIntent                                         │
│       ├─ paper → PaperBroker                                          │
│       └─ live  → DerivativeTrading → DNSE OpenAPI                     │
│                    └─ set_tp_sl_position (nested pnl-configs + GET)    │
│  PositionRisk ──► CLOSE (trail/time; hard SL/TP nếu tắt exchange)     │
│  Reconcile / Alerts / Metrics / health.json                           │
└───────────────────────────────────────────────────────────────────────┘
```

---

## 3. Cơ chế hoạt động tổng thể

### 3.1 Modes

| Mode | Ý nghĩa |
|------|---------|
| `paper` | REST data thật + fill giả (`PaperBroker`), **không OTP**, không place DNSE |
| `smoke` | Place LO xa → cancel/flatten — tập OTP + API |
| `live` | Place/close theo tín hiệu + risk + (mặc định) exchange TP/SL |
| `forever` | `run_forever()` = live dài hạn (WS + eval + reconcile + token + session wait) |

### 3.2 `run()` vs `run_forever()`

**`run()`** — vòng hữu hạn (`max_loops`), sleep `poll_seconds` giữa các vòng.

**`run_forever()`** — các task asyncio:

| Task | Việc |
|------|------|
| `session_watch` | Poll phiên; ngoài giờ ngủ (weekend/holiday/closed); mở lại → resume WS |
| `eval_loop` | Khi `market_open`: `_run_once` → snapshot → gates → strategy → execute |
| `reconcile_loop` | Đồng bộ positions/orders; retry TP/SL sàn nếu thiếu |
| `token_loop` | Refresh OTP token khi sắp hết hạn (~6h) |
| `heartbeat_loop` | Ghi `health.json`, remote `KILL` |
| `ws_watchdog` | Giữ WS; tạm dừng ngoài phiên |

Task crash được **restart** (không kill cả bot) để chạy tháng/năm.

### 3.3 Remote kill

- File `runtime/.../KILL` hoặc env `BOT_KILL=1`
- Có thể `flatten_on_kill=true` → đóng hết vị thế

---

## 4. Flow xử lý data

Luồng data giống `explain_context_pipeline` trong `smc_full_bot_example.py` và `_evaluate_symbol` trong bot:

```text
symbolType "VN30F1M"
        │
        ▼
DerivativeTrading.resolve()     → contract (41I1…) + trading code
        │
        ▼
snapshot(symbol)                → limits, quote, trade, last, balances,
                                → ppse, session (soft), positions/orders (soft-fail)
        │
        ▼
_get_ohlc_for_eval(resolution, lookback)
  │  ohlc_ws_buffer=false (mặc định): REST get_ohlc mỗi vòng
  │  ohlc_ws_buffer=true: đọc buffer (seed REST một lần + WS upsert/finalize;
  │                       REST lại khi reconnect / stale / reconcile_sec)
  → {t,o,h,l,c,v} (+ source=ohlc_buffer khi dùng buffer)
        │
        ▼
StrategyContext(
  symbol, contract, trading, resolution,
  ohlc, last_price, quote, trade,
  positions, orders, balances, session,
  bar_index, bar_time
)
```

**Lưu ý vận hành:**

- `get_orders` / `get_positions` soft-fail (`raise_on_error=False`) — HTTP 400 không chết eval.
- `get_session` soft-fail khi chờ phiên / rate-limit.
- `closed_bar_only` + cùng `bar_time` → `waiting_new_bar` (không entry giữa nến).
- `min_strategy_bars` / strategy `min_bars` → warmup.

WS (khi bật): quote / trade / OHLC; `event_driven_bars` wake eval khi `ohlc_closed`. Với `ohlc_ws_buffer=true` (đã bật trong `smc_live` / `live_conservative`): `ohlc` cập nhật nến đang mở, `ohlc_closed` chốt nến trong buffer — eval không poll REST mỗi vòng. Env: `BOT_OHLC_WS_BUFFER`, `BOT_OHLC_REST_RECONCILE_SEC`.

---

## 5. Flow Strategy → tín hiệu

### 5.1 Contract bắt buộc

Mọi strategy phải:

1. Kế thừa `Strategy`
2. Implement `evaluate(ctx: StrategyContext) -> TradeSignal`
3. Chỉ trả **`TradeSignal`** với `action` thuộc tập chuẩn

#### `TradeSignal` — trường chuẩn

| Trường | Bắt buộc | Ý nghĩa |
|--------|----------|---------|
| `action` | **Có** | `BUY` \| `SELL` \| `HOLD` \| `CLOSE` \| `CLOSE_LONG` \| `CLOSE_SHORT` |
| `reason` | Nên có | Chuỗi giải thích (log / alert) |
| `side` | Tự suy nếu thiếu | `NB` (mua/long) hoặc `NS` (bán/short) |
| `quantity` | Tuỳ | Lot; bot có thể ghi đè bằng portfolio sizing |
| `price` | Tuỳ | Giá LO gợi ý; bot thường tự lấy bid/ask |
| `order_type` | Mặc định `LO` | Loại lệnh DNSE |
| `stop_loss` | Nên có khi entry | Giá tuyệt đối (điểm chỉ số) |
| `take_profit` | Nên có khi entry | Giá tuyệt đối |
| `bias` | Tuỳ | `bullish` / `bearish` / … |
| `strength` | Tuỳ | 0..1 |
| `meta` | Tuỳ | Debug / extras |

Ánh xạ lệnh:

| `action` | Hành vi bot |
|----------|-------------|
| `BUY` | Mở / tăng long → DNSE `NB` |
| `SELL` | Mở / tăng short → DNSE `NS` |
| `HOLD` | Không place |
| `CLOSE` / `CLOSE_LONG` / `CLOSE_SHORT` | Đóng vị thế (`close_position` / flatten) |

Factory tiện:

```python
TradeSignal.hold("warmup")
TradeSignal(ACTION_BUY, "my_entry", stop_loss=1900.0, take_profit=1920.0)
```

### 5.2 Ví dụ tối thiểu (custom strategy)

```python
# dnse_auto_bot/strategies/my_ema.py
from dnse_auto_bot.engine.registry import register
from dnse_auto_bot.strategy import (
    ACTION_BUY, ACTION_SELL, ACTION_HOLD,
    Strategy, StrategyContext, TradeSignal,
)

class MyEmaStrategy(Strategy):
    name = "my_ema"

    def __init__(self, fast: int = 9, slow: int = 21, **kwargs):
        self.fast = int(fast)
        self.slow = int(slow)

    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        closes = ctx.closes
        if len(closes) < self.slow + 2:
            return TradeSignal.hold("insufficient_bars")
        # ... tính EMA ...
        # ví dụ:
        if cross_up:
            return TradeSignal(
                ACTION_BUY,
                reason="ema_cross_up",
                stop_loss=closes[-1] - 5.0,
                take_profit=closes[-1] + 10.0,
                bias="bullish",
                strength=1.0,
                meta={"last_close": closes[-1]},
            )
        if cross_down:
            return TradeSignal(
                ACTION_SELL,
                reason="ema_cross_down",
                stop_loss=closes[-1] + 5.0,
                take_profit=closes[-1] - 10.0,
                bias="bearish",
            )
        return TradeSignal(ACTION_HOLD, reason="no_cross")


@register("my_ema")
def _factory(**params):
    return MyEmaStrategy(**params)
```

Import module (hoặc để `discover_builtin` quét `strategies/`) rồi trong config:

```json
"strategy": { "name": "my_ema", "params": { "fast": 9, "slow": 21 } }
```

### 5.3 Đăng ký strategy

```python
from dnse_auto_bot.engine.registry import register, register_class, create

@register("my_ema")
def build(**params):
    return MyEmaStrategy(**params)

# hoặc
register_class("my_ema", MyEmaStrategy, fast=9, slow=21)

strat = create("my_ema", {"fast": 8, "slow": 21})
```

SMC mẫu: `@register("smc_lq_ob")` trong `strategies/smc_lq_ob.py`.

### 5.4 Flow tín hiệu SMC (tham chiếu example)

```text
OHLC
  → swing / Order Block / Liquidity
  → Sweep high → arm SHORT ; Sweep low → arm LONG
  → Chọn OB trước sweep → chờ retest
  → Entry + SL (OB ± ATR) + TP (RR)
  → TradeSignal(BUY|SELL, stop_loss, take_profit)
```

Chi tiết thuật toán: docstring đầu file `smc_full_bot_example.py`.

---

## 6. Flow thực thi lệnh khi có tín hiệu

### 6.1 Pipeline trong một vòng eval

```text
_remote_kill?
    │
    ▼
snapshot + OHLC → MarketGates
    │ fail → HOLD (gate_block)
    ▼
PortfolioRisk.check_kill (daily loss / drawdown / …)
    │ fail → pause / flatten
    ▼
PositionRisk.check (trail / time / SL-TP local)
    │ hit → CLOSE intent
    ▼
Strategy.evaluate(ctx) → TradeSignal
    │ HOLD → skip
    ▼
PortfolioRisk sizing (qty, affordable, one_position_per_symbol, opposite flatten)
    │
    ▼
OrderIntent → OMS (max_places_per_hour, timeout, chase)
    │
    ├─ paper → PaperBroker.fill
    ├─ smoke → place far LO → cancel / flatten
    └─ live  → DerivativeTrading.place / close
                 │
                 ▼ (sau fill, nếu use_exchange_tp_sl)
               set_tp_sl_position(nested delta) → GET verify
               PositionRisk.register (exchange_tp_sl=True → chỉ trail/time)
```

### 6.2 Exchange TP/SL vs PositionRisk local

**`use_exchange_tp_sl=true` (mặc định live / forever SMC):**

- Bot đổi `stop_loss` / `take_profit` tuyệt đối → **deltaPrice** theo `averagePrice` + side.
- `POST .../pnl-configs` rồi `GET` verify `ACTIVE`.
- Reconcile retry nếu chưa verify.
- PositionRisk **không** poll hard SL/TP (để sàn xử lý).

**`use_exchange_tp_sl=false` hoặc paper:**

- PositionRisk poll giá → emit `CLOSE` khi chạm SL/TP / trail / max hold.

### 6.3 OMS

- `max_places_per_hour` — chống spam place  
- `order_timeout_sec` — chờ fill / ack  
- `chase_ticks` — điều chỉnh giá LO nếu chưa khớp  
- `min_place_interval_sec` — khoảng cách giữa các place  

---

## 7. OTP email (gửi / đọc / nhận)

Live / smoke / forever **chỉ** dùng luồng:

```text
send_email_otp  →  IMAP đọc mail OTP  →  create_trading_token
```

Triển khai: `TokenManager.refresh()` → `DerivativeTrading.ensure_trading_token(send_otp=True, read_from_email=True)`.

### Biến `.env` bắt buộc

```env
api-key=...
secret-key=...

EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=your_gmail_app_password   # Gmail: App Password
IMAP_HOST=imap.gmail.com
IMAP_PORT=993
```

### Vòng đời

1. **Startup** (`obtain_token=true`): `tokens.ensure()`  
2. **Token loop** (~5 phút): nếu không còn fresh (~6 giờ) → refresh OTP lại  
3. **API `INVALID_TRADING_TOKEN`**: invalidate → refresh → retry  

**Không** dùng `SKIP_TOKEN` / `TRADING_TOKEN` làm shortcut cho auto-bot.  
Debug IMAP: có thể set tạm `TRADING_OTP` / `DNSE_OTP` khi gọi SDK thủ công.

Paper: `obtain_token=false` — không gửi OTP.

---

## 8. Cảnh báo Telegram / Discord

`AlertBus` đọc từ `config.alerts` + env:

```json
"alerts": {
  "enabled": true,
  "min_level": "warning",
  "cooldown_seconds": 120,
  "telegram": { "bot_token": "...", "chat_id": "..." },
  "discord_webhook": "https://discord.com/api/webhooks/..."
}
```

Hoặc `.env`:

```env
ALERTS_ENABLED=1
ALERTS_MIN_LEVEL=warning
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_CHAT_ID=123456789
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
```

Sự kiện điển hình: `bot_started`, `session_wait_start`, `session_resumed`, `kill_block`, `token_refresh_error`, `task_crashed`, …

Cooldownupe theo `(level, event, symbol, reason)` trong `cooldown_seconds`.

---

## 9. Tạo bot cá nhân từ đầu đến live

### Bước 0 — Cài đặt & `.env`

```console
cd DNSELightSpeedV2API
pip install urllib3 websockets certifi python-dotenv msgpack
cp .env.example .env
```

Điền tối thiểu: `api-key`, `secret-key`, `EMAIL_*` (nếu live).

#### Bảng `.env` quan trọng cho bot

| Biến | Ý nghĩa |
|------|---------|
| `api-key` / `secret-key` | Auth OpenAPI |
| `EMAIL_ADDRESS` / `EMAIL_PASSWORD` / `IMAP_*` | OTP trading token |
| `BOT_MODE` | `paper` \| `live` \| `smoke` \| `forever` (env; CLI example có thể ghi đè) |
| `BOT_CONFIG` | Đường dẫn JSON config |
| `DERIV_SYMBOL` | Ép 1 symbol (ghi đè `symbols`) |
| `BOT_STRATEGY` | Tên registry |
| `OHLC_RESOLUTION` / `OHLC_LOOKBACK_DAYS` | Timeframe & lookback |
| `BOT_RISK_PROFILE` | `conservative` \| `balanced` \| `aggressive` \| `fixed_qty` \| `custom` |
| `BOT_QTY` / `BOT_MAX_QTY` | Lot mặc định / max |
| `BOT_REQUIRE_AFFORDABLE` | Chặn khi `qmax` thiếu |
| `BOT_POLL_SECONDS` / `BOT_MAX_LOOPS` | Chu kỳ eval / số vòng `run()` |
| `BOT_ENABLE_WS` | Bật WebSocket |
| `BOT_USE_EXCHANGE_TP_SL` | Đẩy SL/TP lên sàn |
| `BOT_WAIT_FOR_SESSION` | Chờ phiên FIO (weekend/holiday/đêm) |
| `BOT_REQUIRE_SESSION` / `BOT_SYMBOL_ALLOWLIST` | Market gates |
| `BOT_MAX_PLACES_PER_HOUR` / `BOT_ORDER_TIMEOUT_SEC` / `BOT_CHASE_TICKS` | OMS |
| `BOT_EVENT_DRIVEN_BARS` | Eval khi nến đóng (WS) |
| `BOT_OHLC_WS_BUFFER` | Seed REST + cập nhật OHLC qua WS (mặc định tắt) |
| `BOT_OHLC_REST_RECONCILE_SEC` | Chu kỳ REST reconcile khi buffer bật (mặc định 600) |
| `ALERTS_*` / `TELEGRAM_*` / `DISCORD_*` | Cảnh báo |
| `BOT_KILL` | Remote kill |

### Bước 1 — Viết & đăng ký strategy

Tạo file trong `dnse_auto_bot/strategies/`, `@register("ten_ban")`, trả đúng `TradeSignal`.

Kiểm tra nhanh:

```python
from dnse_auto_bot.engine.registry import create, available
print(sorted(available()))
s = create("ten_ban", {"fast": 9})
```

### Bước 2 — Config JSON

Tạo `dnse_auto_bot/configs/my_live.json` (mẫu theo `smc_live.json`):

```json
{
  "version": 1,
  "mode": "live",
  "symbols": [
    {
      "symbol": "VN30F1M",
      "resolution": "5",
      "enabled": true,
      "max_qty": 1,
      "strategy": "ten_ban",
      "strategy_params": { "fast": 9, "slow": 21 }
    }
  ],
  "strategy": { "name": "ten_ban", "params": { "fast": 9, "slow": 21 } },
  "risk_profile": "conservative",
  "risk_overrides": {
    "default_quantity": 1,
    "max_quantity_per_order": 1,
    "require_affordable": true,
    "closed_bar_only": true,
    "max_loss_per_trade_points": 12,
    "max_hold_seconds": 14400,
    "daily_loss_limit_pct": 2.0
  },
  "lookback_days": 10,
  "poll_seconds": 30,
  "obtain_token": true,
  "enable_websocket": true,
  "require_session": true,
  "require_tradable": true,
  "symbol_allowlist": ["VN30F1M"],
  "max_places_per_hour": 12,
  "order_timeout_sec": 12,
  "use_exchange_tp_sl": true,
  "wait_for_session": true,
  "include_night_session": true,
  "min_strategy_bars": 50,
  "flatten_on_kill": true,
  "alerts": { "enabled": true, "min_level": "warning", "cooldown_seconds": 120 }
}
```

#### Nhiều symbol / timeframe

```json
"symbols": [
  { "symbol": "VN30F1M", "resolution": "5",  "enabled": true, "strategy": "ten_ban", "weight": 1.0 },
  { "symbol": "VN30F2M", "resolution": "15", "enabled": true, "strategy": "ema", "strategy_params": { "fast": 8, "slow": 21 } },
  { "symbol": "VN30F1Q", "resolution": "5",  "enabled": false }
]
```

- Mỗi symbol có thể **strategy riêng** + `resolution` riêng.  
- `weight` / `max_qty` phục vụ sizing / giới hạn.  
- `symbol_allowlist` nên khớp các mã `enabled`.

### Bước 3 — Chọn Risk

| Profile | Đặc điểm gợi ý |
|---------|----------------|
| `conservative` | 1 lot, 1 vị thế, daily loss ~2%, DD ~5%, `closed_bar_only`, spread chặt |
| `balanced` | max 2 lot / 2 vị thế, daily ~5% |
| `aggressive` | max 5, cho phép add, `closed_bar_only=false` |
| `fixed_qty` | qty cố định tối giản |
| `custom` | Base trống → tự set hết qua `risk_overrides` |

Custom trong JSON:

```json
"risk_profile": "custom",
"risk_overrides": {
  "default_quantity": 1,
  "max_open_positions": 1,
  "require_affordable": true,
  "daily_loss_limit_pct": 1.5,
  "max_drawdown_pct": 4.0,
  "max_loss_per_trade_points": 8,
  "trailing_stop_points": 3,
  "use_position_pnl_for_kill": true
}
```

Hoặc trong code (như example):

```python
from dnse_auto_bot import PortfolioRiskConfig, RiskProfile, DerivativeAutoBot, load_config

cfg = load_config("dnse_auto_bot/configs/my_live.json")
risk = PortfolioRiskConfig.from_profile(RiskProfile.CONSERVATIVE, default_quantity=1)
bot = DerivativeAutoBot(cfg, portfolio_risk=risk)
```

**Position risk:** sau fill, bracket lưu `stop_loss` / `take_profit` từ signal; khi `use_exchange_tp_sl` thì hard exit ở sàn, bot chỉ còn trail / `max_hold_seconds`.

### Bước 4 — Lắp bot & chạy theo tầng

```python
import asyncio
from dnse_auto_bot import DerivativeAutoBot, load_config, create_strategy, PortfolioRiskConfig, RiskProfile

cfg = load_config("dnse_auto_bot/configs/my_live.json", overrides={"mode": "paper"})
strat = create_strategy(cfg.strategy.name, cfg.strategy.params)
risk = PortfolioRiskConfig.from_profile(cfg.risk_profile, **(cfg.risk_overrides or {}))
bot = DerivativeAutoBot(cfg, strategy=strat, portfolio_risk=risk)

bot.run()                      # paper / live hữu hạn
# asyncio.run(bot.run_forever())  # live dài hạn
```

Hoặc clone pattern `build_engine_config` / `build_bot` / `main` từ `smc_full_bot_example.py`.

Thứ tự khuyến nghị:

1. **`verify`** — assert data / signal / risk / backtest parity (như SMC example)  
2. **`paper`** — chạy nhiều vòng, xem journal / health  
3. **`smoke`** — OTP + place/cancel (cần `remainSecure` đủ ~35–40M / 1 lot VN30 nếu muốn fill path)  
4. **`live` / `forever`** — tiền thật  

Kiểm tra ký quỹ:

```console
python dnse_auto_bot/examples/check_derivative_affordability.py
```

### Bước 5 — Theo dõi khi forever

| File | Nội dung |
|------|----------|
| `runtime/.../health.json` | `market_open`, session, token, metrics |
| `runtime/.../events.jsonl` | Sự kiện |
| `runtime/.../journal.csv` | Lệnh / fill |
| `runtime/.../oms_intents.jsonl` | Intent OMS |
| `runtime/.../KILL` | Tạo file này để dừng / flatten |

Session wait: ngoài giờ / T7–CN / ngày nghỉ (không có trong `workingDates`) → bot **chờ**; phiên mở → `session_resumed` rồi eval lại.

---

## 10. Checklist live

- [ ] `.env`: `api-key`, `secret-key`, `EMAIL_ADDRESS`, `EMAIL_PASSWORD` (App Password)
- [ ] Strategy `@register` + `evaluate` trả `TradeSignal` chuẩn (`action`, `reason`, SL/TP khi entry)
- [ ] Config: `symbols` + `resolution`, `risk_profile` / overrides, `symbol_allowlist`
- [ ] `obtain_token=true`, `use_exchange_tp_sl=true` (khuyến nghị live)
- [ ] `wait_for_session=true` cho forever
- [ ] `remainSecure` đủ 1 lot (`qmaxBuy/Sell ≥ qty`)
- [ ] Paper OK → smoke OTP OK → live 1 symbol nhỏ → forever
- [ ] Telegram/Discord (tuỳ chọn) với `min_level=warning`
- [ ] Biết cách tạo `KILL` / `BOT_KILL=1`
- [ ] Hiểu PCA / phiên nghỉ: bot chờ, không spam API

---

## Phụ lục A — Tham chiếu nhanh code

| Việc | Chỗ xem |
|------|---------|
| Example đầy đủ | `examples/smc_full_bot_example.py` |
| Strategy SMC | `strategies/smc_lq_ob.py` |
| Contract tín hiệu | `strategy.py` |
| Orchestrator | `engine/bot.py` |
| Config + env | `engine/config.py`, `.env.example` |
| Risk danh mục | `risk.py` |
| Position brackets | `engine/position_risk.py` |
| OTP | `engine/token_manager.py` |
| Phiên | `engine/session_watch.py` |
| Alerts | `engine/alerts.py` |
| Config live SMC | `configs/smc_live.json` |

---

## Phụ lục B — Sai lầm thường gặp

1. **Thiếu EMAIL IMAP** → không lấy được trading token.  
2. **`remainSecure=0`** → `require_affordable` chặn mọi entry.  
3. **Trả dict thay vì `TradeSignal`** → bot lỗi type.  
4. **`action` lạ** (vd. `"LONG"`) → `ValueError`. Dùng `BUY`/`SELL`.  
5. **Quên `@register`** → `Unknown strategy`.  
6. **`BOT_MODE=paper` trong `.env`** ghi đè CLI — example SMC đã force `forever→live`; bot tự viết cần ghi đè rõ sau `load_config`.  
7. **Tắt `wait_for_session`** trên forever → spam API ngoài giờ / cuối tuần.

---

*Tài liệu bám codebase `dnse_auto_bot` và example `smc_full_bot_example.py`. Khi API/engine đổi, ưu tiên mã nguồn và `dnse-documents-api.md`.*
