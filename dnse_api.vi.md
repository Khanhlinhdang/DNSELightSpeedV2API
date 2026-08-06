# Tham chiếu API DNSEClientV2

Facade cấp cao trên SDK OpenAPI chính thức của DNSE (`dnse_sdk.dnse`).  
Mã nguồn: [`dnse_auto_bot/sdk/client.py`](dnse_auto_bot/sdk/client.py).  
Bản tiếng Anh: [`dnse_api.md`](dnse_api.md).

**Kiểu trả về (REST):** `(status_code: int, body)` — `body` thường là `dict`/`list` (hoặc `None` khi `dry_run`).  
Truyền `typed=True` trên resource facade để nhận model Pydantic thay vì dict.

**Credentials:** `api-key` / `secret-key` từ constructor hoặc file `.env` của repo.

```python
from dnse_auto_bot import DNSEClientV2

client = DNSEClientV2(raise_on_error=False)
status, accounts = client.get_accounts()
```

---

## Bản đồ tính năng

| Nhóm | Nội dung |
|------|----------|
| Tài khoản | Hồ sơ NĐT, tiểu khoản, số dư (stock/derivative/bond/egg), gói vay, PPSE |
| Auth / token | OTP email, đọc OTP qua IMAP, lưu trading token + tự gắn header khi mutation |
| Giao dịch cổ phiếu | Trần/sàn/tick/lot, chuẩn hóa, build/đặt/sửa/hủy |
| Giao dịch phái sinh | Resolve mã (`VN30F1M`), limits, build/đặt, đóng vị thế, cấu hình TP/SL |
| Lệnh / lịch sử | Sổ lệnh phân trang, chi tiết, khớp lệnh, lịch sử, corporate action |
| Vị thế | Danh sách / theo id |
| Market data REST | Instruments, secdef, quote/trade, OHLC, giá dự kiến, khối ngoại, phiên, ngày làm việc |
| Broker | Danh sách care-by, WS lệnh/vị thế khách (chỉ TK broker) |
| WebSocket | Client harden (reconnect gần unlimited, PONG keepalive, xoay phiên ~7h) + kênh market/private |
| DX bổ sung | Namespace resource (`client.accounts`…), model typed opt-in, sanitize JSON `metadata`, retry 429, phân loại lỗi |

Transport luôn là **`dnse_sdk`**. Không dùng package vendor `dnse_pydantic` (đã gỡ).

---

## Constructor & cấu hình

### `DNSEClientV2(...)`

| Tham số | Mặc định | Ghi chú |
|---------|----------|---------|
| `api_key` / `api_secret` | từ `.env` | Bắt buộc |
| `base_url` | `https://openapi.dnse.com.vn` | REST |
| `ws_url` | `wss://ws-openapi.dnse.com.vn` | Cổng WebSocket |
| `api_version` | mặc định SDK (`2026-07-23`) | Header `version` |
| `env_file` | `.env` của repo | Đường dẫn tùy chọn |
| `ws_encoding` | `json` | hoặc `msgpack` |
| `parse_json` | `True` | Sanitize + parse body dạng chuỗi |
| `raise_on_error` | `False` | Ném `DNSEAPIError` khi HTTP ≥ 400 |
| `max_http_retries` | `3` | Retry khi HTTP 429 |

---

## Property & trading token

| Thành viên | Mô tả |
|------------|--------|
| `rest` | `DNSEClient` gốc từ `dnse_sdk` |
| `ws` | `HardenedTradingClient` sau `ws_connect`, ngược lại `None` |
| `ws_is_connected` / `ws_is_healthy` | Trạng thái kết nối / heartbeat |
| `accounts` / `orders` / `positions` / `market` / `registration` | Facade resource (xem bên dưới) |
| `trading_token` | Trading token đang lưu |
| `last_rate_limit` | `RateLimitInfo` parse gần nhất (nếu có) |
| `set_trading_token(token)` | Lưu token cho các lệnh mutation |
| `clear_trading_token()` | Xóa token đã lưu |

Các mutation (`post_order`, `put_order`, `cancel_order`, `close_position`, POST PnL) lấy token theo thứ tự: tham số tường minh → `set_trading_token` → biến môi trường `TRADING_TOKEN`.

---

## Resource facade (opt-in `typed=True`)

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
- `send_otp()` / `verify_otp(otp, *, store_token=True)` — lưu trading token khi thành công

---

## Helper tài khoản

| Method | Mô tả |
|--------|--------|
| `get_accounts(dry_run=False)` | NĐT + danh sách tiểu khoản |
| `default_account_no(refresh=False)` | `accounts[0].id` đầu tiên |
| `investor_id(refresh=False)` | Từ cache accounts |
| `custody_code(refresh=False)` | Từ cache accounts |
| `get_balances(account_no=None, dry_run=False)` | Tiền / ký quỹ theo sản phẩm |
| `get_loan_packages(account_no=None, market_type="STOCK", symbol=None, dry_run=False)` | Gói vay margin |
| `get_ppse(account_no=None, market_type="STOCK", symbol, price, loan_package_id, dry_run=False)` | Sức mua / sức bán trước khi đặt |

---

## Auth / trading token

| Method | Mô tả |
|--------|--------|
| `send_email_otp(dry_run=False)` | Gửi OTP qua email đăng ký |
| `create_trading_token(passcode, otp_type="email", dry_run=False)` | Đổi OTP lấy trading token |
| `read_email_otp(...)` | Đọc OTP 6 số qua IMAP (`EMAIL_ADDRESS` / `EMAIL_PASSWORD`) |
| `obtain_trading_token(...)` | Luồng đủ: gửi → IMAP → tạo (+ tùy chọn `set_trading_token`) |

---

## Lệnh (API thô + helper cổ phiếu)

| Method | Mô tả |
|--------|--------|
| `get_orders(..., page_index=0, page_size=50, ...)` | Sổ lệnh trong ngày (phân trang) |
| `get_order_detail(order_id, ...)` | Chi tiết một lệnh |
| `get_execution_detail(order_id, ...)` | Chi tiết khớp lệnh |
| `get_order_history(..., from_date, to_date, ...)` | Lịch sử theo `YYYY-MM-DD` |
| `get_corporate_action_history(...)` | Lịch sử quyền / corporate action |
| `post_order(payload, trading_token=None, market_type="STOCK", order_category="NORMAL", account_no=None, dry_run=False)` | Đặt lệnh (`POST /accounts/{accountNo}/orders`) |
| `put_order(order_id, payload, ...)` | Sửa lệnh |
| `cancel_order(order_id, ...)` | Hủy lệnh |
| `get_order_limits(symbol, board_id="G1")` | Trần/sàn/tick/lot từ secdef |
| `normalize_order_price` / `normalize_order_quantity` | Chuẩn hóa precision HOSE |
| `build_stock_order(symbol, side, price, quantity, ...)` | Payload cổ phiếu đã chuẩn hóa |
| `place_stock_order(...)` | Build + token + `post_order` |
| `modify_stock_order(order_id, ...)` | Chuẩn hóa + `put_order` |
| `cancel_stock_order(order_id, ...)` | Hủy kèm lỗi rõ ràng |

---

## Vị thế & PnL (TP/SL)

| Method | Mô tả |
|--------|--------|
| `get_positions(account_no=None, market_type="STOCK", dry_run=False)` | Danh sách vị thế mở |
| `get_position_by_id(position_id, market_type="STOCK", dry_run=False)` | Một vị thế theo id |
| `get_close_price(symbol, board_id=None, dry_run=False)` | Giá đóng cửa / tham chiếu |
| `close_position(position_id, trading_token=None, market_type="DERIVATIVE", dry_run=False)` | Đóng vị thế phái sinh |
| `get_pnl_configs_position` / `get_position_pnl_configs` | GET cấu hình TP/SL |
| `post_pnl_configs_position` / `post_position_pnl_configs` | POST cấu hình TP/SL |
| `set_tp_sl_position(position_id, ...)` | Cài TP/SL + tùy chọn verify bằng GET |
| `build_pnl_config_body(...)` | Body nested OpenAPI cho TP/SL |
| `pnl_config_matches(expected, actual)` | So POST intent với kết quả GET |

---

## Helper phái sinh

| Method | Mô tả |
|--------|--------|
| `list_derivative_instruments(...)` | HĐTL niêm yết (FU / DVX) |
| `resolve_derivative_instrument(symbol)` | `VN30F1M` ↔ mã hợp đồng sàn |
| `get_derivative_order_limits(symbol, board_id="G1")` | Giá điểm, tick 0.1, lot 1 |
| `build_derivative_order(...)` | Payload phái sinh đã chuẩn hóa |
| `place_derivative_order(...)` | Build + token + `post_order(DERIVATIVE)` |

---

## Market data (REST)

| Method | Mô tả |
|--------|--------|
| `get_list_care_by(dry_run=False)` | Tài khoản care-by (broker) |
| `get_instruments(...)` | Metadata mã |
| `list_stock_instruments(...)` | Cổ phiếu phân trang (`ST`) |
| `get_security_definition(symbol, board_id=None, dry_run=False)` | Niêm yết / biên độ |
| `get_latest_trade` / `get_latest_quote` | Tick / BBO gần nhất |
| `get_trades` / `get_quotes` | Lịch sử (unix `from_date`/`to_date`) |
| `get_expected_price(...)` | Giá dự khớp ATO/ATC (changelog 2026-08-06) |
| `get_foreign_trading(...)` | Lịch sử khối ngoại |
| `get_ohlc(bar_type, query=None, dry_run=False)` | OHLC lịch sử |
| `get_working_dates(dry_run=False)` | Ngày làm việc sàn |
| `get_lastest_session` / `get_trading_session` | Phiên giao dịch hiện tại |

---

## WebSocket

Cần `await client.ws_connect()` (hoặc `async with DNSEClientV2()`).

| Method | Mô tả |
|--------|--------|
| `ws_connect(encoding=None, ...)` | Kết nối + HMAC auth (`HardenedTradingClient`) |
| `ws_disconnect()` | Ngắt kết nối |
| `on(event, handler)` / `queue(event)` | Callback / hàng đợi asyncio |
| `unsubscribe(channel, symbols)` | Hủy subscribe kênh |

### Kênh market

| Method | Kênh / ghi chú |
|--------|----------------|
| `subscribe_trades(symbols, on_trade=None, board_id="G1", *, typed=False)` | `tick.{board}` → `StreamTrade` nếu typed |
| `subscribe_trade_extra(...)` | `tick_extra` |
| `subscribe_quotes(..., *, typed=False)` | `top_price` → `StreamQuote` |
| `subscribe_ohlc(..., resolution="1", *, typed=False)` | Nến đang chạy → `StreamOhlc` |
| `subscribe_ohlc_closed(..., *, typed=False)` | Nến đã đóng → `StreamOhlc` |
| `subscribe_sec_def(...)` | Security definition |
| `subscribe_expected_price(..., *, typed=False)` | ATO/ATC → `StreamExpectedPrice` |
| `subscribe_foreign_trading(...)` | Khối ngoại |
| `subscribe_market_index(market_index, ...)` | Ví dụ `VNINDEX`, `VN30` |
| `subscribe_estimated_market_index(...)` | Chỉ số ước tính |
| `subscribe_session(..., *, typed=False)` | Trạng thái phiên → `StreamSession` |

### Kênh private / broker

| Method | Ghi chú |
|--------|---------|
| `subscribe_order_event(market_type="STOCK", *, typed=False)` | Lệnh của TK → `StreamOrder` |
| `subscribe_position_event(..., *, typed=False)` | Vị thế của TK → `StreamPosition` |
| `subscribe_broker_order_event(investor_id=None, ...)` | Chỉ tài khoản broker |
| `subscribe_broker_position_event(...)` | Chỉ tài khoản broker |
| `subscribe_orders` / `subscribe_positions` / `subscribe_account` | Kênh legacy (hỗ trợ `typed=`) |

---

## Lỗi

Từ [`dnse_auto_bot/sdk/errors.py`](dnse_auto_bot/sdk/errors.py):

- `DNSEAPIError` — lớp cơ sở
- `DNSEAuthError` — 401/403
- `DNSERateLimitError` — 429 (+ `retry_after`, `rate_limit_info`)
- `DNSESessionExpiredError` — trading token hết hạn / không hợp lệ

`_call` retry HTTP 429 tối đa `max_http_retries` lần. Body dạng chuỗi được sanitize nếu `metadata` JSON hỏng trước khi `json.loads`.

---

## Module liên quan (không phải DNSEClientV2 nhưng dùng cùng)

| Module | Vai trò |
|--------|---------|
| `dnse_auto_bot.sdk.trading.DerivativeTrading` | Tầng domain trên V2 |
| `dnse_auto_bot.sdk.order_utils` | Tick/lot, helper OTP |
| `dnse_auto_bot.sdk.models` | Model Pydantic request/response + stream |
| `dnse_auto_bot.sdk.hardened_ws.HardenedTradingClient` | Harden WS production |
| `dnse_sdk.dnse` | Transport chính thức (không sửa) |
