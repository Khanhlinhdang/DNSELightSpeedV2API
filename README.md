# DNSE OpenAPI Python SDK

> English · [Tiếng Việt](README.vi.md) · [Tutorial dnse_auto_bot](dnse_auto_bot_tutorial.md)

Official Python SDK for integrating with DNSE OpenAPI — REST trading, market data, broker APIs, WebSocket realtime, and derivative auto-trading helpers.

## Table of Contents

- [Overview](#overview)
- [Project layout](#project-layout)
- [Quick start](#quick-start)
- [DNSEClientV2](#dnseclientv2)
- [Stock order flow](#stock-order-flow)
- [DerivativeTrading](#derivativetrading)
- [DNSEClientV2 method catalog](#dnseclientv2-method-catalog)
- [WebSocket](#websocket)
- [Examples](#examples)
- [Price & precision notes](#price--precision-notes)
- [Installation](#installation)
- [Low-level SDK usage](#low-level-sdk-usage)
- [Dry run](#dry-run)
- [Full API docs](#full-api-docs)

---

## Overview

DNSE OpenAPI is an API-first trading platform for brokerage, trading, margin, and market data.

This repository provides:

| Layer | Module | Role |
|-------|--------|------|
| Low-level REST | `dnse.api.DNSEClient` | Signed HTTP calls |
| Low-level WS | `dnse.websocket.TradingClient` | Realtime channels |
| High-level facade | `dnse_auto_bot.sdk.DNSEClientV2` | **Recommended** — REST + WS + stock/derivative helpers |
| Order precision | `dnse_auto_bot.sdk.order_utils` | Tick/lot, IMAP OTP, stock & derivative limits |
| Engine | `dnse_auto_bot.engine` | Config, strategy registry, multi-symbol bot, paper/backtest, alerts/metrics |
| Derivative bot package | `dnse_auto_bot` | Public re-exports of SDK + engine |

---

## Project layout

```text
dnse/                         # Official DNSE SDK (api + websocket)
dnse_auto_bot/
  sdk/                        # DNSEClientV2, order_utils, DerivativeTrading (upgrade independently)
  engine/                     # config, registry, bot, execution, paper, backtest, alerts, metrics, tokens
  strategies/                 # @register strategy factories (ema, hold, …)
  configs/default.json        # Versioned bot config
  tests/                      # Unit tests (paper/backtest parity, registry, config)
  strategy.py / risk.py       # Strategy contract + portfolio risk
  examples/                   # Runnable bot CLIs
dnse-documents-api.md         # Live-verified API reference
examples/                     # Stock / V2 suite scripts
trading-api/ …                # Raw REST / WS samples
```

---

## Quick start

### 1. `.env`

Copy the shared template (no secrets) then fill your keys:

```console
cp .env.example .env
```

Minimal required keys:

```env
api-key=YOUR_API_KEY
secret-key=YOUR_API_SECRET

# Optional — required for auto OTP / place order
EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=your_gmail_app_password
IMAP_HOST=imap.gmail.com
```

Bot defaults (paper mode, EMA, VN30F1M, …) are also listed in `.env.example`.  
Full reference: [Environment variables](#environment-variables).  
**Never commit `.env`** (gitignored). Commit / share `.env.example` only.

### 2. Dependencies

```console
pip install urllib3 websockets certifi python-dotenv msgpack
```

### 3. First call

```python
from dnse_auto_bot import DNSEClientV2

client = DNSEClientV2()  # reads .env
status, accounts = client.get_accounts()
status, quote = client.get_latest_quote("HPG", board_id="G1")
print(status, accounts, quote)
```

### 4. Derivative bot facade

```python
from dnse_auto_bot import DerivativeTrading

trader = DerivativeTrading(default_symbol="VN30F1M")
print(trader.resolve("VN30F1M"))
# → contract=41I1G8000, trading=VN30F1M

trader.ensure_trading_token()
snap = trader.snapshot()
# trader.buy(price=snap["quote"]["ask"], quantity=1)
```

---

## Environment variables

Template: [`.env.example`](.env.example) → copy to `.env` and fill secrets.  
Engine JSON (`dnse_auto_bot/configs/default.json`) is the base; **any set env var below overrides** that config when `load_config(apply_env=True)`.

### DNSE API credentials

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `api-key` | **Yes** | — | DNSE OpenAPI key. Aliases: `API_KEY`, `DNSE_API_KEY` |
| `secret-key` | **Yes** | — | DNSE OpenAPI secret. Aliases: `SECRET_KEY`, `DNSE_API_SECRET`, `api-secret` |

### Email OTP / IMAP (trading token)

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `EMAIL_ADDRESS` | For auto OTP | — | Mailbox that receives DNSE OTP. Alias: `IMAP_USER` |
| `EMAIL_PASSWORD` | For auto OTP | — | IMAP password / Gmail **App Password**. Aliases: `EMAIL_APP_PASSWORD`, `IMAP_PASSWORD` |
| `IMAP_HOST` | No | `imap.gmail.com` | IMAP server host |
| `IMAP_PORT` | No | `993` | IMAP SSL port |
| `TEST_SEND_EMAIL_OTP` | No | — | `1` = feature-test suites may call `send_email_otp` |
| `TRADING_TOKEN` | No | — | Reuse an existing trading token (skip OTP until it expires / is rejected) |
| `TRADING_OTP` / `DNSE_OTP` | No | — | Paste OTP manually instead of reading IMAP |
| `SKIP_TOKEN` | No | `0` | `1` = bot setup skips `ensure_trading_token` / OTP (paper/dev) |

### Derivative auto-bot

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `BOT_CONFIG` | No | `dnse_auto_bot/configs/default.json` | Path to engine JSON config |
| `BOT_MODE` | No | from JSON (`paper`) | `paper` \| `live` \| `smoke` \| `forever` (`forever` → live + `run_forever`) |
| `DERIV_SYMBOL` | No | from JSON | Futures `symbolType` (e.g. `VN30F1M`). Replaces config `symbols` with one symbol |
| `BOT_STRATEGY` | No | `ema` | Registry name: `ema`, `hold`, or custom `@register(...)` |
| `EMA_FAST` | No | `9` | Fast EMA period (when strategy is EMA) |
| `EMA_SLOW` | No | `21` | Slow EMA period |
| `OHLC_RESOLUTION` | No | `5` | Bar size (minutes as string: `1`, `5`, `15`, …) applied to all symbols |
| `OHLC_LOOKBACK_DAYS` | No | `5` | OHLC history window for strategy context |
| `BOT_RISK_PROFILE` | No | `balanced` | `conservative` \| `balanced` \| `aggressive` \| `fixed_qty` \| `custom` |
| `BOT_QTY` | No | profile default | Default order quantity (CLI / risk override) |
| `BOT_MAX_QTY` | No | profile default | Max quantity per order |
| `BOT_REQUIRE_AFFORDABLE` | No | `1` | `0` = allow place even when `qmax=0` (**unsafe**) |
| `BOT_POLL_SECONDS` | No | `60` | Seconds between evaluate loops |
| `BOT_MAX_LOOPS` | No | `1` | Sync `bot.run()` loop count (`run_forever` ignores this) |
| `BOT_ENABLE_WS` | No | `1` | `0` = REST-only (no WebSocket) |
| `BOT_WS_MAX_RETRIES` | No | `0` | WS reconnect attempts; `0` = unlimited |
| `BOT_INSTANCE_LOCK` | No | `1` | `0` = disable `runtime/bot.lock` single-instance guard |
| `BOT_EXECUTION_WORKERS` | No | `1` | Async execution pipeline workers (`run_forever`) |
| `BOT_AGGRESSIVE_TICKS` | No | `0` | Tick offset when building aggressive LO price |
| `BOT_PASSIVE` | No | `0` | `1` = use bid/ask passive price instead of aggressive |
| `BOT_PAPER_SLIPPAGE_TICKS` | No | `0` | Simulated slippage (ticks) in paper mode |

### Alerts

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `ALERTS_ENABLED` | No | `1` | `0` = log only, no Telegram/Discord posts |
| `ALERTS_MIN_LEVEL` | No | `warning` | Minimum level: `debug` \| `info` \| `warning` \| `error` \| `critical` |
| `TELEGRAM_BOT_TOKEN` | No | — | Telegram BotFather token |
| `TELEGRAM_CHAT_ID` | No | — | Destination chat / channel id |
| `DISCORD_WEBHOOK_URL` | No | — | Discord incoming webhook URL |

### Example scripts & low-level SDK

| Variable | Used by | Description |
|----------|---------|-------------|
| `SKIP_LIVE_ORDER` | `derivative_ema_strategy.py` | `1` = signal/account checks only (no OTP / no order) |
| `FORCE_DERIV_ORDER` | `derivative_ema_strategy.py` | `1` = still `post_order` when `qmax < 1` |
| `DERIV_QTY` | `derivative_ema_strategy.py` | Quantity for that example (default `1`) |
| `RUN_LIVE_ORDER_FLOW` | `examples/order_flow.py` | `1` = allow live stock order-flow path |
| `ORDER_SYMBOL` / `ORDER_SIDE` / `ORDER_PRICE` / `ORDER_QTY` | `examples/place_order_recommended.py` | Stock demo order params |
| `DEBUG` | `dnse.api` | `true` = verbose HTTP signing / debug |
| `DNSE_API_VERSION` | `dnse.api` | Override API version header |
| `DATE_HEADER` | `dnse.api` | Override date header name (default `Date`) |

### Recommended starter profiles

**Safe paper (no OTP, no WS):**

```env
BOT_MODE=paper
SKIP_TOKEN=1
BOT_ENABLE_WS=0
BOT_MAX_LOOPS=1
SKIP_LIVE_ORDER=1
```

**Live forever (needs margin + IMAP or TRADING_TOKEN):**

```env
BOT_MODE=forever
SKIP_TOKEN=0
BOT_ENABLE_WS=1
BOT_RISK_PROFILE=conservative
BOT_QTY=1
BOT_REQUIRE_AFFORDABLE=1
```

---

## DNSEClientV2

`DNSEClientV2` (`dnse_auto_bot.sdk.client`) is the **recommended high-level entry point**.

**Purpose**

- One class for REST + WebSocket
- Load `api-key` / `secret-key` from `.env`
- Auto-resolve `account_no` / `investor_id` from `get_accounts`
- Parse JSON; optionally raise `DNSEAPIError` when `raise_on_error=True`
- Stock order helpers (tick/lot/OTP) and derivative helpers

**Feature groups**

| Group | Capabilities |
|-------|----------------|
| Account | `get_accounts`, `default_account_no`, `investor_id`, `custody_code`, `get_balances` |
| Trading REST | loan packages, PPSE, orders, order detail/history, executions, positions, close price, corporate actions |
| Auth / token | `send_email_otp`, `create_trading_token`, `read_email_otp`, `obtain_trading_token` |
| Stock order flow | `get_order_limits`, `normalize_order_*`, `build_stock_order`, `place/modify/cancel_stock_order` |
| Derivative helpers | `list_derivative_instruments`, `resolve_derivative_instrument`, `get_derivative_order_limits`, `build/place_derivative_order` |
| Orders raw | `post_order`, `put_order`, `cancel_order`, `close_position` |
| Market data | instruments, secdef, latest/historical trade & quote, foreign, OHLC, working dates, trading session |
| Broker | `get_list_care_by` (broker role required) |
| WebSocket | full market + private channels (see [WebSocket](#websocket)) |

```python
from dnse_auto_bot import DNSEClientV2, DNSEAPIError

client = DNSEClientV2(raise_on_error=True)
try:
    client.get_order_detail(order_id="1")
except DNSEAPIError as e:
    print(e.status, e.code, e.body)
```

---

## Stock order flow

Helpers in `DNSEClientV2` + `dnse_auto_bot.order_utils` for HOSE equities.

| Method | Description |
|--------|-------------|
| `get_order_limits(symbol)` | Floor / ceiling / tick / lot from secdef |
| `normalize_order_price` | Display ↔ VND, align tick, clamp band |
| `normalize_order_quantity` | Align to lot (default 100) |
| `build_stock_order` | Build validated payload + PPSE warnings |
| `obtain_trading_token` | Send email OTP → IMAP read → trading token |
| `place_stock_order` | Full place pipeline |
| `modify_stock_order` / `cancel_stock_order` | Modify / cancel with error wrapping |

```python
client = DNSEClientV2()
result = client.place_stock_order(
    "HQC",
    side="NB",
    price=2.03,          # display or VND (auto)
    quantity=100,
    obtain_token=True,   # OTP via email
)
print(result["order_id"], result["warnings"])
```

**Price units (stocks)**

| Source | Unit | Example HPG |
|--------|------|-------------|
| Market data / secdef | Display (nghìn đồng) | `22.55` |
| Order / PPSE API | VND (đồng) | `22550` |

HOSE tick (VND): `<10k → 10`, `<50k → 50`, `≥50k → 100`. Lot G1: **100**.

---

## DerivativeTrading

`DerivativeTrading` (`dnse_auto_bot.sdk.trading`) is the **recommended facade for derivative auto-trading bots**.

### Why it exists

DNSE uses two symbol forms for futures:

| Use case | Symbol form | Example |
|----------|-------------|---------|
| Orders, PPSE, latest quote/trade, secdef | **Contract code** | `41I1G8000` |
| OHLC REST, loanPackages query, many WS OHLC | **symbolType** | `VN30F1M` |

With `DerivativeTrading`, you only pass `symbol="VN30F1M"` — the class resolves and routes the correct code automatically.

### Init

```python
from dnse_auto_bot import DerivativeTrading, RiskConfig

trader = DerivativeTrading(
    default_symbol="VN30F1M",
    risk=RiskConfig(
        max_quantity=1,
        default_quantity=1,
        require_affordable=True,  # block place if qmax < qty
        dry_run=False,
    ),
)
```

### Feature catalog

#### Symbol

| Method | Description |
|--------|-------------|
| `resolve(symbol)` | `VN30F1M` / `41I1G8000` → `ResolvedSymbol` (cached) |
| `contract_of(symbol)` | Exchange contract code |
| `trading_of(symbol)` | Friendly symbolType |
| `list_instruments(enrich_quotes=True)` | All FU/DVX futures + optional live quotes |

#### Auth

| Method | Description |
|--------|-------------|
| `ensure_trading_token(...)` | OTP email → trading token (or reuse `TRADING_TOKEN`) |
| `trading_token` | Get / set current token |

#### Market data

| Method | Description |
|--------|-------------|
| `get_limits(symbol)` | Floor / ceiling / tick `0.1` / lot `1` |
| `normalize_price(price, symbol)` | Align to derivative tick + band |
| `get_quote(symbol)` | BBO (`bid` / `ask`) |
| `get_trade(symbol)` | Last match |
| `get_last_price(symbol)` | Best available last price |
| `get_ohlc(symbol, resolution, lookback_days)` | Historical bars (`DERIVATIVE`) |
| `get_session()` | FIO trading session |
| `is_tradable(symbol)` | Halt / sanction check |

#### Risk / account

| Method | Description |
|--------|-------------|
| `get_balances()` | `remainSecure`, `usedSecure`, … |
| `get_loan_package_id(symbol)` | Cached derivative loan package |
| `get_ppse(symbol, price)` | `qmaxBuy` / `qmaxSell` |
| `can_afford(side, qty, symbol, price)` | Affordability check |
| `check_risk(side, qty, ...)` | Hard risk gate list |

#### Orders

| Method | Description |
|--------|-------------|
| `build_order(side, price, qty, symbol)` | Build payload (always uses contract code) |
| `place` / `buy` / `sell` | Place LO (NB/NS) |
| `modify(order_id, price=, quantity=)` | Replace order |
| `cancel(order_id)` | Cancel one order |
| `get_order` / `get_orders` | Detail / book |
| `wait_order(order_id, timeout=)` | Poll until terminal |
| `cancel_open_orders(symbol=)` | Cancel working orders |

#### Positions

| Method | Description |
|--------|-------------|
| `get_positions()` | All derivative positions |
| `get_position(symbol)` | Position for one symbol |
| `get_position_by_id(id)` | Detail by id |
| `close_position(id)` | Close by id |
| `flatten(symbol=)` | Close all (optionally filtered) |

#### Bot helpers

| Method | Description |
|--------|-------------|
| `snapshot(symbol)` | One-shot state: limits, quote, PPSE, session, positions, orders |
| `market_order_price(side, ...)` | Near-market LO suggestion |
| `passive_order_price(side, ...)` | Floor/ceiling (safe API smoke) |
| `events` | Internal event log |

#### WebSocket (auto-resolve symbols)

| Method | Description |
|--------|-------------|
| `ws_connect` / `ws_disconnect` | Lifecycle |
| `subscribe_quotes` / `subscribe_trades` | Contract symbols |
| `subscribe_ohlc` | symbolType (`VN30F1M`) |
| `subscribe_orders` / `subscribe_positions` | Private |
| `subscribe_order_event` / `subscribe_position_event` | Private events |

### Usage examples

```python
trader = DerivativeTrading(default_symbol="VN30F1M")
trader.ensure_trading_token()

# Place with friendly symbol only
trader.buy(price=1915.5, quantity=1, symbol="VN30F1M")
trader.sell(price=1916.0, quantity=1)  # uses default_symbol

# Manage
orders = trader.get_orders()
trader.modify(order_id, price=1915.7)
trader.cancel(order_id)
trader.flatten("VN30F1M")
```

### Listed futures (live sample)

| symbolType | Contract | Name |
|------------|----------|------|
| VN30F1M | 41I1G8000 | HĐTL VN30 1 tháng |
| VN30F2M | 41I1G9000 | HĐTL VN30 2 tháng |
| VN30F1Q | 41I1GC000 | HĐTL VN30 1 quý |
| VN30F2Q | 41I1H3000 | HĐTL VN30 2 quý |
| V100F1M | 41I2G8000 | HĐTL VN100 1 tháng |
| V100F2M | 41I2G9000 | HĐTL VN100 2 tháng |
| V100F1Q | 41I2GC000 | HĐTL VN100 1 quý |
| V100F2Q | 41I2H3000 | HĐTL VN100 2 quý |

**Derivative precision:** index points, tick **0.1**, lot **1**.  
Typical VN30 initial margin ≈ `price × 100_000 × initialRate` (~35M+ VND / contract).

---

## DNSEClientV2 method catalog

### Account & trading REST

| Method | Notes |
|--------|-------|
| `get_accounts` | Investor + sub-accounts |
| `get_balances` | Stock cash + derivative secure |
| `get_loan_packages(market_type, symbol)` | `STOCK` / `DERIVATIVE` |
| `get_ppse(...)` | Buying / selling power |
| `get_orders` / `get_order_detail` / `get_order_history` | Order book |
| `get_execution_detail` | Fills |
| `get_positions` / `get_position_by_id` | `STOCK` \| `DERIVATIVE` |
| `get_close_price` | Close / reference |
| `get_corporate_action_history` | Corporate actions |
| `send_email_otp` / `create_trading_token` | Trading auth |
| `post_order` / `put_order` / `cancel_order` | Raw order CRUD |
| `close_position` | **DERIVATIVE only** |

### Market data REST

| Method | Notes |
|--------|-------|
| `get_instruments` | Filter by symbol / market / group / index |
| `get_security_definition` | Band, halt flags |
| `get_latest_trade` / `get_latest_quote` | Latest tick / BBO |
| `get_trades` / `get_quotes` / `get_foreign_trading` | History (limit time range) |
| `get_ohlc(bar_type, query)` | `STOCK` / `DERIVATIVE` |
| `get_working_dates` | Calendar |
| `get_lastest_session` / `get_trading_session` | Session (alias) |
| `get_list_care_by` | Broker-only |

### Stock helpers

| Method | Notes |
|--------|-------|
| `get_order_limits` | From secdef |
| `normalize_order_price` / `normalize_order_quantity` | Precision |
| `build_stock_order` | Payload + PPSE |
| `read_email_otp` / `obtain_trading_token` | IMAP OTP |
| `place_stock_order` / `modify_stock_order` / `cancel_stock_order` | Full flow |

### Derivative helpers (on V2)

| Method | Notes |
|--------|-------|
| `list_derivative_instruments` | FU / DVX list |
| `resolve_derivative_instrument` | Map symbolType ↔ contract |
| `get_derivative_order_limits` | Points / tick 0.1 / lot 1 |
| `build_derivative_order` / `place_derivative_order` | Prefer contract code in payload |

For bots, prefer **`DerivativeTrading`** over calling these helpers directly.

---

## WebSocket

Connect once, then subscribe:

```python
import asyncio
from dnse_auto_bot import DNSEClientV2

async def main():
    client = DNSEClientV2()
    await client.ws_connect()
    await client.subscribe_quotes(["HPG"], on_quote=print, board_id="G1")
    await client.subscribe_trades(["HPG"], on_trade=print)
    await asyncio.sleep(10)
    await client.ws_disconnect()

asyncio.run(main())
```

### Market channels

| Method | Channel purpose |
|--------|-----------------|
| `subscribe_trades` | Tick |
| `subscribe_trade_extra` | Tick + aggregates |
| `subscribe_quotes` | BBO / top price |
| `subscribe_ohlc` | Forming candle |
| `subscribe_ohlc_closed` | Closed candle |
| `subscribe_sec_def` | Security definition |
| `subscribe_expected_price` | ATO / ATC expected |
| `subscribe_foreign_trading` | Foreign flow |
| `subscribe_market_index` | Index |
| `subscribe_estimated_market_index` | Estimated index |
| `subscribe_session` | Session events |

### Private channels

| Method | Purpose |
|--------|---------|
| `subscribe_order_event` | Order updates |
| `subscribe_position_event` | Position updates |
| `subscribe_orders` / `subscribe_positions` / `subscribe_account` | Snapshots / streams |
| `subscribe_broker_order_event` / `subscribe_broker_position_event` | Broker role |

Also: `on(event, handler)`, `queue(event)`, `unsubscribe(channel, symbols)`, `ws_is_healthy()`.

Derivative WS via facade:

```python
trader = DerivativeTrading(default_symbol="VN30F1M")
await trader.ws_connect()
await trader.subscribe_quotes()   # → 41I1G8000
await trader.subscribe_ohlc()     # → VN30F1M
```

---

## Examples

Run from repo root (with `.env` configured):

```console
# Full V2 regression
python examples/test_all_dnse_client_v2.py

# Basics
python examples/basic_usage.py
python examples/order_flow.py
python examples/place_order_recommended.py
python examples/trading_flow_live_test.py

# Derivatives
python dnse_auto_bot/examples/derivative_ema_strategy.py
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
python dnse_auto_bot/examples/derivative_auto_trade_bot.py live
python dnse_auto_bot/examples/derivative_auto_trade_bot.py forever
```

| File | Description |
|------|-------------|
| `examples/test_all_dnse_client_v2.py` | Live test all V2 REST + WS methods |
| `examples/basic_usage.py` | Short REST + WS demo |
| `examples/order_flow.py` | Stock tick/lot precision |
| `examples/place_order_recommended.py` | OTP → token → stock order |
| `examples/trading_flow_live_test.py` | Place/modify/cancel + error matrix |
| `dnse_auto_bot/examples/derivative_ema_strategy.py` | EMA pipeline on derivatives |
| `dnse_auto_bot/examples/derivative_auto_trade_bot.py` | Professional bot (`paper` / `live` / `smoke` / `forever`) |

### Bot modes (`dnse_auto_bot/examples/derivative_auto_trade_bot.py`)

| Mode | Behavior |
|------|----------|
| `paper` | OHLC + strategy signal + risk gates — **no orders** |
| `smoke` | Far LO (floor/ceiling) to exercise OTP/place/detail |
| `live` | Place/close on strategy signals when risk allows |
| `forever` | Long-running asyncio loop + WS keepalive/reconnect |

```console
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
python dnse_auto_bot/examples/derivative_auto_trade_bot.py live
python dnse_auto_bot/examples/derivative_auto_trade_bot.py forever
```

Env knobs: see [Environment variables](#environment-variables) (or `.env.example`).
Common: `BOT_MODE`, `DERIV_SYMBOL`, `BOT_STRATEGY`, `BOT_RISK_PROFILE`, `SKIP_TOKEN`, `BOT_ENABLE_WS`.

### Pluggable strategy + portfolio risk

| Module | Role |
|--------|------|
| `dnse_auto_bot/strategy.py` | `Strategy` ABC, `TradeSignal` (BUY/SELL/HOLD/CLOSE* → NB/NS), `EmaStrategy`, `HoldStrategy` |
| `dnse_auto_bot/strategies/` | Registry factories (`@register("ema")`, …) — swap via config |
| `dnse_auto_bot/risk.py` | Profiles `conservative\|balanced\|aggressive\|fixed_qty\|custom` + kill-switch / sizing |
| `dnse_auto_bot/runtime_helpers.py` | Event JSONL, CSV journal, state store, health.json, instance lock |
| `dnse_auto_bot/engine/bot.py` | Multi-symbol `DerivativeAutoBot` + execution pipeline |
| `dnse_auto_bot/sdk/trading.py` | `DerivativeTrading` facade (`symbol="VN30F1M"` → contract auto) |
| `dnse_auto_bot/configs/default.json` | Versioned engine config (mode, symbols, strategy, alerts) |

Config + registry (easy strategy swap):

```python
from dnse_auto_bot import DerivativeAutoBot, load_config, register
from dnse_auto_bot.strategy import Strategy, StrategyContext, TradeSignal, ACTION_BUY

@register("my_strategy")
def build_my(**params):
    class MyStrategy(Strategy):
        name = "my_strategy"
        def evaluate(self, ctx: StrategyContext) -> TradeSignal:
            if ctx.last_price and ctx.last_price > 0:
                return TradeSignal(ACTION_BUY, reason="demo", quantity=1)
            return TradeSignal.hold("no_price")
    return MyStrategy()

cfg = load_config(overrides={
    "mode": "paper",
    "symbols": [{"symbol": "VN30F1M", "resolution": "5"}],
    "strategy": {"name": "my_strategy", "params": {}},
    "risk_profile": "conservative",
})
DerivativeAutoBot(cfg).run()
```

Paper / backtest parity:

```python
from dnse_auto_bot import create_strategy, run_backtest

result = run_backtest(
    create_strategy("ema", {"fast": 9, "slow": 21}),
    symbol="VN30F1M",
    contract="41I1G8000",
    ohlc=ohlc_dict,  # keys t/o/h/l/c/v
)
```

Ops: Telegram/Discord alerts (`TELEGRAM_*` / `DISCORD_WEBHOOK_URL`), live metrics in `health.json`, trading-token refresh via `TokenManager`.

### WebSocket longevity (DNSE rules)

DNSE docs: symbols **uppercase**; WS max **8 hours**; server PING ~**3 min**, client must PONG within **1 min**; client may send PONG proactively.

Implemented in `dnse.websocket.TradingClient`:

- Proactive application `{"action":"pong"}` every ~90s
- Respond to server `ping` with `pong`
- Soft-rotate session before 8h (`max_session_seconds=7h`)
- `max_retries <= 0` → unlimited reconnect + re-auth + re-subscribe
- Symbols forced uppercase on subscribe
- Bot watchdog restarts unhealthy sockets

Runtime artifacts: `dnse_auto_bot/runtime/{events.jsonl,journal.csv,state.json,health.json,bot.lock}`.

### Raw sample folders

| Folder | Contents |
|--------|----------|
| `trading-api/` | accounts, balances, PPSE, orders, OTP, post/put/cancel, positions, … |
| `marketdata-api/` | instruments, secdef, trades, quotes, OHLC, sessions, … |
| `websocket-marketdata/` | trade, quote, ohlc, index, foreign, session, … |
| `websocket-trading/` | order/position (incl. broker) |
| `broker-api/` | care-by list (broker role) |

---

## Price & precision notes

### Stocks

- Market data: **display** (`22.55`)
- Orders / PPSE: **VND** (`22550`)
- Always use `normalize_order_price` / `place_stock_order`

### Derivatives

- Prices: **index points** (e.g. `1915.5`)
- Tick **0.1**, lot **1**
- Prefer `DerivativeTrading` so `VN30F1M` auto-maps to `41I1G8000` for orders
- Using `VN30F1M` directly in `post_order` can return `STOCK_PRICE_UNDEFINED`
- Insufficient margin → order accepted then `Rejected` / `PURCHASING_POWER_NOT_ENOUGH`

### Common errors (live)

| Code | Meaning |
|------|---------|
| `INVALID_TRADING_TOKEN` | Missing / bad token |
| `INVALID_OTP` / `OA-301` | Bad or expired OTP |
| `QMAX_EXCEED` / `PURCHASING_POWER_NOT_ENOUGH` | Not enough buying power |
| `CAN_NOT_PLACE_ORDER_ON_HALTED_SYMBOL` | Symbol halted |
| `EDIT_ORDER_INVALID_SESSION` | Modify outside continuous session |
| `UNSUPPORTED_MARKET_TYPE` | `close_position` on STOCK |
| `BROKER-API-004` | Broker API without broker role |
| `STOCK_PRICE_UNDEFINED` | Wrong derivative symbol form on order |

---

## Installation

#### Requirements

- Python 3.8+

#### Install from PyPI (published package)

```console
pip install openapi-sdk
pip install --upgrade openapi-sdk
```

#### Local workspace

```console
pip install urllib3 websockets certifi python-dotenv msgpack
```

Use this repo’s `dnse_auto_bot/` on `PYTHONPATH` (or run from repo root).

---

## Low-level SDK usage

Create a raw `DNSEClient` if you do not need V2 helpers:

```python
from dnse import DNSEClient

client = DNSEClient(
    api_key="your_api_key",
    api_secret="your_api_secret",
    base_url="https://openapi.dnse.com.vn",
    api_version="2026-05-07",
)

status, body = client.get_accounts(dry_run=False)
print(status, body)
```

The SDK sends the API version in the `version` header. If `api_version` is omitted, it defaults to the package default; it can also be set with `DNSE_API_VERSION`.

### Trading API samples (`trading-api/`)

| Script | Description |
|--------|-------------|
| `get_accounts.py` | Sub-accounts under the API key |
| `get_balances.py` | Asset balances |
| `get_loan_packages.py` | Loan packages (needed to place) |
| `get_ppse.py` | Buying / selling power |
| `get_orders.py` | Intraday order book |
| `get_order_detail.py` | Order by id |
| `get_order_history.py` | Historical orders |
| `get_corporate_action_history.py` | Corporate actions |
| `get_execution_detail.py` | Executions |
| `get_positions.py` | Positions |
| `get_position_by_id.py` | Position by id |
| `close_position.py` | Close position (derivative) |
| `send_email_otp.py` | Request email OTP |
| `create_trading_token.py` | Create trading token |
| `post_order.py` | Place order |
| `cancel_order.py` | Cancel order |
| `put_order.py` | Modify order |

### Market data samples (`marketdata-api/`)

| Script | Description |
|--------|-------------|
| `get_security_definition.py` | Secdef / bands |
| `get_instruments.py` | Instrument list |
| `get_trades.py` | Historical trades |
| `get_latest_trade.py` | Latest trade |
| `get_quotes.py` / `get_latest_quote.py` | Quotes |
| `get_ohlc.py` | OHLC history |
| `get_close_price.py` | Close price |
| `get_working_dates.py` | Working dates |
| `get_trading_session.py` / `get_lastest_session.py` | Session |
| `get_foreign_trading.py` | Foreign trading |

### WebSocket market samples

| Script | Description |
|--------|-------------|
| `sec_def.py` | Security definition stream |
| `quote.py` | BBO |
| `trade.py` | Ticks |
| `trade_extra.py` | Ticks + aggregates |
| `ohlc.py` / `ohlc_closed.py` | Candles |
| `expected_price.py` | ATO/ATC expected |
| `foreign_investor.py` | Foreign flow |
| `market_index.py` / `estimated_market_index.py` | Index |
| `session.py` | Session events |

---

## Dry run

Set `dry_run=True` on REST methods to preview the signed request without sending it:

```python
client.get_accounts(dry_run=True)
```

---

## Full API docs

See **[dnse-documents-api.md](dnse-documents-api.md)** for:

- Live-verified request/response samples
- Error codes observed in production tests
- Stock recommended order flow (section 9)
- Derivative notes (sections 10b / 10c — `DerivativeTrading`)

Verified against live account (`derivativeAccount: ACTIVE`) on **2026-08-04**.
