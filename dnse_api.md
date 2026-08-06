# DNSEClientV2 API reference

High-level facade over the official DNSE OpenAPI SDK (`dnse_sdk.dnse`).  
Source: [`dnse_auto_bot/sdk/client.py`](dnse_auto_bot/sdk/client.py).  
Vietnamese: [`dnse_api.vi.md`](dnse_api.vi.md).

**Return shape (REST):** `(status_code: int, body)` — body is usually a `dict`/`list` (or `None` on `dry_run`).  
Pass `typed=True` on resource facades to get Pydantic models instead.

**Credentials:** `api-key` / `secret-key` from constructor or repo `.env`.

```python
from dnse_auto_bot import DNSEClientV2

client = DNSEClientV2(raise_on_error=False)
status, accounts = client.get_accounts()
```

---

## Feature map

| Area | What you get |
|------|----------------|
| Accounts | Investor profile, sub-accounts, balances (stock/derivative/bond/egg), loan packages, PPSE |
| Auth / token | Email OTP, IMAP OTP read, trading token store + auto-inject on mutations |
| Stock trading | Limits, tick/lot normalize, build/place/modify/cancel |
| Derivative trading | Instrument resolve (`VN30F1M`), limits, build/place, close position, TP/SL PnL configs |
| Orders / history | Paginated day book, detail, execution, history, corporate actions |
| Positions | List / by-id |
| Market data REST | Instruments, secdef, quote/trade, OHLC, expected price, foreign, sessions, working dates |
| Broker | Care-by list, broker order/position WS (broker accounts only) |
| WebSocket | Hardened client (unlimited reconnect, PONG keepalive, ~7h rotate) + market/private channels |
| DX extras | Resource namespaces (`client.accounts`…), opt-in typed models, metadata JSON sanitize, 429 retry, error taxonomy |

Transport is always **`dnse_sdk`**. Do not use the removed vendor `dnse_pydantic` package.

---

## Constructor & config

### `DNSEClientV2(...)`

| Arg | Default | Notes |
|-----|---------|--------|
| `api_key` / `api_secret` | from `.env` | Required |
| `base_url` | `https://openapi.dnse.com.vn` | REST |
| `ws_url` | `wss://ws-openapi.dnse.com.vn` | WS gateway |
| `api_version` | SDK default (`2026-07-23`) | Header `version` |
| `env_file` | repo `.env` | Optional path |
| `ws_encoding` | `json` | or `msgpack` |
| `parse_json` | `True` | Sanitize+parse string bodies |
| `raise_on_error` | `False` | Raise `DNSEAPIError` on HTTP ≥400 |
| `max_http_retries` | `3` | On HTTP 429 |

---

## Properties & token

| Member | Description |
|--------|-------------|
| `rest` | Underlying `dnse_sdk` `DNSEClient` |
| `ws` | `HardenedTradingClient` after `ws_connect`, else `None` |
| `ws_is_connected` / `ws_is_healthy` | Connection / heartbeat health |
| `accounts` / `orders` / `positions` / `market` / `registration` | Resource facades (see below) |
| `trading_token` | Current stored trading token |
| `last_rate_limit` | Last parsed `RateLimitInfo` (if any) |
| `set_trading_token(token)` | Store token for mutations |
| `clear_trading_token()` | Clear stored token |

Mutations (`post_order`, `put_order`, `cancel_order`, `close_position`, PnL POST) resolve token as: explicit arg → `set_trading_token` → env `TRADING_TOKEN`.

---

## Resource facades (opt-in `typed=True`)

### `client.accounts`
- `list(*, typed=False)` → `get_accounts` / `AccountsResponse`
- `balances(account_no=None, *, typed=False)` → `AccountBalanceResponse`
- `loan_packages(..., *, typed=False)` → `LoanPackageResponse`
- `ppse(symbol, price, loan_package_id, ..., *, typed=False)` → `PpseResponse`

### `client.orders`
- `place(payload|PlaceOrderRequest, ..., *, typed=False)`
- `list(..., *, typed=False)` → `GetOrdersResponse`
- `get(order_id, ..., *, typed=False)` → `OrderItem`
- `update(order_id, payload|UpdateOrderRequest, ..., *, typed=False)`
- `cancel(order_id, ..., *, typed=False)`
- `history(..., *, typed=False)` → `OrderHistoryResponse`

### `client.positions`
- `list(..., *, typed=False)` → `PositionsResponse`
- `get(position_id, ...)` / `close(...)` / `get_tp_sl(...)` / `set_tp_sl(...)`

### `client.market`
- `security_definition` / `latest_quote` / `latest_trade` / `trades` / `quotes`
- `expected_price` / `ohlc` / `foreign_trading` / `working_dates` / `session`

### `client.registration`
- `send_otp()` / `verify_otp(otp, *, store_token=True)` — stores trading token when successful

---

## Account helpers

| Method | Description |
|--------|-------------|
| `get_accounts(dry_run=False)` | Investor + sub-accounts |
| `default_account_no(refresh=False)` | First `accounts[0].id` |
| `investor_id(refresh=False)` | From accounts cache |
| `custody_code(refresh=False)` | From accounts cache |
| `get_balances(account_no=None, dry_run=False)` | Cash / margin by product |
| `get_loan_packages(account_no=None, market_type="STOCK", symbol=None, dry_run=False)` | Margin packages |
| `get_ppse(account_no=None, market_type="STOCK", symbol, price, loan_package_id, dry_run=False)` | Pre-trade buying power |

---

## Auth / trading token

| Method | Description |
|--------|-------------|
| `send_email_otp(dry_run=False)` | Request email OTP |
| `create_trading_token(passcode, otp_type="email", dry_run=False)` | Exchange OTP for token |
| `read_email_otp(...)` | IMAP read 6-digit OTP (`EMAIL_ADDRESS` / `EMAIL_PASSWORD`) |
| `obtain_trading_token(...)` | Full flow: send → IMAP → create (+ optional `set_trading_token`) |

---

## Orders (raw + stock helpers)

| Method | Description |
|--------|-------------|
| `get_orders(..., page_index=0, page_size=50, ...)` | Intraday book (paginated) |
| `get_order_detail(order_id, ...)` | Single order |
| `get_execution_detail(order_id, ...)` | Fills for order |
| `get_order_history(..., from_date, to_date, ...)` | History `YYYY-MM-DD` |
| `get_corporate_action_history(...)` | Corporate actions |
| `post_order(payload, trading_token=None, market_type="STOCK", order_category="NORMAL", account_no=None, dry_run=False)` | Place (`POST /accounts/{accountNo}/orders`) |
| `put_order(order_id, payload, ...)` | Modify |
| `cancel_order(order_id, ...)` | Cancel |
| `get_order_limits(symbol, board_id="G1")` | Floor/ceil/tick/lot from secdef |
| `normalize_order_price` / `normalize_order_quantity` | HOSE precision |
| `build_stock_order(symbol, side, price, quantity, ...)` | Normalized stock payload |
| `place_stock_order(...)` | Build + token + `post_order` |
| `modify_stock_order(order_id, ...)` | Normalize + `put_order` |
| `cancel_stock_order(order_id, ...)` | Cancel with clear errors |

---

## Positions & PnL (TP/SL)

| Method | Description |
|--------|-------------|
| `get_positions(account_no=None, market_type="STOCK", dry_run=False)` | Open positions |
| `get_position_by_id(position_id, market_type="STOCK", dry_run=False)` | One position |
| `get_close_price(symbol, board_id=None, dry_run=False)` | Close / reference price |
| `close_position(position_id, trading_token=None, market_type="DERIVATIVE", dry_run=False)` | Close derivative deal |
| `get_pnl_configs_position` / `get_position_pnl_configs` | GET TP/SL configs |
| `post_pnl_configs_position` / `post_position_pnl_configs` | POST TP/SL configs |
| `set_tp_sl_position(position_id, ...)` | Set + optional GET verify |
| `build_pnl_config_body(...)` | Nested OpenAPI TP/SL body |
| `pnl_config_matches(expected, actual)` | Compare POST intent vs GET |

---

## Derivative helpers

| Method | Description |
|--------|-------------|
| `list_derivative_instruments(...)` | Listed FU / DVX contracts |
| `resolve_derivative_instrument(symbol)` | `VN30F1M` ↔ contract id |
| `get_derivative_order_limits(symbol, board_id="G1")` | Point price, tick 0.1, lot 1 |
| `build_derivative_order(...)` | Normalized derivative payload |
| `place_derivative_order(...)` | Build + token + `post_order(DERIVATIVE)` |

---

## Market data (REST)

| Method | Description |
|--------|-------------|
| `get_list_care_by(dry_run=False)` | Broker care-by accounts |
| `get_instruments(...)` | Instrument metadata |
| `list_stock_instruments(...)` | Paginated equities (`ST`) |
| `get_security_definition(symbol, board_id=None, dry_run=False)` | Listing / bands |
| `get_latest_trade` / `get_latest_quote` | Latest tick / BBO |
| `get_trades` / `get_quotes` | History (unix `from_date`/`to_date`) |
| `get_expected_price(...)` | ATO/ATC expected (changelog 2026-08-06) |
| `get_foreign_trading(...)` | Foreign flow history |
| `get_ohlc(bar_type, query=None, dry_run=False)` | Historical OHLC |
| `get_working_dates(dry_run=False)` | Exchange working days |
| `get_lastest_session` / `get_trading_session` | Current trading session |

---

## WebSocket

Requires `await client.ws_connect()` (or `async with DNSEClientV2()`).

| Method | Description |
|--------|-------------|
| `ws_connect(encoding=None, ...)` | Connect + HMAC auth (`HardenedTradingClient`) |
| `ws_disconnect()` | Close |
| `on(event, handler)` / `queue(event)` | Callbacks / asyncio queues |
| `unsubscribe(channel, symbols)` | Unsubscribe channel |

### Market channels

| Method | Channel / notes |
|--------|-----------------|
| `subscribe_trades(symbols, on_trade=None, board_id="G1", *, typed=False)` | `tick.{board}` → `StreamTrade` if typed |
| `subscribe_trade_extra(...)` | `tick_extra` |
| `subscribe_quotes(..., *, typed=False)` | `top_price` → `StreamQuote` |
| `subscribe_ohlc(..., resolution="1", *, typed=False)` | Forming bar → `StreamOhlc` |
| `subscribe_ohlc_closed(..., *, typed=False)` | Closed bar → `StreamOhlc` |
| `subscribe_sec_def(...)` | Security definition |
| `subscribe_expected_price(..., *, typed=False)` | ATO/ATC → `StreamExpectedPrice` |
| `subscribe_foreign_trading(...)` | Foreign |
| `subscribe_market_index(market_index, ...)` | e.g. `VNINDEX`, `VN30` |
| `subscribe_estimated_market_index(...)` | Estimated index |
| `subscribe_session(..., *, typed=False)` | Session state → `StreamSession` |

### Private / broker channels

| Method | Notes |
|--------|-------|
| `subscribe_order_event(market_type="STOCK", *, typed=False)` | Own orders → `StreamOrder` |
| `subscribe_position_event(..., *, typed=False)` | Own positions → `StreamPosition` |
| `subscribe_broker_order_event(investor_id=None, ...)` | Broker only |
| `subscribe_broker_position_event(...)` | Broker only |
| `subscribe_orders` / `subscribe_positions` / `subscribe_account` | Legacy channels (`typed=` supported) |

---

## Errors

From [`dnse_auto_bot/sdk/errors.py`](dnse_auto_bot/sdk/errors.py):

- `DNSEAPIError` — base
- `DNSEAuthError` — 401/403
- `DNSERateLimitError` — 429 (+ `retry_after`, `rate_limit_info`)
- `DNSESessionExpiredError` — invalid / expired trading token

`_call` retries HTTP 429 up to `max_http_retries`. String bodies are sanitized for broken `metadata` JSON before `json.loads`.

---

## Related modules (not DNSEClientV2, but used with it)

| Module | Role |
|--------|------|
| `dnse_auto_bot.sdk.trading.DerivativeTrading` | Domain layer on top of V2 |
| `dnse_auto_bot.sdk.order_utils` | Tick/lot, OTP helpers |
| `dnse_auto_bot.sdk.models` | Pydantic request/response + stream models |
| `dnse_auto_bot.sdk.hardened_ws.HardenedTradingClient` | Production WS hardening |
| `dnse_sdk.dnse` | Official transport (do not modify) |
