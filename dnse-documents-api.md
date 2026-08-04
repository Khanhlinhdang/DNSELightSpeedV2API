# DNSEClientV2 API Documentation

Tài liệu này mô tả **thực tế** class `DNSEClientV2` (`dnse_auto_bot/sdk/client.py`) sau khi đối chiếu toàn bộ surface của `dnse/api` + `dnse/websocket` và chạy live với `.env` (`api-key` / `secret-key`).

Ngày xác minh: **2026-08-04** · Account test: `0003863448` · Investor: `1000602800`

Cập nhật gần đây (auto-bot): email OTP canonical, nested exchange TP/SL (`pnl-configs`), soft-fail orders/positions, `use_exchange_tp_sl`. Xem thêm [dnse_auto_bot_tutorial.md](dnse_auto_bot_tutorial.md).

---

## 1. Giới thiệu

### Mục đích

`DNSEClientV2` là facade thống nhất để:

- Gọi **REST Trading / Market Data / Broker** qua `dnse.api.DNSEClient`
- Subscribe **WebSocket realtime** qua `dnse.websocket.TradingClient`
- Tự đọc credentials từ `.env`
- Parse JSON response
- Bắt lỗi HTTP 400/403/404/500 bằng `DNSEAPIError` (khi `raise_on_error=True`)

### Inventory SDK gốc đã map vào V2

| Nguồn | Tính năng | Trong DNSEClientV2 |
|-------|-----------|--------------------|
| `dnse.api.DNSEClient` | `get_accounts`, balances, loan packages, ppse, orders, order detail/history, executions, positions, position by id, **pnl-configs (TP/SL)**, close price, corporate actions, send OTP, trading token, post/put/cancel order, close position | Có |
| `dnse.api.DNSEClient` | Market: instruments, secdef, trades/quotes/foreign, latest trade/quote, ohlc, working dates, lastest session, list care-by | Có (+ alias `get_trading_session`) |
| `dnse.websocket.TradingClient` | trades, trade_extra, quotes, ohlc, ohlc_closed, sec_def, expected_price, foreign, market_index, estimated_market_index, session | Có |
| `dnse.websocket.TradingClient` | order_event, position_event, broker_order, broker_position, orders, positions, account, unsubscribe, on, queue | Có |

### Kết quả live (tóm tắt)

- REST đọc market/trading: **HTTP 200**
- `send_email_otp` live: **HTTP 200** `OA-000`
- Mutation không có trading-token hợp lệ: trả đúng contract lỗi (`INVALID_TRADING_TOKEN`, …)
- WS market + private (order/position/account): **subscribe + auth OK**
- Broker-only (`get_list_care_by`, broker WS): **lỗi quyền** với API key NĐT thường — hàm vẫn có trong V2, bắt lỗi rõ

Chạy suite:

```bash
python examples/test_all_dnse_client_v2.py
```

---

## 2. Cài đặt & khởi tạo

### `.env`

```env
api-key=YOUR_API_KEY
secret-key=YOUR_API_SECRET
```

### Dependencies

```bash
pip install urllib3 websockets certifi python-dotenv msgpack
```

### Constructor

```python
from dnse_auto_bot import DNSEClientV2, DNSEAPIError

client = DNSEClientV2(
    # api_key=..., api_secret=...,   # optional nếu đã có .env
    base_url="https://openapi.dnse.com.vn",
    ws_url="wss://ws-openapi.dnse.com.vn",
    ws_encoding="json",              # hoặc "msgpack"
    parse_json=True,
    raise_on_error=False,            # True → raise DNSEAPIError khi HTTP >= 400
)
```

### Quy ước return REST

Mọi method REST trả về:

```text
(status_code: int, body: dict | list | str | None)
```

- `dry_run=True` → `(0, None)` (không gọi mạng)
- `raise_on_error=True` và `status >= 400` → raise `DNSEAPIError`

### Bắt lỗi

```python
client = DNSEClientV2(raise_on_error=True)
try:
    client.get_list_care_by()
except DNSEAPIError as e:
    print(e.status, e.code, e.body)
    # ví dụ thực tế: 400 BROKER-API-004 {"message":"Invalid request","description":"Not found broker"}
```

`DNSEAPIError` fields: `status`, `code`, `body`, `method`.

---

## 3. Helpers tài khoản

### `get_accounts(dry_run=False)`

Lấy hồ sơ NĐT + tiểu khoản.

**Output thực tế (200):**

```json
{
  "name": "Phạm Công Chế",
  "custodyCode": "064C5CHE91",
  "investorId": "1000602800",
  "accounts": [
    {
      "id": "0003863448",
      "dealAccount": true,
      "derivativeAccount": true,
      "derivative": {"status": "ACTIVE"}
    }
  ]
}
```

```python
status, data = client.get_accounts()
account_no = client.default_account_no()   # "0003863448"
investor = client.investor_id()            # "1000602800"
custody = client.custody_code()            # "064C5CHE91"
```

---

## 4. Trading REST

### `get_balances(account_no=None)`

**Output (200):** `{"stock": {...}, "derivative": {...}}`  
Fields stock thực tế: `totalCash`, `availableCash`, `withdrawableCash`, …

### `get_loan_packages(account_no=None, market_type="STOCK", symbol=None)`

**Output (200) với symbol=HPG:**

```json
{
  "symbol": "HPG",
  "marketType": "STOCK",
  "loanPackages": [
    {"id": 1775, "name": "GD Tiền mặt", "initialRate": 1.0, ...},
    {"id": 1769, "name": "RocketX", "initialRate": 0.5, ...}
  ]
}
```

### `get_ppse(account_no=None, market_type="STOCK", symbol="HPG", price=22550, loan_package_id=None)`

- Nếu `loan_package_id=None` → tự lấy package đầu từ `get_loan_packages`.
- `price` với cổ phiếu: thường giá × 1000 (HPG 22.55 → `22550`).

**Output (200):** `{"qmaxBuy": 0, "qmaxSell": 0, "price": 22550, "pp0Buy": 0}`

**Lỗi:** HTTP 400 `RESOURCE_NOT_FOUND` nếu `loanPackageId` không tồn tại.

### `get_orders` / `get_order_history` / `get_corporate_action_history` / `get_positions`

| Hàm | Output 200 (mẫu) |
|-----|------------------|
| `get_orders(...)` | `{"orders": []}` |
| `get_order_history(from_date, to_date, page_size, page_index)` | `{"accountNo", "data": [], "total", ...}` — date `YYYY-MM-DD` |
| `get_corporate_action_history(...)` | `{"data": {"cashDividend": [], ...}, "pagination": {...}}` |
| `get_positions(market_type="STOCK"\|"DERIVATIVE")` | `{"positions": []}` |

**Auto-bot soft-fail:** `DerivativeTrading.get_orders(raise_on_error=False)` / `get_positions(raise_on_error=False)` trả `[]` khi HTTP ≥ 400 (không raise) — dùng trong `snapshot()` / reconcile để loop không chết vì API flake.

### `get_pnl_configs_position` / `set_tp_sl_position` (exchange TP/SL)

Endpoint (low-level `dnse.api` + V2):

```text
GET  /accounts/positions/{position_id}/pnl-configs?marketType=DERIVATIVE
POST /accounts/positions/{position_id}/pnl-configs?marketType=DERIVATIVE
```

**Body nested OpenAPI (đã verify live route):**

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

Helpers V2:

| Method | Vai trò |
|--------|---------|
| `build_pnl_config_body(...)` | Absolute SL/TP + `entry_price` + `side` → `deltaPrice` dương |
| `set_tp_sl_position(..., verify=True)` | POST rồi GET verify config ACTIVE |
| `pnl_config_matches(...)` | So khớp expected vs GET response |

Không có deal mở: POST/GET thường `404 RESOURCE_NOT_FOUND` (route OK). Set đầy đủ cần vị thế + token + ký quỹ.

Facade: `DerivativeTrading.set_tp_sl_position` / `get_tp_sl_position` (token qua email OTP khi thiếu).

### `get_order_detail(order_id, ...)` / `get_execution_detail(order_id, ...)`

**Lỗi thực tế khi id không tồn tại:** HTTP 400  
`{"code":"RESOURCE_NOT_FOUND","message":"OrderRepository: cannot find object with id: 1"}`

### `get_position_by_id(position_id, market_type="STOCK")`

**Lỗi thực tế:** HTTP 404 `{"code":"RESOURCE_NOT_FOUND","message":"deal not found 1"}`

### `get_close_price(symbol, board_id=None)`

**Output (200):**

```json
{"prices": [{"symbol": "HPG", "boardId": "G1", "closePrice": 22.55, ...}]}
```

### `send_email_otp()`

Gửi OTP email thật.

**Output (200):** `{"status": 200, "code": "OA-000", "message": "OK"}`

### `create_trading_token(passcode, otp_type="email_otp")`

**Lỗi OTP sai (thực tế):** HTTP 500  
`{"code":"OA-301","message":"... INVALID_OTP ..."}`

### `post_order(payload, trading_token, market_type="STOCK", order_category="NORMAL")`

Payload mẫu:

```python
{
  "accountNo": "0003863448",
  "symbol": "HPG",
  "side": "NB",          # NB buy / NS sell
  "orderType": "LO",
  "price": 22550,
  "quantity": 100,
  "loanPackageId": 1775,
}
```

**Lỗi token sai:** HTTP 400 `INVALID_TRADING_TOKEN`

### `put_order` / `cancel_order`

Cùng lỗi token: HTTP 400 `INVALID_TRADING_TOKEN`.

### `close_position(position_id, trading_token, market_type="DERIVATIVE")`

| market_type | Kết quả thực tế (token sai) |
|-------------|-----------------------------|
| `STOCK` | HTTP 400 `UNSUPPORTED_MARKET_TYPE` |
| `DERIVATIVE` | HTTP 403 `INVALID_TRADING_TOKEN` |

---

## 5. Broker REST

### `get_list_care_by()`

Chỉ dành cho tài khoản **broker**.

**Lỗi với key NĐT thường (thực tế):** HTTP 400  
`{"code":"BROKER-API-004","message":"Invalid request","description":"Not found broker","path":"/v3/accounts/care-by"}`

---

## 6. Market Data REST

### `get_instruments(symbol=None, limit=None, page=None, ...)`

**Output (200):** `{"data":[{"symbol":"HPG","marketId":"STO",...}], "total", "page", "pageSize"}`

### `get_security_definition(symbol, board_id=None)`

**Output (200):** list theo board (`basicPrice`, `ceilingPrice`, `floorPrice`, …).

### `get_latest_trade` / `get_latest_quote`

- Trade: `{"trades":[{"matchPrice":22.55,"matchQtty":500,"side":"BUY",...}]}`
- Quote: `{"quotes":[{"bid":[...],"offer":[...],...}]}`

### `get_trades` / `get_quotes` / `get_foreign_trading`

Args quan trọng: `from_date`, `to_date` = **unix seconds**.

**Lỗi:** HTTP 400 `"range exceeds maximum time range"` nếu khoảng quá lớn.  
Thực nghiệm: cửa sổ **≈ 1 giờ** → HTTP 200.

```python
import time
to_ts = int(time.time())
from_ts = to_ts - 3600
client.get_trades("HPG", board_id="G1", from_date=from_ts, to_date=to_ts, limit=100, order="DESC")
```

### `get_ohlc(bar_type="STOCK", query={...})`

```python
client.get_ohlc("STOCK", query={
    "symbol": "HPG",
    "resolution": "1D",   # 1, 3, 5, 15, 30, 1H, 1D, 1W
    "from": from_ts,
    "to": to_ts,
})
```

**Output (200):** `{"t":[...],"o":[...],"h":[...],"l":[...],"c":[...],"v":[...]}`

### `get_working_dates()`

**Output (200):** `{"workingDates":["2026-08-04", ...]}`

### `get_lastest_session` / `get_trading_session` (alias)

```python
client.get_trading_session(tsc_prod_grp_id="STX", board_id="G1")
```

**Output (200):** `{"tradingSessions":[{"tscProdGrpId":"STX","boardId":"G1","tradingSessionId":"99",...}]}`

---

## 7. WebSocket

### Lifecycle

```python
import asyncio
from dnse_auto_bot import DNSEClientV2

async def main():
    client = DNSEClientV2()
    await client.ws_connect()          # connect + HMAC auth
    # ... subscribe ...
    await client.ws_disconnect()

asyncio.run(main())
```

Hoặc:

```python
async with DNSEClientV2() as client:
    await client.subscribe_quotes(["HPG"], on_quote=print, board_id="G1")
    await asyncio.sleep(10)
```

Helpers: `on(event, handler)`, `queue(event)`, `unsubscribe(channel, symbols)`, `ws_is_healthy`.

### Market channels (đã verify subscribe OK)

| Method | Channel ý nghĩa | Ghi chú live |
|--------|-----------------|--------------|
| `subscribe_trades` | tick | auth+subscribe OK |
| `subscribe_trade_extra` | tick_extra | OK |
| `subscribe_quotes` | top_price | OK |
| `subscribe_ohlc` | ohlc.{resolution} | OK |
| `subscribe_ohlc_closed` | ohlc_closed.* | OK |
| `subscribe_sec_def` | security_definition | OK |
| `subscribe_expected_price` | expected_price | OK (đã nhận event ngoài giờ) |
| `subscribe_foreign_trading` | foreign | OK |
| `subscribe_market_index` | market_index.{code} | OK (`VNINDEX`, …) |
| `subscribe_estimated_market_index` | estimated_market_index | OK (`VN30`) |
| `subscribe_session` | session.{group}.{board} | OK (`STX`/`G1`) |

Ví dụ:

```python
async def on_quote(q):
    print(q)

await client.ws_connect()
await client.subscribe_quotes(["HPG", "SSI"], on_quote=on_quote, board_id="G1")
await asyncio.sleep(30)
await client.ws_disconnect()
```

### Private / trading channels

| Method | Kết quả live (NĐT thường) |
|--------|---------------------------|
| `subscribe_order_event` | subscribe OK |
| `subscribe_position_event` | subscribe OK |
| `subscribe_orders` | subscribe OK (legacy) |
| `subscribe_positions` | subscribe OK (legacy) |
| `subscribe_account` | subscribe OK |
| `subscribe_broker_order_event` | server `internal error` (cần role broker) |
| `subscribe_broker_position_event` | server `internal error` (cần role broker) |
| `unsubscribe` | OK |

```python
await client.subscribe_order_event(market_type="STOCK", on_order_event=print)
await client.subscribe_broker_order_event(investor_id=client.investor_id())  # broker only
```

---

## 8. Bảng lỗi thường gặp (đã quan sát live)

| HTTP | code | Khi nào |
|------|------|---------|
| 400 | `BROKER-API-004` | `get_list_care_by` với key không phải broker |
| 400 | `RESOURCE_NOT_FOUND` | order/loan package không tồn tại |
| 400 | `INVALID_TRADING_TOKEN` | post/put/cancel với token sai |
| 400 | `UNSUPPORTED_MARKET_TYPE` | `close_position` với `STOCK` |
| 400 | *(message)* `range exceeds maximum time range` | trades/quotes/foreign window quá dài |
| 403 | `INVALID_TRADING_TOKEN` | `close_position` DERIVATIVE + token sai |
| 404 | `RESOURCE_NOT_FOUND` | `get_position_by_id` id không tồn tại |
| 500 | `OA-301` | `create_trading_token` OTP invalid |
| WS | `internal error` | broker order/position channel với NĐT thường |

---

## 9. Luồng đặt lệnh khuyến nghị (đầy đủ)

### 9.1. Kết luận thực tế về price / quantity

| Nguồn | Đơn vị giá | Ví dụ HPG |
|-------|------------|-----------|
| Market data / `get_security_definition` / quote | **Nghìn đồng (display)** | `22.55` |
| Order API / PPSE (`price`) | **Đồng VND** | `22550` |

DNSE docs xác nhận: `price` khi đặt lệnh là **đơn vị đồng**.

**Tick HOSE (đã đối chiếu live với bid/ask nhiều mã):**

| Vùng giá (VND) | Tick |
|----------------|------|
| `< 10_000` | `10` (vd AAA `7.19` → `7190`) |
| `10_000 … < 50_000` | `50` (vd HPG `22.55` → `22550`) |
| `≥ 50_000` | `100` (vd VNM `60.3` → `60300`) |

**Lot cổ phiếu board liên tục (G1):** `100`.  
Sai lot → reject `INVALID_QUANTITY_LOT`. Sai tick → `INVALID_PRICE_LOT`. Ngoài trần/sàn → floor/ceiling errors.

`DNSEClientV2` đã bổ sung:

- `get_order_limits(symbol)`
- `normalize_order_price(...)` / `normalize_order_quantity(...)`
- `build_stock_order(...)` — tự quy đổi display↔VND, align tick/lot, lấy loan package + PPSE
- `read_email_otp()` / `obtain_trading_token()` — gửi OTP + đọc email IMAP + tạo token
- `place_stock_order(...)` — luồng đặt lệnh trọn vẹn

### 9.2. Cấu hình `.env` để đọc OTP từ email

```env
api-key=...
secret-key=...

# IMAP (Gmail: bật 2FA + App password)
EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=your-app-password
IMAP_HOST=imap.gmail.com
IMAP_PORT=993

# Tuỳ chọn debug
# TRADING_OTP=123456
# PLACE_LIVE_ORDER=1
# (Auto-bot không dùng TRADING_TOKEN / SKIP_TOKEN làm shortcut chính)
```

### 9.3. Các bước luồng đầy đủ

```text
1. get_accounts / default_account_no
2. get_balances + get_trading_session          # kiểm tra tiền / phiên
3. get_order_limits(symbol)                   # trần/sàn từ secdef
4. normalize_order_price + normalize_order_quantity
5. get_loan_packages + get_ppse               # (build_stock_order làm giúp)
6. send_email_otp
7. read_email_otp (IMAP)  hoặc nhập OTP / TRADING_OTP
8. create_trading_token
9. post_order với payload đã chuẩn hóa
10. (tuỳ chọn) get_orders / get_order_detail / cancel_order
```

**Phái sinh auto-bot:** bước 6–8 luôn chạy qua `ensure_trading_token()` / `TokenManager` (không seed `TRADING_TOKEN`). Sau fill: `set_tp_sl_position` nếu `use_exchange_tp_sl=true`.
### 9.4. Code khuyến nghị

```python
from dnse_auto_bot import DNSEClientV2, OrderValidationError, DNSEAPIError

client = DNSEClientV2()
account = client.default_account_no()

# Chuẩn hóa giá: nhận 22.55 (display) hoặc 22550 (VND)
built = client.build_stock_order(
    symbol="HPG",
    side="NB",
    price=22.55,          # auto detect → 22550 VND, tick 50
    quantity=100,         # lot 100
    price_unit="auto",
)
print(built["payload"])
# {'accountNo': '0003863448', 'symbol': 'HPG', 'side': 'NB',
#  'orderType': 'LO', 'price': 22550, 'quantity': 100, 'loanPackageId': 1775}
print(built["warnings"])  # cảnh báo nếu vượt qmaxBuy/qmaxSell

# OTP + token (tự gửi email + đọc IMAP)
token_info = client.obtain_trading_token(send_otp=True, read_from_email=True)
trading_token = token_info["trading_token"]

# Đặt lệnh
result = client.place_stock_order(
    "HPG", "NB", 22.55, 100,
    trading_token=trading_token,
    price_unit="auto",
    allow_qmax_warning=False,   # True nếu vẫn muốn gửi khi qmax=0 (sẽ bị reject)
)
print(result["status"], result["body"])
```

Hoặc một lệnh:

```python
result = client.place_stock_order(
    "HPG", "NB", 22.55, 100,
    obtain_token=True,          # send OTP + IMAP + create token
    price_unit="auto",
)
```

### 9.5. Kết quả test live (2026-08-04)

Suite precision: `python examples/order_flow.py` → **24/24 PASS**

- Tick/lot align với quote thật nhiều mã; display `22.55` → order `22550`
- OTP IMAP: đọc đúng OTP DNSE → `create_trading_token` 200

**Sau nạp 500,000 VND — `python examples/trading_flow_live_test.py` → 38/38 PASS**

Symbol nhỏ: **HQC** LO mua sàn `2030 × 100` (≈ 203,000 VND) → hủy; **cash còn 500,000**.

| Hàm / bước | Kết quả live |
|------------|--------------|
| `get_balances` | 200, `availableCash=500000` trước/sau |
| `get_loan_packages` / `get_ppse` | 200, `qmaxBuy=246` @2030 |
| `obtain_trading_token` | 200 (IMAP OTP) |
| `place_stock_order` | 200, `Pending` / `PendingNew` |
| `get_orders` / `get_order_detail` / `get_execution_detail` | 200 |
| `modify_stock_order` | 400 `EDIT_ORDER_INVALID_SESSION` (ngoài phiên liên tục — expected) |
| `cancel_stock_order` | 200 → `Canceled` |
| `get_positions` / history / `get_close_price` | 200 |
| `close_position(STOCK)` | 400 `UNSUPPORTED_MARKET_TYPE` |

### 9.6. Ma trận lỗi đã bắt live

| Tình huống | HTTP / exception | code |
|------------|------------------|------|
| `loanPackageId` sai | 400 | `RESOURCE_NOT_FOUND` |
| Giá < sàn (client) | `OrderValidationError` | floor check |
| Giá < sàn (API) | 400 | `PRICE_MUST_GREATER_THAN_OR_EQUAL_TO_FLOOR_PRICE` |
| Giá sai tick (API) | 400 | `INVALID_PRICE_LOT` |
| Lot lẻ qua `place_stock_order` | `OrderValidationError` | `INVALID_QUANTITY_LOT` |
| Lot lẻ qua raw `post_order` | **200 Pending** | API có thể nhận — dùng helper client |
| Token thiếu / sai | `ValueError` / 400 | `INVALID_TRADING_TOKEN` |
| `side=BUY` | `OrderValidationError` | must be NB/NS |
| Mã halt (ITA / PVX) | client / 400 | not tradable / `CAN_NOT_PLACE_ORDER_ON_HALTED_SYMBOL` |
| Order id không tồn tại | 400 | `RESOURCE_NOT_FOUND` |
| Sửa lệnh ngoài phiên | 400 | `EDIT_ORDER_INVALID_SESSION` |
| Hủy lệnh đã final | 400 | `ORDER_CANCEL_STATUS_REJECTED` |
| `close_position` STOCK | 400 | `UNSUPPORTED_MARKET_TYPE` |

### 9.7. Cải tiến DNSEClientV2 từ test này

- `OrderLimits.is_tradable` (không nhầm `NO_HALT`), warnings TFR/WFR
- `build_stock_order` chặn halt + cảnh báo qmax/lot/notional
- `place_stock_order` raise `DNSEAPIError` khi HTTP ≥ 400
- `modify_stock_order` / `cancel_stock_order` helpers

```bash
python examples/trading_flow_live_test.py
```

---

## 10. Examples

| File | Mô tả |
|------|--------|
| `examples/test_all_dnse_client_v2.py` | Live test toàn bộ method REST + WS |
| `examples/basic_usage.py` | Ví dụ ngắn REST + WS |
| `examples/order_flow.py` | Test precision tick/lot |
| `examples/place_order_recommended.py` | Luồng OTP email → token → order |
| `examples/trading_flow_live_test.py` | Place/modify/cancel + error matrix + balances |
| `examples/trading_flow_results.json` | Kết quả trading flow gần nhất |
| `dnse_auto_bot/examples/derivative_ema_strategy.py` | EMA: OTP email, nested TP/SL preview, soft-fail, affordability |
| `dnse_auto_bot/examples/derivative_ema_results.json` | Kết quả EMA derivative gần nhất |
| `dnse_auto_bot/` | Package: `sdk/`, `engine/`, `strategies/` (`ema`, `smc_lq_ob`, …) |
| `dnse_auto_bot/examples/derivative_auto_trade_bot.py` | Bot engine (paper / live / smoke / forever) + exchange TP/SL |
| `dnse_auto_bot/examples/smc_full_bot_example.py` | SMC LQ→OB đầy đủ + verify pipeline |
| `dnse_auto_bot/examples/test_otp_email_token_flow.py` | Canonical OTP → trading token |
| `dnse_auto_bot/examples/test_set_tp_sl_position.py` | Nested pnl-configs set + GET verify |
| `dnse_auto_bot/examples/check_derivative_affordability.py` | qmax / ước margin các mã FU |
| `dnse_auto_bot/examples/derivative_auto_trade_results.json` | Kết quả bot gần nhất |
| `dnse_auto_bot_tutorial.md` | Hướng dẫn vận hành auto-bot |

```bash
python examples/basic_usage.py
python examples/test_all_dnse_client_v2.py
python examples/order_flow.py
python examples/place_order_recommended.py
python examples/trading_flow_live_test.py
python dnse_auto_bot/examples/derivative_ema_strategy.py
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/smc_full_bot_example.py verify
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
```
---

## 10b. Phái sinh (DERIVATIVE / DVX / FIO)

Verified live (2026-08-04):

| Mục | Giá trị |
|-----|---------|
| Instruments | `get_instruments(security_group_id="FU", market_id="DVX")` → 8 HĐTL |
| Mã lệnh / PPSE / quote | **mã hợp đồng** `41I1G8000` (không dùng `VN30F1M` cho `post_order` — lỗi `STOCK_PRICE_UNDEFINED`) |
| OHLC / loanPackages | `symbol=VN30F1M` (symbolType), `bar_type=DERIVATIVE` |
| Giá | điểm chỉ số, tick **0.1**, lot **1** |
| Helpers (V2) | `list_derivative_instruments`, `get_derivative_order_limits`, `build_derivative_order`, `place_derivative_order` |
| Facade bot | **`DerivativeTrading`** (`dnse_auto_bot.sdk.trading`) — chỉ cần `symbol="VN30F1M"` |
| Reject khi thiếu ký quỹ | `orderStatus=Rejected`, `error=PURCHASING_POWER_NOT_ENOUGH` |
| Ước lượng ký quỹ VN30 | ~`price × 100_000 × initialRate` ≈ **35M+** VND / 1 HĐ; `remainSecure=500_000` → `qmaxBuy=0` |
| Leverage sản phẩm | ≈ `1/initialRate` (~5.4×); nạp tiền tăng **qmax**, không đổi leverage |
| Exchange TP/SL | Nested `pnl-configs`; bot: `use_exchange_tp_sl=true` neo `averagePrice` + GET verify |
| Soft-fail | `get_orders` / `get_positions` với `raise_on_error=False` trong snapshot/reconcile |

---

## 10c. `DerivativeTrading` — facade tự động giao dịch phái sinh

### Mục tiêu

- Truyền `symbol="VN30F1M"` ở mọi API; class tự map → contract `41I1G8000` cho lệnh/PPSE/quote.
- Một object quản lý auth, market data, risk, order lifecycle, positions, WebSocket.
- Phù hợp viết bot EMA / strategy loop chuyên nghiệp.

### Khởi tạo

```python
from dnse_auto_bot import DerivativeTrading, RiskConfig

trader = DerivativeTrading(
    default_symbol="VN30F1M",
    risk=RiskConfig(max_quantity=1, require_affordable=True),
)
trader.ensure_trading_token()   # OTP email → trading token
```

### Bảng tính năng

| Nhóm | Method | Mô tả |
|------|--------|--------|
| Symbol | `resolve` / `contract_of` / `trading_of` / `list_instruments` | Map VN30F1M ↔ 41I1G8000 (cache) |
| Auth | `ensure_trading_token` / `trading_token` | **Chỉ** email OTP IMAP + cache trong process (không seed `TRADING_TOKEN`) |
| Market | `get_limits` / `get_quote` / `get_trade` / `get_last_price` / `get_ohlc` / `get_session` / `is_tradable` / `normalize_price` | Dữ liệu thị trường + band tick |
| Risk | `get_balances` / `get_ppse` / `can_afford` / `check_risk` / `get_loan_package_id` | Ký quỹ & sức mua |
| Order | `build_order` / `place` / `buy` / `sell` / `modify` / `cancel` / `get_order` / `get_orders` / `wait_order` / `cancel_open_orders` | Vòng đời lệnh (`get_orders` soft-fail được) |
| Position | `get_positions` / `get_position` / `get_position_by_id` / `set_tp_sl_position` / `get_tp_sl_position` / `close_position` / `flatten` | Vị thế + exchange TP/SL nested |
| Bot helper | `snapshot` / `market_order_price` / `passive_order_price` | State pack (soft-fail positions/orders) + gợi ý giá |
| WebSocket | `ws_connect` / `subscribe_quotes|trades|ohlc|orders|positions|…` | Auto-resolve symbol theo channel |

### Ví dụ đặt lệnh (chỉ cần symbol thân thiện)

```python
# Tương đương post_order với symbol=41I1G8000
trader.buy(price=1915.5, quantity=1, symbol="VN30F1M")
trader.sell(price=1916.0, quantity=1)          # dùng default_symbol
trader.modify(order_id, price=1915.7)
trader.cancel(order_id)
trader.flatten("VN30F1M")                       # đóng hết vị thế mã này
```

### Bot mẫu

```bash
# Paper: tín hiệu + snapshot, không đặt lệnh / không OTP
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper

# Smoke: LO sàn xa thị trường để test email OTP / place / detail (có thể Rejected nếu thiếu ký quỹ)
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke

# Live: tín hiệu + risk; sau fill đẩy nested TP/SL nếu BOT_USE_EXCHANGE_TP_SL=1
BOT_MODE=live python dnse_auto_bot/examples/derivative_auto_trade_bot.py

# SMC verify / paper
python dnse_auto_bot/examples/smc_full_bot_example.py verify
```

---

## 11. Ghi chú vận hành

1. Ngoài giờ giao dịch, WS có thể **subscribe OK nhưng 0 tick** — không phải lỗi auth.
2. `get_trades` / `get_quotes` / `get_foreign_trading` cần giới hạn time range.
3. Đặt/sửa/hủy lệnh **bắt buộc** trading token từ OTP hợp lệ (auto-bot: email OTP canonical).
4. Giá market data (display) ≠ giá order (VND): dùng `normalize_order_price` / `build_stock_order`.
5. Đọc OTP email cần `EMAIL_ADDRESS` + `EMAIL_PASSWORD` (IMAP) trong `.env`.
6. Sửa lệnh chỉ hợp lệ trong phiên liên tục — ngoài phiên: `EDIT_ORDER_INVALID_SESSION`.
7. Raw `post_order` có thể nhận odd-lot; **luôn** dùng `place_stock_order` để chặn lot/tick/halt.
8. `close_position` chỉ cho `DERIVATIVE`; đóng vị thế cổ phiếu = lệnh bán `NS`.
9. Hàm broker vẫn expose trong V2; với key retail sẽ nhận lỗi đã document ở trên.
10. Lệnh phái sinh dùng **mã hợp đồng** (`41I1…`); OHLC dùng `symbolType` (`VN30F1M`) — `DerivativeTrading` xử lý giúp.
11. Live fill 1 HĐ VN30 thường cần ~35–40M `remainSecure` (`qmax≥1`); 500k chỉ đủ paper/OTP/route test.
12. Exchange TP/SL: POST nested body rồi GET verify; bot đánh dấu OK chỉ khi verify thành công (reconcile retry).
13. Soft-fail `get_orders`/`get_positions` trong bot dài hạn — HTTP 400 tạm không kill eval loop.