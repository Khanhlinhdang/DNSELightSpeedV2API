# DNSEClientV2 — tài liệu mẫu live & luồng giao dịch

Tài liệu này mô tả **hành vi thực tế** của `DNSEClientV2` (`dnse_auto_bot/sdk/client.py`): mẫu request/response đã verify live, mã lỗi quan sát được, và luồng đặt lệnh cổ phiếu / phái sinh.

**Catalog method đầy đủ:** [dnse_api.vi.md](dnse_api.vi.md) · [dnse_api.md](dnse_api.md) (EN).  
**Tutorial bot:** [dnse_auto_bot_tutorial.md](dnse_auto_bot_tutorial.md).

Ngày xác minh mẫu live: **2026-08-04** · Account test: `0003863448` · Investor: `1000602800`  
Surface codebase hiện tại: API version mặc định SDK **`2026-07-23`**, changelog **`2026-08-06`** (expected-price REST, orders phân trang, nested `pnl-configs`, balances bond/egg).

Transport luôn là **`dnse_sdk.dnse`**. Không dùng package vendor `dnse_pydantic` (đã gỡ).

---

## 1. Giới thiệu

### Mục đích

`DNSEClientV2` là facade thống nhất để:

- Gọi **REST Trading / Market Data / Broker** qua `dnse_sdk.dnse.DNSEClient`
- Subscribe **WebSocket realtime** qua `HardenedTradingClient` (bọc `dnse_sdk.dnse.TradingClient`: reconnect gần unlimited, PONG keepalive, xoay phiên ~7h)
- Đọc credentials từ `.env` (`api-key` / `secret-key`)
- Parse + sanitize JSON (`metadata` hỏng), retry HTTP **429**, taxonomy lỗi typed
- Resource facade opt-in (`client.accounts` …) + `typed=True` → model Pydantic

### Bản đồ tính năng (tóm tắt)

| Nhóm | Nội dung |
|------|----------|
| Tài khoản | Hồ sơ NĐT, tiểu khoản, số dư (stock/derivative/bond/egg), gói vay, PPSE |
| Auth / token | OTP email, IMAP, `set_trading_token` + auto-inject khi mutation |
| Cổ phiếu | Trần/sàn/tick/lot, chuẩn hóa, build/đặt/sửa/hủy |
| Phái sinh | Resolve `VN30F1M`, limits, build/đặt, đóng vị thế, TP/SL |
| Lệnh / lịch sử | Sổ lệnh phân trang, chi tiết, khớp, lịch sử, corporate action |
| Market REST | Instruments, secdef, quote/trade, OHLC, **expected price**, khối ngoại, phiên |
| Broker | Care-by, WS lệnh/vị thế khách (chỉ TK broker) |
| WebSocket | Market + private/broker; nhiều kênh hỗ trợ `typed=` |
| DX | Resource namespaces, typed models, sanitize, 429 retry, `DNSE*Error` |

Chi tiết chữ ký method → [dnse_api.vi.md](dnse_api.vi.md).

### Kết quả live (tóm tắt 2026-08-04)

- REST đọc market/trading: **HTTP 200**
- `send_email_otp` live: **HTTP 200** `OA-000`
- Mutation không có trading-token hợp lệ: contract lỗi đúng (`INVALID_TRADING_TOKEN`, …)
- WS market + private (order/position/account): **subscribe + auth OK**
- Broker-only (`get_list_care_by`, broker WS): **lỗi quyền** với API key NĐT thường — hàm vẫn có trong V2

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
pip install -r requirements.txt
# urllib3 websockets certifi python-dotenv msgpack pydantic>=2.0
```

### Constructor

```python
from dnse_auto_bot import DNSEClientV2, DNSEAPIError

client = DNSEClientV2(
    # api_key=..., api_secret=...,   # optional nếu đã có .env
    base_url="https://openapi.dnse.com.vn",
    ws_url="wss://ws-openapi.dnse.com.vn",
    api_version=None,                # mặc định SDK: "2026-07-23"
    env_file=None,                   # path .env tùy chọn
    ws_encoding="json",              # hoặc "msgpack"
    parse_json=True,
    raise_on_error=False,            # True → raise DNSEAPIError khi HTTP >= 400
    max_http_retries=3,              # retry khi HTTP 429
)
```

### Quy ước return REST

```text
(status_code: int, body: dict | list | str | None)
```

- `dry_run=True` → `(0, None)` (không gọi mạng)
- `raise_on_error=True` và `status >= 400` → raise subclass của `DNSEAPIError`
- Resource facade: `typed=True` → body là model Pydantic khi HTTP 2xx

### Token mutation

Thứ tự resolve: tham số tường minh → `set_trading_token` → biến môi trường `TRADING_TOKEN`.

### Resource facade (opt-in)

```python
status, accounts = client.accounts.list(typed=True)          # AccountsResponse
status, bal = client.accounts.balances()
status, orders = client.orders.list(typed=True)
status, pos = client.positions.list(market_type="DERIVATIVE")
status, quote = client.market.latest_quote("HPG", board_id="G1")
status, ep = client.market.expected_price("HPG", board_id="G1")  # changelog 2026-08-06

client.registration.send_otp()
status, tok = client.registration.verify_otp(otp, otp_type="email_otp", store_token=True)
```

> Flat methods trên V2 là source of truth. Catalog đầy đủ: [dnse_api.vi.md](dnse_api.vi.md).  
> `otp_type` đúng với OpenAPI / SDK: **`email_otp`** (xem `dnse_sdk/trading-api/create_trading_token.py`).

### Bắt lỗi

```python
from dnse_auto_bot import (
    DNSEAPIError,
    DNSEAuthError,
    DNSERateLimitError,
    DNSESessionExpiredError,
)

client = DNSEClientV2(raise_on_error=True)
try:
    client.get_list_care_by()
except DNSEAPIError as e:
    print(e.status, e.code, e.body)
    # ví dụ: 400 BROKER-API-004 {"message":"Invalid request","description":"Not found broker"}
```

| Class | Khi nào |
|-------|---------|
| `DNSEAPIError` | HTTP ≥ 400 (base) — fields: `status`, `code`, `body`, `method`, `rate_limit_info`, `retry_after` |
| `DNSEAuthError` | 401/403 |
| `DNSERateLimitError` | 429 |
| `DNSESessionExpiredError` | trading token hết hạn / `INVALID_TRADING_TOKEN` |
| `OrderValidationError` | Tick/lot/halt/side sai **trước** khi gọi API (client-side) |

`_call` retry HTTP 429 tối đa `max_http_retries` lần. Body chuỗi được sanitize nếu `metadata` JSON hỏng trước khi `json.loads`.

---

## 3. Helpers tài khoản

### `get_accounts(dry_run=False)`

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

**Output (200):** `{"stock": {...}, "derivative": {...}, ...}`  
Fields stock thực tế: `totalCash`, `availableCash`, `withdrawableCash`, …  
API version mới có thể kèm **bond / egg** trong cùng response balances.

### `get_loan_packages(account_no=None, market_type="STOCK", symbol=None)`

**Output (200) với symbol=HPG:**

```json
{
  "symbol": "HPG",
  "marketType": "STOCK",
  "loanPackages": [
    {"id": 1775, "name": "GD Tiền mặt", "initialRate": 1.0},
    {"id": 1769, "name": "RocketX", "initialRate": 0.5}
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
| `get_orders(..., page_index=0, page_size=50)` | `{"orders": []}` — phân trang |
| `get_order_history(from_date, to_date, page_size, page_index)` | `{"accountNo", "data": [], "total", ...}` — date `YYYY-MM-DD` |
| `get_corporate_action_history(...)` | `{"data": {"cashDividend": [], ...}, "pagination": {...}}` |
| `get_positions(market_type="STOCK"\|"DERIVATIVE")` | `{"positions": []}` |

**Auto-bot soft-fail:** `DerivativeTrading.get_orders(raise_on_error=False)` / `get_positions(raise_on_error=False)` trả `[]` khi HTTP ≥ 400 — dùng trong `snapshot()` / reconcile để loop không chết vì API flake.

### `get_pnl_configs_position` / `set_tp_sl_position` (exchange TP/SL)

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

| Method | Vai trò |
|--------|---------|
| `build_pnl_config_body(...)` | Absolute SL/TP + `entry_price` + `side` → `deltaPrice` dương |
| `set_tp_sl_position(..., verify=True)` | POST rồi GET verify config ACTIVE |
| `pnl_config_matches(...)` | So khớp expected vs GET response |
| Alias | `get_position_pnl_configs` / `post_position_pnl_configs` |

Không có deal mở: POST/GET thường `404 RESOURCE_NOT_FOUND` (route OK).  
Facade: `client.positions.get_tp_sl` / `set_tp_sl`, hoặc `DerivativeTrading.set_tp_sl_position`.

### `get_order_detail` / `get_execution_detail`

**Lỗi khi id không tồn tại:** HTTP 400  
`{"code":"RESOURCE_NOT_FOUND","message":"OrderRepository: cannot find object with id: 1"}`

### `get_position_by_id(position_id, market_type="STOCK")`

**Lỗi:** HTTP 404 `{"code":"RESOURCE_NOT_FOUND","message":"deal not found 1"}`

### `get_close_price(symbol, board_id=None)`

```json
{"prices": [{"symbol": "HPG", "boardId": "G1", "closePrice": 22.55}]}
```

### `send_email_otp()`

**Output (200):** `{"status": 200, "code": "OA-000", "message": "OK"}`

### `create_trading_token(passcode, otp_type="email_otp")`

**Lỗi OTP sai (thực tế):** HTTP 500  
`{"code":"OA-301","message":"... INVALID_OTP ..."}`

### `post_order(payload, trading_token=None, market_type="STOCK", order_category="NORMAL")`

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

### `close_position(position_id, trading_token=None, market_type="DERIVATIVE")`

| market_type | Kết quả thực tế (token sai) |
|-------------|-----------------------------|
| `STOCK` | HTTP 400 `UNSUPPORTED_MARKET_TYPE` |
| `DERIVATIVE` | HTTP 403 `INVALID_TRADING_TOKEN` |

---

## 5. Broker REST

### `get_list_care_by()`

Chỉ dành cho tài khoản **broker**.

**Lỗi với key NĐT thường:** HTTP 400  
`{"code":"BROKER-API-004","message":"Invalid request","description":"Not found broker","path":"/v3/accounts/care-by"}`

---

## 6. Market Data REST

### `get_instruments` / `list_stock_instruments`

```python
client.get_instruments(symbol="HPG")
# {"data":[{"symbol":"HPG","marketId":"STO",...}], "total", "page", "pageSize"}

client.list_stock_instruments(...)  # phân trang equities (security group ST)
```

### `get_security_definition(symbol, board_id=None)`

List theo board (`basicPrice`, `ceilingPrice`, `floorPrice`, …).

### `get_latest_trade` / `get_latest_quote`

- Trade: `{"trades":[{"matchPrice":22.55,"matchQtty":500,"side":"BUY",...}]}`
- Quote: `{"quotes":[{"bid":[...],"offer":[...],...}]}`

### `get_trades` / `get_quotes` / `get_foreign_trading`

Args: `from_date`, `to_date` = **unix seconds**.

**Lỗi:** HTTP 400 `"range exceeds maximum time range"` nếu khoảng quá lớn.  
Thực nghiệm: cửa sổ **≈ 1 giờ** → HTTP 200.

```python
import time
to_ts = int(time.time())
from_ts = to_ts - 3600
client.get_trades("HPG", board_id="G1", from_date=from_ts, to_date=to_ts, limit=100, order="DESC")
```

### `get_expected_price(...)` (changelog 2026-08-06)

```text
GET /price/{symbol}/expected-price
```

Giá dự khớp ATO/ATC. Cũng có trên facade: `client.market.expected_price(...)`.  
WS: `subscribe_expected_price(..., typed=True)` → `StreamExpectedPrice`.

### `get_ohlc(bar_type="STOCK", query={...})`

```python
client.get_ohlc("STOCK", query={
    "symbol": "HPG",
    "resolution": "1D",   # 1, 3, 5, 15, 30, 1H, 1D, 1W
    "from": from_ts,
    "to": to_ts,
})
# {"t":[...],"o":[...],"h":[...],"l":[...],"c":[...],"v":[...]}
```

### `get_working_dates()`

`{"workingDates":["2026-08-04", ...]}`

### `get_lastest_session` / `get_trading_session` (alias)

```python
client.get_trading_session(tsc_prod_grp_id="STX", board_id="G1")
# {"tradingSessions":[{"tscProdGrpId":"STX","boardId":"G1","tradingSessionId":"99",...}]}
```

---

## 7. WebSocket

### Lifecycle

```python
import asyncio
from dnse_auto_bot import DNSEClientV2

async def main():
    client = DNSEClientV2()
    await client.ws_connect()          # HardenedTradingClient + HMAC auth
    # ... subscribe ...
    await client.ws_disconnect()

asyncio.run(main())
```

```python
async with DNSEClientV2() as client:
    await client.subscribe_quotes(["HPG"], on_quote=print, board_id="G1", typed=False)
    await asyncio.sleep(10)
```

Helpers: `on(event, handler)`, `queue(event)`, `unsubscribe(channel, symbols)`, `ws_is_connected`, `ws_is_healthy`.

`ws_connect(encoding=None, max_retries=0, heartbeat_interval=25.0)` — `max_retries<=0` = reconnect gần unlimited.

### Market channels (đã verify subscribe OK)

| Method | Channel | Ghi chú |
|--------|---------|---------|
| `subscribe_trades(..., typed=)` | `tick.{board}` | → `StreamTrade` nếu typed |
| `subscribe_trade_extra` | `tick_extra` | OK |
| `subscribe_quotes(..., typed=)` | `top_price` | → `StreamQuote` |
| `subscribe_ohlc(..., typed=)` | ohlc đang chạy | → `StreamOhlc` |
| `subscribe_ohlc_closed(..., typed=)` | nến đóng | → `StreamOhlc` |
| `subscribe_sec_def` | security_definition | OK |
| `subscribe_expected_price(..., typed=)` | expected_price | OK (đã nhận event ngoài giờ) |
| `subscribe_foreign_trading` | foreign | OK |
| `subscribe_market_index` | market_index | `VNINDEX`, … |
| `subscribe_estimated_market_index` | estimated | `VN30` |
| `subscribe_session(..., typed=)` | session | → `StreamSession` |

```python
await client.ws_connect()
await client.subscribe_quotes(["HPG", "SSI"], on_quote=print, board_id="G1")
await asyncio.sleep(30)
await client.ws_disconnect()
```

### Private / trading channels

| Method | Kết quả live (NĐT thường) |
|--------|---------------------------|
| `subscribe_order_event(..., typed=)` | subscribe OK → `StreamOrder` |
| `subscribe_position_event(..., typed=)` | subscribe OK → `StreamPosition` |
| `subscribe_orders` / `subscribe_positions` / `subscribe_account` | legacy OK (`typed=` hỗ trợ) |
| `subscribe_broker_order_event` | `internal error` (cần role broker) |
| `subscribe_broker_position_event` | `internal error` (cần role broker) |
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
| 429 | *(rate limit)* | `_call` retry theo `max_http_retries` / Retry-After |
| 500 | `OA-301` | `create_trading_token` OTP invalid |
| WS | `internal error` | broker order/position channel với NĐT thường |

---

## 9. Luồng đặt lệnh khuyến nghị (cổ phiếu)

### 9.1. Price / quantity

| Nguồn | Đơn vị giá | Ví dụ HPG |
|-------|------------|-----------|
| Market data / secdef / quote | **Nghìn đồng (display)** | `22.55` |
| Order API / PPSE (`price`) | **Đồng VND** | `22550` |

**Tick HOSE (đã đối chiếu live):**

| Vùng giá (VND) | Tick |
|----------------|------|
| `< 10_000` | `10` |
| `10_000 … < 50_000` | `50` |
| `≥ 50_000` | `100` |

**Lot board liên tục (G1):** `100`.  
Sai lot → `INVALID_QUANTITY_LOT`. Sai tick → `INVALID_PRICE_LOT`.

Helpers V2: `get_order_limits`, `normalize_order_price` / `normalize_order_quantity`, `build_stock_order`, `place_stock_order`, `modify_stock_order`, `cancel_stock_order`, `read_email_otp`, `obtain_trading_token`.

### 9.2. `.env` đọc OTP email

```env
api-key=...
secret-key=...

EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=your-app-password
IMAP_HOST=imap.gmail.com
IMAP_PORT=993

# Tuỳ chọn debug
# TRADING_OTP=123456
# PLACE_LIVE_ORDER=1
# TRADING_TOKEN=...   # V2 mutations có thể fallback; auto-bot TokenManager ưu tiên email OTP
```

### 9.3. Các bước

```text
1. get_accounts / default_account_no
2. get_balances + get_trading_session
3. get_order_limits(symbol)
4. normalize_order_price + normalize_order_quantity
5. get_loan_packages + get_ppse          # (build_stock_order làm giúp)
6. send_email_otp
7. read_email_otp (IMAP)  hoặc TRADING_OTP
8. create_trading_token(otp, otp_type="email_otp")
9. post_order / place_stock_order
10. (tuỳ chọn) get_orders / get_order_detail / cancel_order
```

**Phái sinh auto-bot:** bước 6–8 qua `ensure_trading_token()` / `TokenManager`. Sau fill: `set_tp_sl_position` nếu `use_exchange_tp_sl=true`.

### 9.4. Code khuyến nghị

```python
from dnse_auto_bot import DNSEClientV2, OrderValidationError, DNSEAPIError

client = DNSEClientV2()

built = client.build_stock_order(
    symbol="HPG",
    side="NB",
    price=22.55,          # auto detect → 22550 VND, tick 50
    quantity=100,
    price_unit="auto",
)
print(built["payload"])
print(built["warnings"])

token_info = client.obtain_trading_token(send_otp=True, read_from_email=True)
trading_token = token_info["trading_token"]

result = client.place_stock_order(
    "HPG", "NB", 22.55, 100,
    trading_token=trading_token,
    price_unit="auto",
    allow_qmax_warning=False,
)
print(result["status"], result["body"])
```

Hoặc:

```python
result = client.place_stock_order(
    "HPG", "NB", 22.55, 100,
    obtain_token=True,          # send OTP + IMAP + create token
    price_unit="auto",
)
```

### 9.5. Kết quả test live (2026-08-04)

Suite precision: `python examples/order_flow.py` → **24/24 PASS**

**Sau nạp 500,000 VND — `python examples/trading_flow_live_test.py` → 38/38 PASS**

Symbol nhỏ: **HQC** LO mua sàn `2030 × 100` (≈ 203,000 VND) → hủy; cash còn 500,000.

| Hàm / bước | Kết quả live |
|------------|--------------|
| `get_balances` | 200, `availableCash=500000` trước/sau |
| `get_loan_packages` / `get_ppse` | 200, `qmaxBuy=246` @2030 |
| `obtain_trading_token` | 200 (IMAP OTP) |
| `place_stock_order` | 200, `Pending` / `PendingNew` |
| `get_orders` / detail / execution | 200 |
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
| Mã halt | client / 400 | not tradable / `CAN_NOT_PLACE_ORDER_ON_HALTED_SYMBOL` |
| Order id không tồn tại | 400 | `RESOURCE_NOT_FOUND` |
| Sửa lệnh ngoài phiên | 400 | `EDIT_ORDER_INVALID_SESSION` |
| Hủy lệnh đã final | 400 | `ORDER_CANCEL_STATUS_REJECTED` |
| `close_position` STOCK | 400 | `UNSUPPORTED_MARKET_TYPE` |

### 9.7. Cải tiến từ test này

- `OrderLimits.is_tradable` (không nhầm `NO_HALT`), warnings TFR/WFR
- `build_stock_order` chặn halt + cảnh báo qmax/lot/notional
- `place_stock_order` raise `DNSEAPIError` khi HTTP ≥ 400
- `modify_stock_order` / `cancel_stock_order` helpers

```bash
python examples/trading_flow_live_test.py
```

---

## 10. Phái sinh (DERIVATIVE / DVX / FIO)

Verified live (2026-08-04):

| Mục | Giá trị |
|-----|---------|
| Instruments | `get_instruments(security_group_id="FU", market_id="DVX")` → 8 HĐTL |
| Mã lệnh / PPSE / quote | **mã hợp đồng** `41I1G8000` (không dùng `VN30F1M` cho `post_order` — lỗi `STOCK_PRICE_UNDEFINED`) |
| OHLC / loanPackages | `symbol=VN30F1M` (symbolType), `bar_type=DERIVATIVE` |
| Giá | điểm chỉ số, tick **0.1**, lot **1** |
| Helpers V2 | `list_derivative_instruments`, `resolve_derivative_instrument`, `get_derivative_order_limits`, `build_derivative_order`, `place_derivative_order` |
| Facade bot | **`DerivativeTrading`** — chỉ cần `symbol="VN30F1M"` |
| Reject thiếu ký quỹ | `orderStatus=Rejected`, `error=PURCHASING_POWER_NOT_ENOUGH` |
| Ước ký quỹ VN30 | ~`price × 100_000 × initialRate` ≈ **35M+** VND / 1 HĐ |
| Exchange TP/SL | Nested `pnl-configs`; bot: `use_exchange_tp_sl=true` + GET verify |
| Soft-fail | `get_orders` / `get_positions` với `raise_on_error=False` trong snapshot/reconcile |

### `DerivativeTrading`

```python
from dnse_auto_bot import DerivativeTrading, RiskConfig

trader = DerivativeTrading(
    default_symbol="VN30F1M",
    risk=RiskConfig(max_quantity=1, require_affordable=True),
)
trader.ensure_trading_token()   # OTP email → trading token (không seed TRADING_TOKEN)
```

| Nhóm | Method |
|------|--------|
| Symbol | `resolve` / `contract_of` / `trading_of` / `list_instruments` |
| Auth | `ensure_trading_token` / `trading_token` |
| Market | `get_limits` / `get_quote` / `get_trade` / `get_last_price` / `get_ohlc` / `get_session` / `is_tradable` / `normalize_price` |
| Risk | `get_balances` / `get_ppse` / `can_afford` / `check_risk` / `get_loan_package_id` |
| Order | `build_order` / `place` / `buy` / `sell` / `modify` / `cancel` / `get_order` / `get_orders` / `wait_order` / `cancel_open_orders` |
| Position | `get_positions` / `get_position` / `get_position_by_id` / `set_tp_sl_position` / `get_tp_sl_position` / `close_position` / `flatten` |
| Bot | `snapshot` / `market_order_price` / `passive_order_price` |
| WS | `ws_connect` / `subscribe_quotes|trades|ohlc|orders|positions|…` |

```python
trader.buy(price=1915.5, quantity=1, symbol="VN30F1M")
trader.sell(price=1916.0, quantity=1)
trader.modify(order_id, price=1915.7)
trader.cancel(order_id)
trader.flatten("VN30F1M")
```

```bash
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
BOT_MODE=live python dnse_auto_bot/examples/derivative_auto_trade_bot.py
python dnse_auto_bot/examples/smc_full_bot_example.py verify
```

---

## 11. Examples

| File | Mô tả |
|------|--------|
| `examples/test_all_dnse_client_v2.py` | Live test REST + WS |
| `examples/basic_usage.py` | REST + WS ngắn |
| `examples/order_flow.py` | Precision tick/lot |
| `examples/place_order_recommended.py` | OTP email → token → order |
| `examples/trading_flow_live_test.py` | Place/modify/cancel + error matrix |
| `examples/probe_affordable_symbols.py` | Probe mã đủ sức mua |
| `dnse_auto_bot/examples/derivative_ema_strategy.py` | EMA + TP/SL preview |
| `dnse_auto_bot/examples/derivative_auto_trade_bot.py` | Bot engine paper/live/smoke |
| `dnse_auto_bot/examples/smc_full_bot_example.py` | SMC LQ→OB + verify |
| `dnse_auto_bot/examples/test_otp_email_token_flow.py` | Canonical OTP → token |
| `dnse_auto_bot/examples/test_set_tp_sl_position.py` | Nested pnl-configs + GET verify |
| `dnse_auto_bot/examples/check_derivative_affordability.py` | qmax / margin FU |
| `dnse_auto_bot/examples/dnse_upstream_smoke.py` | Smoke upstream SDK |
| `dnse_auto_bot/examples/dnse_reverify_all.py` | Re-verify surface |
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
```

---

## 12. Module liên quan

| Module | Vai trò |
|--------|---------|
| `dnse_auto_bot.sdk.trading.DerivativeTrading` | Domain layer trên V2 |
| `dnse_auto_bot.sdk.order_utils` | Tick/lot, IMAP OTP, `OrderValidationError` |
| `dnse_auto_bot.sdk.models` | Pydantic REST + stream (`typed=True`) |
| `dnse_auto_bot.sdk.resources` | `client.accounts` / `orders` / `positions` / `market` / `registration` |
| `dnse_auto_bot.sdk.hardened_ws.HardenedTradingClient` | Harden WS production |
| `dnse_auto_bot.sdk.errors` | `DNSEAPIError` hierarchy + `RateLimitInfo` |
| `dnse_sdk.dnse` | Transport chính thức (không sửa) |

---

## 13. Ghi chú vận hành

1. Ngoài giờ giao dịch, WS có thể **subscribe OK nhưng 0 tick** — không phải lỗi auth.
2. `get_trades` / `get_quotes` / `get_foreign_trading` cần giới hạn time range (~1h đã verify).
3. Đặt/sửa/hủy lệnh **bắt buộc** trading token từ OTP hợp lệ (`otp_type="email_otp"`).
4. Giá market (display) ≠ giá order (VND): dùng `normalize_order_price` / `build_stock_order`.
5. Đọc OTP email cần `EMAIL_ADDRESS` + `EMAIL_PASSWORD` (IMAP) trong `.env`.
6. Sửa lệnh chỉ hợp lệ trong phiên liên tục — ngoài phiên: `EDIT_ORDER_INVALID_SESSION`.
7. Raw `post_order` có thể nhận odd-lot; **luôn** dùng `place_stock_order` để chặn lot/tick/halt.
8. `close_position` chỉ cho `DERIVATIVE`; đóng vị thế cổ phiếu = lệnh bán `NS`.
9. Hàm broker vẫn expose trong V2; key retail nhận lỗi đã document.
10. Lệnh phái sinh dùng **mã hợp đồng** (`41I1…`); OHLC dùng `symbolType` (`VN30F1M`) — `DerivativeTrading` xử lý giúp.
11. Live fill 1 HĐ VN30 thường cần ~35–40M `remainSecure` (`qmax≥1`); 500k chỉ đủ paper/OTP/route test.
12. Exchange TP/SL: POST nested body rồi GET verify; bot đánh dấu OK chỉ khi verify thành công.
13. Soft-fail `get_orders`/`get_positions` trong bot dài hạn — HTTP 400 tạm không kill eval loop.
14. HTTP 429: V2 retry tự động; xem `client.last_rate_limit`.
15. Catalog method / chữ ký mới nhất: **[dnse_api.vi.md](dnse_api.vi.md)**.
