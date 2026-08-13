# Viết strategy mới — backtest và live

Một class `Strategy` dùng chung cho **backtest**, **paper**, **smoke** và **live**. Engine không đổi thuật toán theo mode: luôn gọi `evaluate(ctx) → TradeSignal`. Khác biệt nằm ở lớp thực thi (PaperBroker vs OMS/sàn), không nằm trong strategy.

| Tài liệu | Vai trò |
|----------|---------|
| [`_template/`](_template/) | Skeleton copy-folder |
| [`smc/`](smc/) | Ví dụ đầy đủ (SMC) |
| [`tutorial_create_dnse_auto_bot_derivative.md`](../../tutorial_create_dnse_auto_bot_derivative.md) | Tutorial hệ thống |
| [`dnse_auto_system_engine.md`](../../dnse_auto_system_engine.md) | Engine sau P0–P3 |

---

## 1. Ý tưởng cốt lõi

Bạn **không** viết hai strategy (một cho backtest, một cho live). Bạn viết **một** `evaluate`:

```text
OHLC + snapshot  →  StrategyContext  →  evaluate()  →  TradeSignal
                                              │
                    ┌─────────────────────────┼─────────────────────────┐
                    │                         │                         │
              run_backtest              DerivativeAutoBot          DerivativeAutoBot
              (PaperBroker,             mode=paper                 mode=live / forever
               không OTP/OMS)           (REST thật, fill giả)      (OTP, OMS, sàn)
```

Vì vậy:

- Logic tín hiệu phải **thuần**: chỉ đọc `ctx`, không gọi REST/WS, không `place()`.
- Entry nên kèm `stop_loss` / `take_profit` (giá tuyệt đối, điểm VN30) để paper và live cùng hiểu.
- Backtest thắng **không** chứng minh live an toàn (không mô phỏng OTP, nested TP/SL sàn, RiskGateway đầy đủ). Ladder bắt buộc: backtest → paper → smoke → live qty=1 → forever.

---

## 2. Contract

File nguồn: `dnse_auto_bot/strategy.py`.

### 2.1 `StrategyContext` — input của `evaluate`

Engine dựng context mỗi vòng (live) hoặc mỗi nến (backtest). Strategy **không** tự fetch.

| Field | Ý nghĩa | Backtest | Live / paper |
|-------|---------|----------|--------------|
| `symbol` | `VN30F1M` (symbolType) | có | có |
| `contract` / `trading` | Mã hợp đồng sàn / mã trading | contract bạn truyền | resolve từ DNSE |
| `resolution` | `"5"`, `"15"`, … | tham số `run_backtest` | config `symbols[].resolution` |
| `ohlc` | `{t,o,h,l,c,v}` — list đồng dài | slice 0..i | REST / WS buffer / persist |
| `closes` | Shortcut `ohlc["c"]` | có | có |
| `last_price` | Giá tham chiếu | close nến đang eval | quote/trade/last |
| `quote`, `trade` | BBO / last trade | thường rỗng | snapshot |
| `positions`, `orders`, `balances`, `session` | Tài khoản | rỗng trừ khi tự truyền | snapshot (soft-fail) |
| `bar_index`, `bar_time` | Index và unix time nến | `i` / `t[i]` | nến hiện tại |
| `extras` | Mở rộng engine | — | tuỳ |

**Không** dựa vào `positions`/`orders` để quyết định entry nếu muốn backtest khớp live: backtest mặc định không có sổ lệnh thật. Exit cấu trúc nên nằm trong `evaluate` (CLOSE*) hoặc để PositionRisk / sàn TP-SL.

### 2.2 `TradeSignal` — output bắt buộc

Phải là instance `TradeSignal`, **không** dict / `"LONG"` / số.

| `action` | Bot làm gì | Ánh xạ DNSE |
|----------|------------|-------------|
| `BUY` | Mở / tăng long | `NB` |
| `SELL` | Mở / tăng short | `NS` |
| `HOLD` | Không place | — |
| `CLOSE` / `CLOSE_LONG` / `CLOSE_SHORT` | Đóng vị thế | `close_position` / flatten |

Trường nên có khi **entry**:

| Trường | Ý nghĩa |
|--------|---------|
| `reason` | Chuỗi log / alert (vd. `ema_cross_up`) |
| `stop_loss` | Giá tuyệt đối (điểm chỉ số), không phải số tick |
| `take_profit` | Giá tuyệt đối |
| `quantity` | Lot gợi ý — bot có thể ghi đè bằng `PortfolioRisk.size_quantity` |
| `price` | LO gợi ý; bot thường tự lấy bid/ask |
| `bias` / `strength` / `meta` | Debug, trail (`meta["trailing_stop_points"]`), time-stop |

```python
return TradeSignal(
    ACTION_BUY,
    reason="ema_cross_up",
    stop_loss=closes[-1] - 5.0,
    take_profit=closes[-1] + 10.0,
    bias="bullish",
    meta={"fast": self.fast, "slow": self.slow},
)
```

Factory: `TradeSignal.hold("insufficient_bars")`.

Hook tùy chọn: `on_start()` / `on_stop()` — engine gọi khi bot start/stop hoặc khi **switch strategy** (flat).

### 2.3 Strategy **không** quyết định gì

Sau `evaluate`, `RiskGateway` (live/paper) chặn theo thứ tự:

```text
remote_kill → circuit → session_ready → market gates → portfolio kill
  → pretrade → affordability → OMS rate
```

Strategy chỉ nói “muốn vào/ra”. Thiếu quỹ, ngoài phiên, kill file, circuit… **không** cần (và **không nên**) tự kiểm trong `evaluate` nếu muốn backtest đọc được tín hiệu thuần.

Exception trong `evaluate` (một symbol) → hold + metric error; symbol khác / vòng sau vẫn chạy.

---

## 3. Tạo package (bắt buộc)

Mỗi chiến thuật = **một folder** dưới `dnse_auto_bot/strategies/`. `discover_builtin()` import mọi package top-level **không** bắt đầu `_`. Không sửa `bot.py`.

```text
dnse_auto_bot/strategies/_template/   → copy thành  strategies/foo/
  __init__.py
  strategy.py
  README.md
```

Tên folder `_foo` **không** được discover. `_template` cố ý không `@register`.

### 3.1 `foo/strategy.py`

```python
from dnse_auto_bot.engine.registry import register
from dnse_auto_bot.strategy import (
    ACTION_BUY, ACTION_SELL,
    Strategy, StrategyContext, TradeSignal,
)

class FooStrategy(Strategy):
    name = "foo"

    def __init__(self, fast: int = 9, slow: int = 21, sl_points: float = 5.0, **kwargs):
        self.fast = int(fast)
        self.slow = int(slow)
        self.sl_points = float(sl_points)

    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        closes = ctx.closes
        if len(closes) < self.slow + 2:
            return TradeSignal.hold("insufficient_bars")
        last = closes[-1]
        # ... logic thuần trên closes / ohlc ...
        if False:  # thay bằng điều kiện thật
            return TradeSignal(
                ACTION_BUY,
                reason="foo_long",
                stop_loss=last - self.sl_points,
                take_profit=last + self.sl_points * 2,
            )
        return TradeSignal.hold("no_setup")

@register("foo")
def build_foo(**params) -> FooStrategy:
    return FooStrategy(**params)
```

`**kwargs` trên `__init__` tránh vỡ khi JSON thừa key. Validate `fast < slow` nếu cần.

### 3.2 `foo/__init__.py`

```python
from . import strategy  # noqa: F401  — chạy @register khi import package
```

### 3.3 Kiểm tra registry

```python
from dnse_auto_bot.engine.registry import create, available
assert "foo" in available()
s = create("foo", {"fast": 8, "slow": 21})
print(s.evaluate)  # bound method
```

Builtin: `ema`, `ema_crossover`, `ema_with_bracket`, `hold`, `smc_lq_ob` (alias `smc`).

Config JSON:

```json
"strategy": { "name": "foo", "params": { "fast": 9, "slow": 21 } }
```

Ghi đè theo mã (optional):

```json
"symbols": [{
  "symbol": "VN30F1M",
  "resolution": "5",
  "strategy": "foo",
  "strategy_params": { "fast": 8, "slow": 21 },
  "max_qty": 1
}]
```

Env: `BOT_STRATEGY=foo` ghi đè tên registry mặc định.

---

## 4. Backtest — cùng `evaluate`, không OMS / OTP

`run_backtest` (trong `engine/backtest.py`) duyệt từng nến, cắt `ohlc` 0..i, gọi `strategy.evaluate(ctx)`, fill qua **PaperBroker**.

**Có:** closed-bar, fee/slippage tick, PositionRisk local (SL/TP/trail), rate-gate nhẹ, opt-in afford/session.

**Không mô phỏng:** OTP, WebSocket, RiskGateway đầy đủ, OMS persist, nested TP/SL sàn (`pnl-configs`).

```python
from dnse_auto_bot.engine.backtest import run_backtest
from dnse_auto_bot.engine.registry import create
from dnse_auto_bot.sdk.trading import DerivativeTrading

trader = DerivativeTrading()  # cần api-key để lấy OHLC
ohlc = trader.get_ohlc("VN30F1M", resolution="5", lookback_days=30)
# hoặc đọc cache bot đã lưu: runtime/ohlc/VN30F1M_5.json  (keys t/o/h/l/c/v)

result = run_backtest(
    create("foo", {"fast": 9, "slow": 21, "sl_points": 5}),
    symbol="VN30F1M",
    contract=trader.contract_of("VN30F1M"),
    ohlc=ohlc,
    quantity=1,
    resolution="5",
    closed_bar_only=True,   # khớp live conservative — bỏ nến đang hình thành
    fee_points=0.05,
    min_bars=50,
    # gần live hơn (opt-in):
    # require_affordable=True,
    # ppse_by_symbol={"VN30F1M": {"qmax_buy": 2, "qmax_sell": 2}},
    # respect_session=True,
    # session_open_fn=lambda ts: True,
)
print(result.winrate, result.max_drawdown, result.realized_pnl_points)
print(result.fills, result.reason_counts)
```

OHLC bắt buộc cùng schema `get_ohlc`: keys `t`, `o`, `h`, `l`, `c` (nên có `v`), list đồng dài, `t` unix seconds.

`closed_bar_only=True` (mặc định): backtest **không** đánh giá nến đầu; live conservative cũng chỉ vào khi nến đóng. Đặt `False` chỉ khi profile `aggressive` / nghiên cứu intrabar.

Nhiều mã: `run_backtest_portfolio([{symbol, contract, ohlc, strategy, ...}, ...])` — chung PaperBroker + place gate.

Ví dụ SMC dài: `dnse_auto_bot/examples/smc_m5_long_backtest.py`.

Unit test `evaluate` không cần sàn:

```python
from dnse_auto_bot.strategy import StrategyContext

ctx = StrategyContext(
    symbol="VN30F1M",
    contract="41I1G8000",
    trading="41I1G8000",
    resolution="5",
    ohlc={"t": [...], "o": [...], "h": [...], "l": [...], "c": [...], "v": [...]},
    last_price=1910.0,
    bar_index=len(closes) - 1,
)
sig = create("foo", {}).evaluate(ctx)
assert sig.action in {"BUY", "SELL", "HOLD", "CLOSE", "CLOSE_LONG", "CLOSE_SHORT"}
```

---

## 5. Paper — REST thật, fill giả

Cùng strategy + engine đầy đủ (gates, kill, journal, RiskGateway) nhưng **không** OTP / place DNSE.

`dnse_auto_bot/configs/my_paper.json` (rút gọn):

```json
{
  "version": 1,
  "mode": "paper",
  "symbols": [{ "symbol": "VN30F1M", "resolution": "5", "enabled": true }],
  "strategy": { "name": "foo", "params": { "fast": 9, "slow": 21 } },
  "risk_profile": "conservative",
  "obtain_token": false,
  "enable_websocket": false,
  "use_exchange_tp_sl": false,
  "wait_for_session": false,
  "ohlc_persist": true,
  "runtime_dir": "dnse_auto_bot/runtime",
  "lookback_days": 10,
  "min_strategy_bars": 50,
  "closed_bar_only": true
}
```

```python
from dnse_auto_bot import DerivativeAutoBot, load_config
DerivativeAutoBot(load_config("dnse_auto_bot/configs/my_paper.json")).run()
```

Xem `runtime/journal.csv`, `events.jsonl`, `health.json`, `ohlc/VN30F1M_5.json`.

Mẫu có sẵn: `configs/paper.json`, `configs/smc_paper.json`.

---

## 6. Live / forever — cùng JSON `strategy.name`

Engine thêm: email OTP → trading token, `restore_session` (OMS + state + OHLC persist), RiskGateway, OMS, exchange nested TP/SL.

Mẫu: `configs/smc_live.json`, `configs/live_conservative.json`.

```python
import asyncio
from dnse_auto_bot import DerivativeAutoBot, load_config
cfg = load_config("dnse_auto_bot/configs/my_live.json")
asyncio.run(DerivativeAutoBot(cfg).run_forever())
```

CLI: `python -m dnse_auto_bot forever` với `BOT_CONFIG=...` và `BOT_STRATEGY=foo`.

Live an toàn (JSON): `require_tradable`, `symbol_allowlist`, `flatten_on_kill`, `arm_when_funded`, `gate_fail_closed`, `wait_for_session`, `use_exchange_tp_sl`, `ohlc_ws_buffer`.

### Đổi strategy khi đang chạy

Chỉ **áp dụng** khi sổ **flat** (không vị thế PositionRisk, không paper position, không OMS open). Còn vị thế → `queued` + event `strategy_switch_queued`.

- File `runtime/SWITCH` (JSON): `{"name": "hold", "params": {}}`
- Telegram (cùng `chat_id` cấu hình): `/switch hold`

### Ladder

1. **Backtest** — logic tín hiệu + SL/TP trên lịch sử  
2. **Paper** — gates / journal / persist trên data REST  
3. **Smoke** — OTP + LO xa rồi cancel (tập API, không cần tín hiệu thắng)  
4. **Live qty=1** — `max_loops` nhỏ hoặc theo dõi sát  
5. **Forever** — WS + session wait + reconcile  

---

## 7. File runtime liên quan strategy

Trong `runtime_dir` (mặc định `dnse_auto_bot/runtime/`):

| File | Vai trò |
|------|---------|
| `journal.csv` | Place / close / paper fill |
| `events.jsonl` | `underfunded`, `strategy_error`, `strategy_switch_*`, … (rotate ~20MB, redact secret) |
| `state.json` | Pause, bar time, brackets — atomic write |
| `health.json` | Heartbeat, `config_hash`, `session_ready`, strategy name |
| `oms_active.json` / `oms_intents.jsonl` | OMS resume / audit |
| `ohlc/{SYMBOL}_{tf}.json` | Cache nến (`ohlc_persist`, mặc định bật; `BOT_OHLC_PERSIST=0` tắt) |
| `KILL` | Remote kill (Telegram `/kill` cũng tạo file này) |
| `SWITCH` | Đổi strategy khi flat |
| `bot.lock` | Một instance |

OHLC persist **không** thay REST: restore load với `stale=True` rồi reconcile; REST lỗi mới fallback `source: ohlc_persist`. Dùng lại file này cho backtest offline.

---

## 8. Sai lầm thường gặp

1. Quên `@register` hoặc `__init__.py` không import `strategy` → `Unknown strategy`.
2. `action="LONG"` → `ValueError`. Dùng `BUY` / `SELL`.
3. Trả dict → live isolate thành hold (`strategy_bad_return`).
4. Gọi API trong `evaluate` → backtest ≠ live, chậm, timeout.
5. Không SL/TP khi live `use_exchange_tp_sl` → không đẩy `pnl-configs`.
6. `BOT_MODE=paper` trong `.env` ghi đè CLI — set rõ sau `load_config`.
7. Copy `_template` nhưng để tên folder `_foo` → discover **bỏ qua**.
8. Raise khi thiếu nến thay vì `TradeSignal.hold(...)` — live bắt exception thành hold; backtest mất bar khó debug.
9. Dựa `ctx.positions` để “đã vào lệnh chưa” — backtest rỗng; dùng state nội bộ strategy **cẩn thận** (không persist trừ khi tự lưu).
10. Đổi strategy lúc đang có vị thế — SWITCH chỉ queue, không apply.
