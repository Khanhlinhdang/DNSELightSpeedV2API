# Tutorial: Tạo DNSE Auto Bot phái sinh từ đầu đến live

Tài liệu này hướng dẫn **hiểu hệ thống** `dnse_auto_bot` và **tự viết một bot phái sinh DNSE đạt chuẩn** (paper → smoke → live forever), lấy `dnse_auto_bot/examples/smc_full_bot_example.py` làm mẫu tham chiếu chính.

| Tài liệu liên quan | Vai trò |
|--------------------|---------|
| [dnse_auto_system_engine.md](dnse_auto_system_engine.md) | Engine sau P0–P3: RiskGateway, restore, SWITCH, Telegram, OHLC persist |
| [dnse_auto_bot/strategies/README.md](dnse_auto_bot/strategies/README.md) | **Viết strategy mới** — contract, backtest, paper, live |
| [dnse_auto_bot_tutorial.md](dnse_auto_bot_tutorial.md) | Hướng dẫn dùng nhanh / tham số |
| [README.vi.md](README.vi.md) | SDK + biến môi trường |
| [deploy/HEALTHCHECK.md](deploy/HEALTHCHECK.md) | `watch_health` TTL / Docker |
| [dnse-documents-api.md](dnse-documents-api.md) | API đã verify live |
| [.env.example](.env.example) | Template secrets |

> Phạm vi: **phái sinh DNSE (VN30F\*)**. Stock/cash không phải first-class path của `DerivativeAutoBot`.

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

1. **SDK ổn định** — gọi OpenAPI REST + WebSocket qua `DNSEClientV2` / `DerivativeTrading` (resolve `VN30F1M` → contract sàn, PPSE, order, position, TP/SL sàn). Transport chính thức: `dnse_sdk.dnse`.
2. **Engine bot** — strategy pluggable (cùng `evaluate` cho backtest và live), RiskGateway, restore session, OMS persist, paper/backtest, circuit breaker, remote kill, SWITCH, metrics/health.
3. **Vận hành dài hạn** — email OTP → trading token (backoff khi IMAP lỗi), chờ phiên (T7/CN/ngày nghỉ), exchange TP/SL, Telegram outbound + inbound (`/status /kill /pause /switch`), OHLC persist, `watch_health`.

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
  sdk/                 # DNSEClientV2, DerivativeTrading, order_utils, resources/typed
  engine/
    bot.py             # Facade DerivativeAutoBot (~450 LOC): run / run_forever / wiring
    eval_cycle.py      # Mixin: OHLC helpers + _evaluate_symbol / _run_once
    live_executor.py   # Mixin: paper / live / smoke place + exchange TP/SL
    runtime_loops.py   # Mixin: session / eval / reconcile / token / WS / heartbeat
    config.py, registry.py, market_gates.py, oms.py, paper_broker.py, backtest.py
    token_manager.py, position_risk.py, session_watch.py, alerts.py, metrics.py
    circuit_breaker.py, affordability.py, ohlc_buffer.py, execution.py
    risk_gateway.py, strategy_switch.py
  strategy.py          # Contract: Strategy / StrategyContext / TradeSignal
  strategies/          # Builtin ema/hold; mỗi chiến thuật mới = 1 folder
    README.md          # Hướng dẫn viết strategy (backtest + live)
    smc/               # Canonical SMC package (strategy.py + joshua.py)
    smc_lq_ob.py       # Shim tương thích import cũ
    _template/         # Skeleton copy khi tạo strategy mới
  ops/                 # watch_health — TTL health.json
  risk.py              # PortfolioRiskConfig + PortfolioRiskManager
  configs/             # default | paper | live_conservative | smc_*
  examples/            # smc_full_bot_example.py, …
  runtime/             # health.json, events.jsonl, journal.csv, state.json,
                       # oms_intents.jsonl, oms_active.json, ohlc/, KILL, SWITCH, lock
```

API public giữ nguyên: `DerivativeAutoBot`, `load_config`, `run_backtest` / `run_backtest_portfolio`, `TradeSignal` / `Strategy`. **Không cần sửa `bot.py`** nếu chỉ đổi strategy.

### 2.2 Vai trò từng thành phần

| Thành phần | Module | Tính năng chính |
|------------|--------|-----------------|
| **Config** | `engine/config.py` | JSON + env (`BOT_*`); gates, OMS, session, `gate_fail_closed`, `arm_when_funded`, circuit |
| **Registry** | `engine/registry.py` | `@register("name")` → `create_strategy(name, params)` |
| **Strategy** | `strategy.py` + `strategies/*` | `evaluate(ctx) → TradeSignal` |
| **DerivativeAutoBot** | `bot.py` + 3 mixins | Facade: `run()` / `run_forever()`; eval/exec/loops tách file |
| **TokenManager** | `token_manager.py` | OTP → IMAP → token; **exponential backoff** khi fail |
| **SessionWatcher** | `session_watch.py` | Lịch FIO + working dates; chờ T7/CN/ngày nghỉ |
| **MarketGates** | `market_gates.py` | allowlist, session, tradable, tuổi quote |
| **RiskGateway** | `risk_gateway.py` | Một cổng: remote_kill → circuit → session → gates → kill → pretrade → afford → OMS rate |
| **StrategySwitcher** | `strategy_switch.py` | Đổi strategy chỉ khi flat (`SWITCH` / Telegram `/switch`) |
| **Affordability** | `affordability.py` | Preflight qmax; `underfunded` + `arm_when_funded` |
| **CircuitBreaker** | `circuit_breaker.py` | Reconcile fail N lần → `trading_paused` |
| **PortfolioRisk** | `risk.py` | Sizing, affordable, kill daily/drawdown, flatten opposite |
| **PositionRisk** | `position_risk.py` | Bracket SL/TP/trail/time; **key theo trading/contract** |
| **OMS** | `oms.py` | Rate limit, timeout, chase; **`oms_active.json` reload**; partial→chase→cancel |
| **ExecutionPipeline** | `execution.py` | Hàng đợi async Intent → fill/reject |
| **PaperBroker** | `paper_broker.py` | Fill giả trong `mode=paper` |
| **Backtest** | `backtest.py` | `run_backtest` + `run_backtest_portfolio` (gần paper; ≠ exchange TP/SL) |
| **DerivativeTrading** | `sdk/trading.py` | Place/modify/cancel/close + `set_tp_sl_position` |
| **AlertBus** | `alerts.py` | Log + TG/Discord; inbound `/status /kill /pause /switch`; quiet hours |
| **State / Health** | `runtime_helpers.py`, `metrics.py` | Atomic `state.json`; health `config_hash` / `session_ready`; log rotate + redact |

### 2.3 Sơ đồ tương tác

```text
┌──────────────────────── .env + configs/*.json ────────────────────────┐
│  api-key, EMAIL_*, BOT_*, risk_profile, symbols, strategy, alerts     │
└───────────────────────────────┬───────────────────────────────────────┘
                                │ load_config()
                                ▼
┌────────── DerivativeAutoBot (bot.py + EvalCycle / LiveExecutor / RuntimeLoops) ──┐
│  run() | run_forever()                                                            │
│                                                                                   │
│  TokenManager ──► email OTP (+ backoff) ──► trading_token                         │
│  restore_session ► OMS resume + OHLC persist; eval freeze đến session_ready       │
│  SessionWatch ──► chờ phiên / resume                                              │
│  RiskGateway  ──► remote_kill → circuit → session → gates → kill → pretrade       │
│                   → afford → OMS rate                                             │
│  Strategy     ──► TradeSignal (try/except per-symbol → hold)                      │
│  PortfolioRisk──► qty / kill                                                      │
│  OMS+Pipeline ──► OrderIntent (oms_active.json)                                   │
│       ├─ paper → PaperBroker                                                      │
│       └─ live  → DerivativeTrading → DNSE OpenAPI                                 │
│                    └─ set_tp_sl_position (nested pnl-configs + GET)                │
│  PositionRisk ──► CLOSE (trail/time; hard SL/TP nếu tắt exchange)                 │
│  SWITCH / Telegram / Alerts / Metrics / health.json / state.json / ohlc/*.json    │
└───────────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Cơ chế hoạt động tổng thể

### 3.1 Modes

| Mode | Ý nghĩa |
|------|---------|
| `paper` | REST data thật + fill giả (`PaperBroker`), **không OTP**, không place DNSE; `gate_fail_closed` thường tắt |
| `smoke` | Place LO xa → cancel/flatten — tập OTP + API |
| `live` | Place/close theo tín hiệu + risk + (mặc định) exchange TP/SL |
| `forever` | `run_forever()` = live dài hạn (WS + eval + reconcile + token + session wait) |

Điều kiện nhanh theo mode: xem bảng trong [dnse_auto_system_engine.md](dnse_auto_system_engine.md) §3.

### 3.2 `run()` vs `run_forever()`

**`run()`** — vòng hữu hạn (`max_loops`), sleep `poll_seconds` giữa các vòng.

**`run_forever()`** — các task asyncio (trong `runtime_loops.py`):

| Task | Việc |
|------|------|
| `session_watch` | Poll phiên; ngoài giờ ngủ; mở lại → resume WS |
| `eval_loop` | Khi `market_open`, `session_ready`, và **không** `trading_paused`: eval → strategy → execute |
| `reconcile_loop` | Đồng bộ positions/orders; retry TP/SL; lỗi liên tiếp → **circuit breaker** |
| `token_loop` | Refresh OTP khi sắp hết hạn; **bỏ qua nếu đang backoff** |
| `heartbeat_loop` | Ghi `health.json` (`config_hash`, `session_ready`); đọc `KILL` / `SWITCH`; poll Telegram |
| `ws_watchdog` | Giữ WS; tạm dừng ngoài phiên |

Task crash được **restart** (không kill cả bot) để chạy tháng/năm.

### 3.3 An toàn vận hành (tóm tắt)

| Cơ chế | Hành vi |
|--------|---------|
| `restore_session` | Trước place: nạp OMS + `state.json` + OHLC persist; eval freeze `session_not_ready` |
| `RiskGateway` | Một thứ tự chặn cho eval và live place (reason code thống nhất) |
| `gate_fail_closed` | Live/smoke: `is_tradable` exception → coi **không** tradable (chặn place). Paper: fail-open mặc định. |
| `arm_when_funded` | `qmax < qty` → event `underfunded`, skip place, **tiếp tục loop** chờ đủ quỹ |
| `dynamic_size_to_qmax` | (tuỳ chọn) clamp qty = min(want, qmax) |
| Circuit breaker | Reconcile fail N lần (`reconcile_fail_threshold`, mặc định 5) → `trading_paused`; dispatch skip `circuit_open` |
| Remote kill | File `runtime/.../KILL`, `BOT_KILL=1`, hoặc Telegram `/kill`; `flatten_on_kill` đóng vị thế |
| Strategy switch | `runtime/SWITCH` hoặc `/switch name` — **chỉ apply khi flat**; không thì queued |
| Graceful stop | Drain pipeline → persist → `bot_stopped` → release `bot.lock` |

---

## 4. Flow xử lý data

Luồng data giống `explain_context_pipeline` trong `smc_full_bot_example.py` và `_evaluate_symbol` trong `eval_cycle.py`:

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
is_tradable(symbol)             → exception: live/smoke fail-closed
        │
        ▼
_get_ohlc_for_eval(resolution, lookback)
  │  ohlc_ws_buffer=false: REST get_ohlc mỗi vòng (paper thường vậy)
  │  ohlc_ws_buffer=true (smc_live / live_conservative): buffer WS + REST reconcile
  │  ohlc_persist=true: ghi runtime/ohlc/{SYMBOL}_{tf}.json; restore load stale rồi REST
  │     REST seed lỗi → fallback source=ohlc_persist
  → {t,o,h,l,c,v} (+ source=ohlc_buffer | ohlc_persist)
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

- `get_orders` / `get_positions` soft-fail — HTTP 400 không chết eval; nhưng reconcile **circuit** sẽ pause nếu lỗi cứng liên tiếp.
- `closed_bar_only` + cùng `bar_time` → `waiting_new_bar`.
- `min_strategy_bars` / strategy `min_bars` → warmup.
- Entry live: affordability preflight trên PPSE; thiếu quỹ → `underfunded` (không spam reject sàn).

WS (khi bật): quote / trade / OHLC; `event_driven_bars` wake eval khi `ohlc_closed`. Env: `BOT_OHLC_WS_BUFFER`, `BOT_OHLC_REST_RECONCILE_SEC`, `BOT_OHLC_PERSIST`, `BOT_GATE_FAIL_CLOSED`.

---

## 5. Flow Strategy → tín hiệu

> **Hướng dẫn đầy đủ (copy-folder, backtest, paper, live, SWITCH):** [`dnse_auto_bot/strategies/README.md`](dnse_auto_bot/strategies/README.md).

Cùng một `evaluate(ctx) → TradeSignal` cho **backtest** (`run_backtest`) và **live** (`DerivativeAutoBot`). Engine không đổi thuật toán theo mode.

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

### 5.2 Ví dụ tối thiểu (custom strategy — một thư mục riêng)

**Quy ước:** mỗi chiến thuật mới nằm trong `dnse_auto_bot/strategies/<tên>/`
(xem `strategies/_template/` và `strategies/smc/`).

```python
# dnse_auto_bot/strategies/my_ema/strategy.py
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
        return TradeSignal.hold("no_cross")

@register("my_ema")
def build_my_ema(**params):
    return MyEmaStrategy(**params)
```

Trong `strategies/my_ema/__init__.py`:

```python
from . import strategy  # noqa: F401  — đăng ký registry
```

Copy từ `strategies/_template/` nếu muốn checklist sẵn. Chi tiết từng bước + ví dụ `run_backtest`: [`strategies/README.md`](dnse_auto_bot/strategies/README.md).

Import package (hoặc để `discover_builtin` quét `strategies/<tên>/`) rồi trong config:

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

SMC mẫu: `@register("smc_lq_ob")` trong `strategies/smc/strategy.py` (shim: `strategies/smc_lq_ob.py`).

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

### 5.5 Cùng strategy cho backtest và live

`evaluate` **không** biết mình đang backtest hay live. Engine bọc khác nhau:

| | Backtest `run_backtest` | Paper / live `DerivativeAutoBot` |
|--|------------------------|----------------------------------|
| Gọi | Mỗi nến, cắt OHLC 0..i | Mỗi vòng eval (nến đóng nếu `closed_bar_only`) |
| Fill | PaperBroker | PaperBroker / OMS + DNSE |
| OTP / WS / nested TP-SL sàn | không | live/smoke: có |
| RiskGateway đầy đủ | không (opt-in afford/session) | có |

```python
from dnse_auto_bot.engine.backtest import run_backtest
from dnse_auto_bot.engine.registry import create

result = run_backtest(
    create("my_ema", {"fast": 9, "slow": 21}),
    symbol="VN30F1M",
    contract="41I1G8000",
    ohlc=ohlc,  # keys t/o/h/l/c/v
    closed_bar_only=True,
)
```

Ladder: backtest → paper → smoke → live qty=1 → forever. Chi tiết: [`strategies/README.md`](dnse_auto_bot/strategies/README.md).

---

## 6. Flow thực thi lệnh khi có tín hiệu

### 6.1 Pipeline trong một vòng eval

```text
session_ready? / _remote_kill? / trading_paused (circuit)?
    │  freeze eval nếu chưa restore_session
    ▼
snapshot + OHLC → RiskGateway.evaluate_entry
    (remote_kill → circuit → session → gates → kill → pretrade → afford → OMS rate)
    │ fail → HOLD (reason code thống nhất)
    ▼
PositionRisk.check (key = trading/contract; trail / time / SL-TP local)
    │ hit → CLOSE intent
    ▼
Strategy.evaluate(ctx) → TradeSignal   (exception → hold, loop sống)
    │ HOLD → skip
    ▼
PortfolioRisk sizing → OrderIntent → OMS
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
- PositionRisk **không** poll hard SL/TP (để sàn xử lý); bracket key ưu tiên `trading` / `contract`.

**`use_exchange_tp_sl=false` hoặc paper:**

- PositionRisk poll giá → emit `CLOSE` khi chạm SL/TP / trail / max hold.

### 6.3 OMS

- `max_places_per_hour` / `min_place_interval_sec` — chống spam  
- `order_timeout_sec` — chờ fill; Pending → cancel → `TIMEOUT`  
- `chase_ticks` — **một** lần modify khi `PartiallyFilled`, rồi cancel phần còn  
- `filled_qty` ghi từ order detail khi có  
- `client_order_id` (= intent id) trong meta; truyền place nếu SDK nhận, không thì chỉ audit  
- Snapshot `oms_active.json` — restart bot **nạp lại** intent chưa terminal  
- Audit append-only: `oms_intents.jsonl`  

Backtest: `run_backtest` / `run_backtest_portfolio` dùng PaperBroker + rate-gate nhẹ; **không** mô phỏng OTP / WS / exchange nested TP-SL.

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
2. **Token loop** (~5 phút): nếu không fresh (~6 giờ) và **không** `in_backoff()` → refresh  
3. **Fail IMAP/OTP**: exponential backoff (`next_retry_at`); sau N fail → alert `token_refresh_failed` (critical)  
4. **API `INVALID_TRADING_TOKEN`**: invalidate → cho phép refresh ngay 1 lần  

**Không** dùng `SKIP_TOKEN` / `TRADING_TOKEN` làm shortcut cho auto-bot.  
Debug IMAP: có thể set tạm `TRADING_OTP` / `DNSE_OTP` khi gọi SDK thủ công.

Paper: `obtain_token=false` — không gửi OTP.

Health: `token.in_backoff`, `token.backoff_remaining_sec`, `token.last_error`.

---

## 8. Cảnh báo Telegram / Discord

`AlertBus` đọc từ `config.alerts` + env. Post mạng chạy trên **daemon thread** + queue (emit không block eval); full queue → drop/coalesce.

```json
"alerts": {
  "enabled": true,
  "min_level": "warning",
  "cooldown_seconds": 120,
  "quiet_hours": "22:00-06:00",
  "commands": true,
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

Sự kiện điển hình: `bot_started`, `session_wait_start`, `session_resumed`, `kill_block`, `underfunded`, `reconcile_circuit_open`, `token_refresh_failed`, `token_refresh_error`, `task_crashed`, `strategy_switch_queued`, …

Cooldown theo `(level, event, symbol, reason)` trong `cooldown_seconds`.

**Quiet hours** (`alerts.quiet_hours`, vd. `22:00-06:00`): chặn Telegram **info**; vẫn gửi **critical** (kill, token fail, circuit).

**Lệnh inbound** (chỉ `chat_id` đã cấu hình; `alerts.commands=true`):

| Lệnh | Hành vi |
|------|---------|
| `/status` | JSON: mode, strategy, `session_ready`, pause, OMS open |
| `/kill` | Tạo `runtime/KILL`, pause, request stop |
| `/pause` | Pause entries (không flatten trừ khi đã bật flatten-on-kill riêng) |
| `/switch <name>` | Đổi strategy khi **flat**; không thì queued |

Đổi strategy bằng file (heartbeat đọc rồi xóa): `runtime/SWITCH` chứa `{"name": "hold", "params": {}}`.

---

## 9. Tạo bot cá nhân từ đầu đến live

### Bước 0 — Cài đặt & `.env`

```console
cd DNSELightSpeedV2API
pip install -r requirements.txt
# tối thiểu: urllib3 websockets certifi python-dotenv msgpack pydantic>=2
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
| `BOT_GATE_FAIL_CLOSED` | `1`/`0` — live fail-closed khi tradable lỗi |
| `BOT_ARM_WHEN_FUNDED` | `1` — thiếu qmax thì chờ, không coi lỗi cứng |
| `BOT_DYNAMIC_SIZE_TO_QMAX` | Clamp qty theo qmax |
| `BOT_RECONCILE_FAIL_THRESHOLD` / `BOT_RECONCILE_PAUSE_SEC` | Circuit breaker reconcile |
| `BOT_MAX_PLACES_PER_HOUR` / `BOT_ORDER_TIMEOUT_SEC` / `BOT_CHASE_TICKS` | OMS |
| `BOT_EVENT_DRIVEN_BARS` | Eval khi nến đóng (WS) |
| `BOT_OHLC_WS_BUFFER` | Seed REST + OHLC WS (live configs mặc định bật) |
| `BOT_OHLC_REST_RECONCILE_SEC` | Chu kỳ REST reconcile khi buffer bật (mặc định 600) |
| `BOT_OHLC_PERSIST` | `0` = tắt cache nến `runtime/ohlc/` (mặc định bật) |
| `BOT_OMS_RESUME` | `0` = không resume OMS lúc startup (mặc định bật) |
| `ALERTS_*` / `TELEGRAM_*` / `DISCORD_*` | Cảnh báo + lệnh `/status /kill /pause /switch` |
| `BOT_KILL` | Remote kill |

### Bước 1 — Viết & đăng ký strategy

Làm theo [`dnse_auto_bot/strategies/README.md`](dnse_auto_bot/strategies/README.md):

1. Copy `strategies/_template/` → `strategies/<ten_ban>/` (tên **không** bắt đầu `_`).
2. Viết `evaluate(ctx) → TradeSignal` (`BUY`/`SELL`/`HOLD`/`CLOSE*`); entry nên có SL/TP tuyệt đối.
3. Uncomment `@register("ten_ban")`; `__init__.py` phải `from . import strategy`.
4. **Backtest** cùng class: `run_backtest(create("ten_ban", {...}), ...)`.
5. Config `"strategy": { "name": "ten_ban", "params": {} }` rồi paper → smoke → live.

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
  "ohlc_ws_buffer": true,
  "ohlc_rest_reconcile_sec": 600,
  "gate_fail_closed": true,
  "arm_when_funded": true,
  "reconcile_fail_threshold": 5,
  "reconcile_pause_sec": 120,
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

**Position risk:** sau fill, bracket lưu theo key `trading`/`contract`; `stop_loss` / `take_profit` từ signal. Khi `use_exchange_tp_sl` thì hard exit ở sàn, bot chỉ còn trail / `max_hold_seconds`.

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
| `runtime/.../health.json` | Heartbeat, `config_hash`, `session_ready`, circuit, token, affordability |
| `runtime/.../events.jsonl` | Sự kiện; rotate ~20MB; redact secret |
| `runtime/.../journal.csv` | Lệnh / fill |
| `runtime/.../state.json` | Persist atomic; position_risk brackets |
| `runtime/.../oms_intents.jsonl` | Audit OMS |
| `runtime/.../oms_active.json` | Intent chưa terminal (`restore_session`) |
| `runtime/.../ohlc/{SYMBOL}_{tf}.json` | Cache nến (`ohlc_persist`) |
| `runtime/.../KILL` | Remote kill / Telegram `/kill` |
| `runtime/.../SWITCH` | Đổi strategy khi flat |
| `runtime/.../bot.lock` | Một instance |

Session wait: ngoài giờ / T7–CN / ngày nghỉ (không có trong `workingDates`) → bot **chờ**; phiên mở → `session_resumed` rồi eval lại.

---

## 10. Checklist live

- [ ] `.env`: `api-key`, `secret-key`, `EMAIL_ADDRESS`, `EMAIL_PASSWORD` (App Password)
- [ ] Strategy `@register` + `evaluate` trả `TradeSignal` chuẩn (`action`, `reason`, SL/TP khi entry)
- [ ] Config: `symbols` + `resolution`, `risk_profile` / overrides, `symbol_allowlist`
- [ ] `obtain_token=true`, `use_exchange_tp_sl=true` (khuyến nghị live)
- [ ] `wait_for_session=true`, `gate_fail_closed=true`, `arm_when_funded=true` cho forever
- [ ] `ohlc_ws_buffer=true` (live) hoặc hiểu REST poll nếu tắt
- [ ] `remainSecure` đủ 1 lot (`qmaxBuy/Sell ≥ qty`) — hoặc chấp nhận bot chờ `underfunded`
- [ ] Paper OK → smoke OTP OK → live 1 symbol nhỏ → forever
- [ ] Telegram/Discord (tuỳ chọn) với `min_level=warning`; biết `/status /kill /pause /switch` và `quiet_hours`
- [ ] Biết cách tạo `KILL` / `BOT_KILL=1` / `SWITCH`; đọc `health.session_ready` / `trading_paused` / circuit
- [ ] `ohlc_persist` (mặc định) — cache nến; REST vẫn reconcile
- [ ] Hiểu PCA / phiên nghỉ: bot chờ, không spam API
- [ ] Deploy: `python -m dnse_auto_bot.ops.watch_health` (TTL 3× heartbeat) — xem `deploy/HEALTHCHECK.md`

---

## Phụ lục A — Tham chiếu nhanh code

| Việc | Chỗ xem |
|------|---------|
| Example đầy đủ | `examples/smc_full_bot_example.py` |
| Strategy SMC (canonical) | `strategies/smc/` (`strategy.py`, `joshua.py`) |
| Strategy SMC (shim cũ) | `strategies/smc_lq_ob.py` |
| Template strategy mới | `strategies/_template/` |
| **Viết strategy (backtest + live)** | [`strategies/README.md`](dnse_auto_bot/strategies/README.md) |
| Contract tín hiệu | `strategy.py` |
| Facade bot | `engine/bot.py` |
| RiskGateway | `engine/risk_gateway.py` |
| Strategy switch | `engine/strategy_switch.py` |
| Eval / OHLC | `engine/eval_cycle.py` |
| Place / TP-SL | `engine/live_executor.py` |
| Forever loops | `engine/runtime_loops.py` |
| Health TTL | `python -m dnse_auto_bot.ops.watch_health` |
| Config + env | `engine/config.py`, `.env.example` |
| Risk danh mục | `risk.py` |
| Position brackets | `engine/position_risk.py` |
| Affordability | `engine/affordability.py` |
| Circuit breaker | `engine/circuit_breaker.py` |
| OMS | `engine/oms.py` |
| OTP | `engine/token_manager.py` |
| Phiên | `engine/session_watch.py` |
| Alerts | `engine/alerts.py` |
| Engine overview | [dnse_auto_system_engine.md](dnse_auto_system_engine.md) |
| Config live SMC | `configs/smc_live.json` |

---

## Phụ lục B — Sai lầm thường gặp

1. **Thiếu EMAIL IMAP** → không lấy được trading token (backoff rồi alert critical).  
2. **`remainSecure=0` / qmax&lt;lot** → `underfunded`; bot chờ nếu `arm_when_funded` (không phải “hỏng strategy”).  
3. **Trả dict thay vì `TradeSignal`** → bot lỗi type.  
4. **`action` lạ** (vd. `"LONG"`) → `ValueError`. Dùng `BUY`/`SELL`.  
5. **Quên `@register`** → `Unknown strategy`.  
6. **`BOT_MODE=paper` trong `.env`** ghi đè CLI — example SMC đã force `forever→live`; bot tự viết cần ghi đè rõ sau `load_config`.  
7. **Tắt `wait_for_session`** trên forever → spam API ngoài giờ / cuối tuần.  
8. **Sửa monolith cũ** — logic eval/exec/loops nằm ở mixins; chỉ đổi strategy + config là đủ.  
9. **Backtest thắng ≠ live** — backtest không có OTP / exchange TP-SL / RiskGateway đầy đủ; luôn paper → smoke trước live.  
10. **Folder `_foo`** — discover bỏ qua tên bắt đầu `_`.  
11. **SWITCH lúc còn vị thế** — chỉ queue, không apply cho đến khi flat.

---

*Tài liệu bám codebase `dnse_auto_bot` (engine tách mixin + an toàn live) và example `smc_full_bot_example.py`. Chi tiết đánh giá engine: [dnse_auto_system_engine.md](dnse_auto_system_engine.md). Khi API đổi, ưu tiên mã nguồn và `dnse-documents-api.md`.*
