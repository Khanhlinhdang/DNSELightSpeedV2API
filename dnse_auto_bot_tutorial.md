# Hướng dẫn dnse_auto_bot

Tài liệu tiếng Việt để **hiểu và dùng ngay** gói auto-trade phái sinh DNSE trong repo này.

- Bản tổng quan SDK: [README.vi.md](README.vi.md) · [README.md](README.md)
- API đã kiểm chứng live: [dnse-documents-api.md](dnse-documents-api.md)
- Template môi trường: [.env.example](.env.example)

---

## 1. Mục đích

`dnse_auto_bot` giúp bạn:

1. Gọi DNSE OpenAPI (REST + WebSocket) qua lớp **SDK** ổn định.
2. Chạy bot phái sinh với **strategy pluggable**, **risk**, **OMS**, **paper/backtest**.
3. Vận hành dài hạn: token OTP, alerts, metrics, reconcile, remote kill.

**Không** phải nền tảng backtest đa sàn; tập trung **DNSE index futures** (`VN30F1M`, …).

---

## 2. Kiến trúc nhanh

```text
dnse_auto_bot/
  sdk/           # DNSEClientV2, order_utils, DerivativeTrading  (nâng cấp độc lập)
  engine/        # config, registry, bot, OMS, gates, position risk, paper, backtest
  strategies/    # @register("ema"), ema_with_bracket, hold, …
  configs/       # default.json | paper.json | live_conservative.json
  examples/      # CLI chạy bot
  tests/         # unit + live suite
```

Luồng chính:

`Config/env` → `DerivativeAutoBot` → gates → strategy → position risk → OMS/paper → DNSE

---

## 3. Cài đặt nhanh

```console
cd DNSELightSpeedV2API
pip install urllib3 websockets certifi python-dotenv msgpack
cp .env.example .env
# Điền api-key, secret-key, EMAIL_* nếu cần OTP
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
| `paper` | Mô phỏng fill (PaperBroker), không đặt lệnh DNSE |
| `smoke` | Đặt LO sàn/trần rồi cancel/flatten — tập OTP/API |
| `live` | Place/close theo tín hiệu + risk/OMS |
| `forever` | `run_forever()` (WS + eval + reconcile + token) |

---

## 5. Config JSON

File mẫu:

- [`dnse_auto_bot/configs/default.json`](dnse_auto_bot/configs/default.json)
- [`dnse_auto_bot/configs/paper.json`](dnse_auto_bot/configs/paper.json)
- [`dnse_auto_bot/configs/live_conservative.json`](dnse_auto_bot/configs/live_conservative.json)

Chọn file:

```env
BOT_CONFIG=dnse_auto_bot/configs/live_conservative.json
```

Các trường quan trọng:

| Trường | Mô tả |
|--------|-------|
| `mode` | paper / live / smoke |
| `symbols[]` | `symbol`, `resolution`, `enabled`, `strategy`, `max_qty`, `max_loss_points`, `weight` |
| `strategy.name` | Tên registry (`ema`, `ema_with_bracket`, `hold`, …) |
| `strategy.params` | Tham số factory |
| `risk_profile` | conservative / balanced / aggressive / fixed_qty / custom |
| `risk_overrides` | Ghi đè SL/TP hold time, kill PnL, … |
| `require_session` | Chặn khi phiên không trade được |
| `symbol_allowlist` | Chỉ cho phép các mã trong list |
| `max_places_per_hour` | Rate limit OMS |
| `order_timeout_sec` / `chase_ticks` | Timeout + chase giá |
| `event_driven_bars` | Đánh giá sớm khi nhận nến đóng (WS) |
| `flatten_on_kill` | Đóng vị thế khi kill/remote kill |
| `min_strategy_bars` | Warmup trước khi cho entry |
| `alerts.cooldown_seconds` | Chống spam Telegram/Discord |

Env ghi đè JSON khi set — xem bảng đầy đủ trong [README.vi.md — Biến môi trường](README.vi.md#biến-môi-trường).

---

## 6. Risk, gates, OMS, remote kill

### Portfolio risk

Profile có sẵn trong `dnse_auto_bot/risk.py`: daily loss %, drawdown, max open positions, spread gate, `require_affordable`.

### Position risk (SL/TP)

Engine [`position_risk.py`](dnse_auto_bot/engine/position_risk.py) theo dõi bracket theo symbol:

- `stop_loss` / `take_profit` từ `TradeSignal`
- Trailing / `max_hold_seconds` / `max_loss_per_trade_points`

Strategy `ema_with_bracket` tự gắn SL/TP theo điểm chỉ số.

### Market gates

Trước khi evaluate strategy: allowlist, tradable, session, stale quote (`BOT_MAX_QUOTE_AGE_MS`).

### OMS

Mỗi lệnh live/smoke đi qua state machine: Intent → Submitted → Ack → Filled/Rejected/Timeout.  
Journal: `runtime/oms_intents.jsonl`.

### Remote kill

Tạo file:

```text
dnse_auto_bot/runtime/KILL
```

hoặc set `BOT_KILL=1`. Bot sẽ pause entries và (nếu bật) flatten.

---

## 7. Tạo và đăng ký strategy

### Contract

Strategy phải implement:

```python
from dnse_auto_bot.strategy import Strategy, StrategyContext, TradeSignal, ACTION_BUY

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
```

`TradeSignal.action`: `BUY` / `SELL` / `HOLD` / `CLOSE` / `CLOSE_LONG` / `CLOSE_SHORT`  
→ side DNSE: `NB` / `NS`.

### Đăng ký

Trong `dnse_auto_bot/strategies/` (hoặc import sớm khi bot start):

```python
from dnse_auto_bot.engine.registry import register
from dnse_auto_bot.strategy import HoldStrategy

@register("my_strategy")
def build_my(**params):
    return MyStrategy(**params)  # hoặc HoldStrategy()
```

Dùng trong config:

```json
"strategy": { "name": "my_strategy", "params": {} }
```

hoặc env: `BOT_STRATEGY=my_strategy`.

### Per-symbol strategy

```json
"symbols": [
  {
    "symbol": "VN30F1M",
    "resolution": "5",
    "strategy": "ema_with_bracket",
    "strategy_params": { "sl_points": 4, "tp_points": 7 },
    "max_qty": 1,
    "weight": 1.0
  }
]
```

`weight <= 0` → bỏ qua entry (allocator tối giản).

---

## 8. Paper & backtest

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

Paper mode dùng cùng `Strategy.evaluate` + position risk; có slippage/fee/qmax giả lập.

---

## 9. Live checklist (trước khi chạy tiền thật)

1. Paper forever vài phiên, xem `runtime/events.jsonl` + `journal.csv`.
2. Dùng `configs/live_conservative.json` (qty=1, require_affordable, allowlist).
3. Đủ ký quỹ (`qmaxBuy/Sell >= 1`) — tài khoản thiếu margin sẽ Reject.
4. OTP: IMAP trong `.env` hoặc `TRADING_TOKEN=...`.
5. Biết cách remote kill (`runtime/KILL`).
6. Chạy suite:

```console
python -m unittest discover -s dnse_auto_bot/tests -v
python dnse_auto_bot/tests/run_live_suite.py
```

Kết quả live suite: `dnse_auto_bot/examples/live_suite_results.json`.

**An toàn suite:** Tier B chỉ place LO xa khi `qmax>=1` hoặc `FORCE_DERIV_ORDER=1`; mặc định không cố fill vị thế.

---

## 10. Runtime artifacts

Trong `dnse_auto_bot/runtime/` (hoặc `runtime_dir` config):

| File | Nội dung |
|------|----------|
| `events.jsonl` | Sự kiện cấu trúc |
| `journal.csv` | Place/close/paper fills |
| `state.json` | Pause, bar time, brackets, budget |
| `health.json` | Heartbeat + metrics snapshot |
| `oms_intents.jsonl` | Audit OMS |
| `metrics.prom` | Prometheus textfile |
| `bot.lock` | Single instance |
| `KILL` | Remote kill switch |

---

## 11. Troubleshooting nhanh

| Hiện tượng | Gợi ý |
|------------|--------|
| `STOCK_PRICE_UNDEFINED` | Đặt lệnh phải dùng **mã hợp đồng** — dùng `DerivativeTrading`, không raw `VN30F1M` trên `post_order` |
| `PURCHASING_POWER_NOT_ENOUGH` | Thiếu ký quỹ / `qmax=0` |
| `INVALID_TRADING_TOKEN` | Token hết hạn — TokenManager refresh OTP |
| `waiting_new_bar` | Closed-bar gate — đợi nến mới hoặc xóa `last_bar_time` trong state |
| `gate_block` | Session/allowlist/tradable — xem `health.json` |
| Bot không start | Xóa `bot.lock` nếu process cũ chết bất thường |

---

## 12. Facade SDK nhanh (không cần bot)

```python
from dnse_auto_bot import DerivativeTrading

trader = DerivativeTrading(default_symbol="VN30F1M")
print(trader.resolve("VN30F1M"))
trader.ensure_trading_token()
snap = trader.snapshot()
# trader.buy(price=snap["quote"]["ask"], quantity=1)
```

---

## 14. Ví dụ đầy đủ SMC (Smart Money Concepts)

Xem script hướng dẫn end-to-end:

- [`dnse_auto_bot/examples/smc_full_bot_example.py`](dnse_auto_bot/examples/smc_full_bot_example.py)
- Strategy: [`dnse_auto_bot/strategies/smc_lq_ob.py`](dnse_auto_bot/strategies/smc_lq_ob.py) (`smc_lq_ob`)
- Config: `configs/smc_paper.json`, `configs/smc_live.json`

```console
python dnse_auto_bot/examples/smc_full_bot_example.py verify
python dnse_auto_bot/examples/smc_full_bot_example.py paper
python dnse_auto_bot/examples/smc_full_bot_example.py forever
```

Logic: Liquidity Sweep → Order Block retest → SL/TP (port từ atk-bot `live_trade` / SMC LQ→OB), gắn vào toàn bộ engine dnse_auto_bot.

1. Profile live: `configs/live_conservative.json`
2. Strategy mẫu: `strategies/__init__.py` (`EmaBracketStrategy`)
3. Engine: `engine/bot.py`, `engine/oms.py`, `engine/position_risk.py`
4. Live suite: `tests/run_live_suite.py`
