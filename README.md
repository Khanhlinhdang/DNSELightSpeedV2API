# DNSE OpenAPI Python SDK

Official Python SDK for integrating with DNSE OpenAPI.

## Table of Contents

- [Overview](#overview)
- [DNSEClientV2](#dnseclientv2)
- [Installation](#installation)
- [Usage](#usage)
- [Dry Run](#dry-run)
- [Examples](#examples)
- [Full API docs](#full-api-docs)

### Overview

DNSE OpenAPI is an API-first trading platform that enables developers to integrate brokerage, trading, margin, and market data services
into their own applications.

The DNSE Python SDK provides a lightweight client for securely interacting with DNSE OpenAPI REST endpoints. It handles request
signing, authentication, and communication details, allowing developers to focus on building trading systems, automation strategies,
and investment applications.

### DNSEClientV2

`DNSEClientV2` (`dnse_client.py`) is the **recommended high-level entry point** for this repository. It wraps the full surface of:

- `dnse.api.DNSEClient` — REST trading, market data, broker
- `dnse.websocket.TradingClient` — realtime market + private channels

**Purpose**

- One class for REST + WebSocket instead of wiring low-level clients manually
- Load `api-key` / `secret-key` from `.env`
- Auto-resolve `account_no` / `investor_id` from `get_accounts`
- Parse JSON responses and raise `DNSEAPIError` on HTTP 400/403/404/500 when `raise_on_error=True`
- Cover every public capability from `dnse/api` and `dnse/websocket` (including broker APIs; retail keys get documented permission errors)

**Quick start**

```python
from dnse_client import DNSEClientV2, DNSEAPIError

client = DNSEClientV2()  # reads .env
status, accounts = client.get_accounts()
status, quote = client.get_latest_quote("HPG", board_id="G1")

# Optional strict error mode
client = DNSEClientV2(raise_on_error=True)
try:
    client.get_order_detail(order_id="1")
except DNSEAPIError as e:
    print(e.status, e.code, e.body)
```

```python
import asyncio
from dnse_client import DNSEClientV2

async def main():
    client = DNSEClientV2()
    await client.ws_connect()
    await client.subscribe_quotes(["HPG"], on_quote=print, board_id="G1")
    await asyncio.sleep(10)
    await client.ws_disconnect()

asyncio.run(main())
```

**Feature groups**

| Group | Examples |
|-------|----------|
| Trading REST | accounts, balances, loan packages, PPSE, orders, positions, OTP, trading token, post/put/cancel order, close position |
| Order flow helpers | `normalize_order_price/quantity`, `build_stock_order`, `obtain_trading_token` (IMAP OTP), `place_stock_order` |
| Derivative helpers | `list_derivative_instruments`, `get_derivative_order_limits`, `build/place_derivative_order` |
| DerivativeTrading | Facade bot phái sinh: chỉ cần `symbol="VN30F1M"` (auto map contract) |
| Market data REST | instruments, secdef, latest trade/quote, historical trades/quotes/foreign, OHLC, working dates, trading session |
| Broker REST | `get_list_care_by` (broker role required) |
| WebSocket market | trade, trade_extra, quote, ohlc, ohlc_closed, sec_def, expected_price, foreign, market_index, estimated_market_index, session |
| WebSocket private | order_event, position_event, orders, positions, account; broker order/position (broker role) |

Live regression suite:

```console
python examples/test_all_dnse_client_v2.py
python examples/basic_usage.py
python examples/order_flow.py
python examples/place_order_recommended.py
python examples/trading_flow_live_test.py
python examples/derivative_ema_strategy.py
python examples/derivative_auto_trade_bot.py paper
```

> **Price unit note:** market data uses display price (HPG `22.55`); order/PPSE APIs use VND (`22550`). Always go through `normalize_order_price` / `build_stock_order` so tick & lot match the exchange.
>
> **Derivatives:** use `DerivativeTrading(default_symbol="VN30F1M")` — orders/PPSE/quotes auto-use contract `41I1G8000`; OHLC keeps `VN30F1M`. Tick `0.1`, lot `1`.
### Full API docs

See **[dnse-documents-api.md](dnse-documents-api.md)** for args, real sample outputs, error codes observed live, and usage notes for every `DNSEClientV2` method.

### Installation

#### Requirements

- Python 3.8+

#### Install from PyPI

```console
pip install openapi-sdk
```

Upgrade:

```console
pip install --upgrade openapi-sdk
```

### Usage

Create a `DNSEClient` instance with your API credentials:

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

The SDK sends the API version in the `version` header. If `api_version` is omitted, it defaults to `2026-01-01`; it can also be set
with the `DNSE_API_VERSION` environment variable.

### Dry Run

Set `dry_run=True` to preview the request without sending it to DNSE servers. No network call will be executed.

```python
client.get_accounts(dry_run=True)
```

### Examples

Run any example from the `sdk/python/examples` directory:

```
python sdk/python/api/get_accounts.py
```

#### Trading API

| Function                  | Description                                                                                                           |
|---------------------------|-----------------------------------------------------------------------------------------------------------------------|
| `get_accounts.py`         | Demonstrates how to retrieve all trading sub-accounts managed under the account corresponding to the API Key.         |
| `get_balances.py`         | Demonstrates how to retrieve asset balances of a trading sub-account.                                                 |
| `get_loan_packages.py`    | Demonstrates how to retrieve available loan package codes. It is necessary for placing an order.                      |
| `get_ppse.py`             | Demonstrates how to retrieve buying power and selling power before placing an order.                                  |
| `get_orders.py`           | Demonstrates how to retrieve intraday order book.                                                                     |
| `get_order_detail.py`     | Demonstrates how to retrieve detailed information of a specific order (by ID).                                        |
| `get_order_history.py`    | Demonstrates how to retrieve historical orders.                                                                       |
| `get_corporate_action_history.py` | Demonstrates how to retrieve corporate action history.                                                         |
| `get_execution_detail.py` | Demonstrates how to retrieve detailed execution information of an order.                                              |
| `get_positions.py`        | Demonstrates how to retrieve current holding positions.                                                               |
| `get_positions_by_id.py`  | Demonstrates how to retrieve detailed information of a specific position (by ID).                                     |
| `close_position.py`       | Demonstrates how to close an existing position (by ID).                                                               |
| `send_email_otp.py`       | Demonstrates how to request an OTP sent to your registered email. The OTP is required for generating a trading token. |
| `create_trading_token.py` | Demonstrates how to generate a Trading Token required for order placement.                                            |
| `post_order.py`           | Demonstrates how to submit a new trading order.                                                                       |
| `cancel_order.py`         | Demonstrates how to cancel an existing order.                                                                         |
| `replace_order.py`        | Demonstrates how to modify an existing order.                                                                         |

#### Market Data API

| Function                     | Description                                                                                |
|------------------------------|--------------------------------------------------------------------------------------------|
| `get_security_definition.py` | Demonstrates how to retrieve security definition and instrument details.                   |
| `get_instruments.py`         | Demonstrates how to retrieve the list of available trading instruments and their metadata. |
| `get_trades.py`              | Demonstrates how to retrieve historical trade data for a specific instrument.              |
| `get_latest_trade.py`        | Demonstrates how to retrieve the most recent trade for a specific instrument.              |
| `get_ohlc.py`                | Demonstrates how to retrieve OHLC (Open, High, Low, Close) data for a given time range.    |
| `get_close_price.py`         | Demonstrates how to retrieve the latest closing price of a specific instrument.            |
| `get_working_dates.py`       | Demonstrates how to retrieve trading working dates.                                        |

### WebSocket Market Data

| Function              | Description                                                                          |
|-----------------------|--------------------------------------------------------------------------------------|
| `sec_def.py`          | Demonstrates how to receive real-time security definition updates.                   |
| `quote.py`            | Demonstrates how to receive real-time best bid and ask prices.                       |
| `trade.py`            | Demonstrates how to receive real-time trade (tick) data.                             |
| `trade_extra.py`      | Demonstrates how to receive real-time trade data with additional aggregated metrics. |
| `ohlc.py`             | Demonstrates how to receive real-time OHLC data.                                     |
| `ohlc_closed.py`      | Demonstrates how to receive completed OHLC candle data.                              |
| `expected_price.py`   | Demonstrates how to receive expected price data during ATO and ATC sessions.         |
| `foreign_investor.py` | Demonstrates how to receive foreign investor trading data.                           |
| `market_index.py`     | Demonstrates how to receive market index data.                                       |
