# DNSE OpenAPI Python SDK

> Bản tiếng Việt · [English README](README.md) · [Tutorial dnse_auto_bot](dnse_auto_bot_tutorial.md)

SDK Python chính thức để tích hợp DNSE OpenAPI — REST giao dịch, dữ liệu thị trường, API môi giới, WebSocket realtime, và các helper tự động giao dịch phái sinh.

## Mục lục

- [Tổng quan](#tổng-quan)
- [Cấu trúc dự án](#cấu-trúc-dự-án)
- [Bắt đầu nhanh](#bắt-đầu-nhanh)
- [Biến môi trường](#biến-môi-trường)
- [DNSEClientV2](#dnseclientv2)
- [Luồng lệnh cổ phiếu](#luồng-lệnh-cổ-phiếu)
- [DerivativeTrading](#derivativetrading)
- [Danh mục method DNSEClientV2](#danh-mục-method-dnseclientv2)
- [WebSocket](#websocket)
- [Ví dụ chạy thử](#ví-dụ-chạy-thử)
- [Ghi chú giá & độ chính xác](#ghi-chú-giá--độ-chính-xác)
- [Cài đặt](#cài-đặt)
- [Dùng SDK tầng thấp](#dùng-sdk-tầng-thấp)
- [Dry run](#dry-run)
- [Tài liệu API đầy đủ](#tài-liệu-api-đầy-đủ)

---

## Tổng quan

DNSE OpenAPI là nền tảng giao dịch API-first cho môi giới, đặt lệnh, ký quỹ và dữ liệu thị trường.

Repository này cung cấp:

| Tầng | Module | Vai trò |
|------|--------|---------|
| REST tầng thấp | `dnse.api.DNSEClient` | Gọi HTTP đã ký |
| WS tầng thấp | `dnse.websocket.TradingClient` | Kênh realtime |
| Facade cao cấp | `dnse_auto_bot.sdk.DNSEClientV2` | **Khuyến nghị** — REST + WS + helper cổ phiếu/phái sinh |
| Độ chính xác lệnh | `dnse_auto_bot.sdk.order_utils` | Tick/lot, OTP IMAP, giới hạn cổ phiếu & phái sinh |
| Engine | `dnse_auto_bot.engine` | Config, registry strategy, bot đa mã, paper/backtest, alerts/metrics |
| Gói bot phái sinh | `dnse_auto_bot` | Re-export công khai của SDK + engine |

---

## Cấu trúc dự án

```text
dnse/                         # SDK DNSE chính thức (api + websocket)
dnse_auto_bot/
  sdk/                        # DNSEClientV2, order_utils, DerivativeTrading (nâng cấp độc lập)
  engine/                     # config, registry, bot, execution, paper, backtest, alerts, metrics, tokens
  strategies/                 # factory strategy @register (ema, hold, …)
  configs/default.json        # Config bot theo phiên bản
  tests/                      # Unit test (paper/backtest, registry, config)
  strategy.py / risk.py       # Hợp đồng strategy + rủi ro danh mục
  examples/                   # CLI chạy bot
dnse-documents-api.md         # Tài liệu API đã kiểm chứng live
examples/                     # Script cổ phiếu / suite V2
trading-api/ …                # Sample REST / WS thô
```

---

## Bắt đầu nhanh

### 1. `.env`

Sao chép template (không chứa secret) rồi điền khóa của bạn:

```console
cp .env.example .env
```

Các khóa tối thiểu:

```env
api-key=YOUR_API_KEY
secret-key=YOUR_API_SECRET

# Tùy chọn — bắt buộc nếu muốn OTP tự động / đặt lệnh
EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=your_gmail_app_password
IMAP_HOST=imap.gmail.com
```

Tham số bot mặc định (paper, EMA, VN30F1M, …) cũng nằm trong `.env.example`.  
Tra cứu đầy đủ: [Biến môi trường](#biến-môi-trường).  
**Không commit `.env`** (đã gitignore). Chỉ commit / chia sẻ `.env.example`.

### 2. Dependencies

```console
pip install urllib3 websockets certifi python-dotenv msgpack
```

### 3. Lời gọi đầu tiên

```python
from dnse_auto_bot import DNSEClientV2

client = DNSEClientV2()  # đọc .env
status, accounts = client.get_accounts()
status, quote = client.get_latest_quote("HPG", board_id="G1")
print(status, accounts, quote)
```

### 4. Facade bot phái sinh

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

## Biến môi trường

Template: [`.env.example`](.env.example) → copy thành `.env` và điền secret.  
JSON engine (`dnse_auto_bot/configs/default.json`) là nền; **mọi biến env được set bên dưới sẽ ghi đè** config khi `load_config(apply_env=True)`.

### Credential DNSE API

| Biến | Bắt buộc | Mặc định | Mô tả |
|------|----------|----------|-------|
| `api-key` | **Có** | — | Khóa DNSE OpenAPI. Alias: `API_KEY`, `DNSE_API_KEY` |
| `secret-key` | **Có** | — | Secret DNSE OpenAPI. Alias: `SECRET_KEY`, `DNSE_API_SECRET`, `api-secret` |

### Email OTP / IMAP (trading token)

| Biến | Bắt buộc | Mặc định | Mô tả |
|------|----------|----------|-------|
| `EMAIL_ADDRESS` | Cho OTP tự động | — | Hộp thư nhận OTP DNSE. Alias: `IMAP_USER` |
| `EMAIL_PASSWORD` | Cho OTP tự động | — | Mật khẩu IMAP / Gmail **App Password**. Alias: `EMAIL_APP_PASSWORD`, `IMAP_PASSWORD` |
| `IMAP_HOST` | Không | `imap.gmail.com` | Host IMAP |
| `IMAP_PORT` | Không | `993` | Cổng IMAP SSL |
| `TEST_SEND_EMAIL_OTP` | Không | — | `1` = suite test được phép gọi `send_email_otp` |
| `TRADING_TOKEN` | Không | — | Tái sử dụng trading token (bỏ OTP đến khi hết hạn / bị từ chối) |
| `TRADING_OTP` / `DNSE_OTP` | Không | — | Dán OTP thủ công thay vì đọc IMAP |
| `SKIP_TOKEN` | Không | `0` | `1` = bot bỏ qua `ensure_trading_token` / OTP (paper/dev) |

### Bot tự động phái sinh

| Biến | Bắt buộc | Mặc định | Mô tả |
|------|----------|----------|-------|
| `BOT_CONFIG` | Không | `dnse_auto_bot/configs/default.json` | Đường dẫn JSON config engine |
| `BOT_MODE` | Không | từ JSON (`paper`) | `paper` \| `live` \| `smoke` \| `forever` (`forever` → live + `run_forever`) |
| `DERIV_SYMBOL` | Không | từ JSON | `symbolType` phái sinh (vd. `VN30F1M`). Thay `symbols` trong config bằng một mã |
| `BOT_STRATEGY` | Không | `ema` | Tên trong registry: `ema`, `hold`, hoặc `@register(...)` tùy chỉnh |
| `EMA_FAST` | Không | `9` | Chu kỳ EMA nhanh (khi dùng EMA) |
| `EMA_SLOW` | Không | `21` | Chu kỳ EMA chậm |
| `OHLC_RESOLUTION` | Không | `5` | Khung nến (phút dạng chuỗi: `1`, `5`, `15`, …) áp dụng mọi mã |
| `OHLC_LOOKBACK_DAYS` | Không | `5` | Số ngày lịch sử OHLC cho context strategy |
| `BOT_RISK_PROFILE` | Không | `balanced` | `conservative` \| `balanced` \| `aggressive` \| `fixed_qty` \| `custom` |
| `BOT_QTY` | Không | theo profile | Khối lượng lệnh mặc định (CLI / ghi đè risk) |
| `BOT_MAX_QTY` | Không | theo profile | Khối lượng tối đa mỗi lệnh |
| `BOT_REQUIRE_AFFORDABLE` | Không | `1` | `0` = vẫn đặt lệnh khi `qmax=0` (**nguy hiểm**) |
| `BOT_POLL_SECONDS` | Không | `60` | Giây giữa các vòng đánh giá |
| `BOT_MAX_LOOPS` | Không | `1` | Số vòng `bot.run()` đồng bộ (`run_forever` bỏ qua) |
| `BOT_ENABLE_WS` | Không | `1` | `0` = chỉ REST (không WebSocket) |
| `BOT_WS_MAX_RETRIES` | Không | `0` | Số lần reconnect WS; `0` = không giới hạn |
| `BOT_INSTANCE_LOCK` | Không | `1` | `0` = tắt khóa một instance `runtime/bot.lock` |
| `BOT_EXECUTION_WORKERS` | Không | `1` | Số worker pipeline thực thi async (`run_forever`) |
| `BOT_AGGRESSIVE_TICKS` | Không | `0` | Offset tick khi dựng giá LO kiểu aggressive |
| `BOT_PASSIVE` | Không | `0` | `1` = dùng giá bid/ask thụ động thay vì aggressive |
| `BOT_PAPER_SLIPPAGE_TICKS` | Không | `0` | Slippage mô phỏng (tick) ở chế độ paper |

### Cảnh báo (alerts)

| Biến | Bắt buộc | Mặc định | Mô tả |
|------|----------|----------|-------|
| `ALERTS_ENABLED` | Không | `1` | `0` = chỉ ghi log, không gửi Telegram/Discord |
| `ALERTS_MIN_LEVEL` | Không | `warning` | Mức tối thiểu: `debug` \| `info` \| `warning` \| `error` \| `critical` |
| `TELEGRAM_BOT_TOKEN` | Không | — | Token BotFather Telegram |
| `TELEGRAM_CHAT_ID` | Không | — | ID chat / kênh nhận tin |
| `DISCORD_WEBHOOK_URL` | Không | — | URL webhook Discord |

### Script ví dụ & SDK tầng thấp

| Biến | Dùng bởi | Mô tả |
|------|----------|-------|
| `SKIP_LIVE_ORDER` | `derivative_ema_strategy.py` | `1` = chỉ kiểm tra tín hiệu/tài khoản (không OTP / không lệnh) |
| `FORCE_DERIV_ORDER` | `derivative_ema_strategy.py` | `1` = vẫn `post_order` khi `qmax < 1` |
| `DERIV_QTY` | `derivative_ema_strategy.py` | Khối lượng cho ví dụ đó (mặc định `1`) |
| `RUN_LIVE_ORDER_FLOW` | `examples/order_flow.py` | `1` = cho phép luồng lệnh cổ phiếu live |
| `ORDER_SYMBOL` / `ORDER_SIDE` / `ORDER_PRICE` / `ORDER_QTY` | `examples/place_order_recommended.py` | Tham số lệnh demo cổ phiếu |
| `DEBUG` | `dnse.api` | `true` = log HTTP signing / debug chi tiết |
| `DNSE_API_VERSION` | `dnse.api` | Ghi đè header phiên bản API |
| `DATE_HEADER` | `dnse.api` | Ghi đè tên header ngày (mặc định `Date`) |

### Profile khởi động khuyến nghị

**Paper an toàn (không OTP, không WS):**

```env
BOT_MODE=paper
SKIP_TOKEN=1
BOT_ENABLE_WS=0
BOT_MAX_LOOPS=1
SKIP_LIVE_ORDER=1
```

**Live forever (cần ký quỹ + IMAP hoặc TRADING_TOKEN):**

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

`DNSEClientV2` (`dnse_auto_bot.sdk.client`) là **điểm vào cao cấp được khuyến nghị**.

**Mục đích**

- Một class cho REST + WebSocket
- Đọc `api-key` / `secret-key` từ `.env`
- Tự resolve `account_no` / `investor_id` từ `get_accounts`
- Parse JSON; tùy chọn ném `DNSEAPIError` khi `raise_on_error=True`
- Helper lệnh cổ phiếu (tick/lot/OTP) và phái sinh

**Nhóm tính năng**

| Nhóm | Khả năng |
|------|----------|
| Tài khoản | `get_accounts`, `default_account_no`, `investor_id`, `custody_code`, `get_balances` |
| Trading REST | gói vay, PPSE, lệnh, chi tiết/lịch sử lệnh, khớp, vị thế, giá đóng, quyền |
| Auth / token | `send_email_otp`, `create_trading_token`, `read_email_otp`, `obtain_trading_token` |
| Luồng lệnh cổ phiếu | `get_order_limits`, `normalize_order_*`, `build_stock_order`, `place/modify/cancel_stock_order` |
| Helper phái sinh | `list_derivative_instruments`, `resolve_derivative_instrument`, `get_derivative_order_limits`, `build/place_derivative_order` |
| Lệnh thô | `post_order`, `put_order`, `cancel_order`, `close_position` |
| Market data | instruments, secdef, trade & quote mới/lịch sử, khối ngoại, OHLC, ngày làm việc, phiên |
| Broker | `get_list_care_by` (cần quyền broker) |
| WebSocket | đủ kênh market + private (xem [WebSocket](#websocket)) |

```python
from dnse_auto_bot import DNSEClientV2, DNSEAPIError

client = DNSEClientV2(raise_on_error=True)
try:
    client.get_order_detail(order_id="1")
except DNSEAPIError as e:
    print(e.status, e.code, e.body)
```

---

## Luồng lệnh cổ phiếu

Helper trong `DNSEClientV2` + `dnse_auto_bot.sdk.order_utils` cho cổ phiếu HOSE.

| Method | Mô tả |
|--------|-------|
| `get_order_limits(symbol)` | Sàn / trần / tick / lot từ secdef |
| `normalize_order_price` | Display ↔ VND, căn tick, kẹp biên độ |
| `normalize_order_quantity` | Căn lot (mặc định 100) |
| `build_stock_order` | Dựng payload đã validate + cảnh báo PPSE |
| `obtain_trading_token` | Gửi OTP email → đọc IMAP → trading token |
| `place_stock_order` | Pipeline đặt lệnh đầy đủ |
| `modify_stock_order` / `cancel_stock_order` | Sửa / hủy kèm bọc lỗi |

```python
client = DNSEClientV2()
result = client.place_stock_order(
    "HQC",
    side="NB",
    price=2.03,          # display hoặc VND (tự nhận)
    quantity=100,
    obtain_token=True,   # OTP qua email
)
print(result["order_id"], result["warnings"])
```

**Đơn vị giá (cổ phiếu)**

| Nguồn | Đơn vị | Ví dụ HPG |
|-------|--------|-----------|
| Market data / secdef | Display (nghìn đồng) | `22.55` |
| Order / PPSE API | VND (đồng) | `22550` |

Tick HOSE (VND): `<10k → 10`, `<50k → 50`, `≥50k → 100`. Lot G1: **100**.

---

## DerivativeTrading

`DerivativeTrading` (`dnse_auto_bot.sdk.trading`) là **facade khuyến nghị cho bot tự động giao dịch phái sinh**.

### Vì sao cần lớp này

DNSE dùng hai dạng mã cho futures:

| Trường hợp dùng | Dạng mã | Ví dụ |
|-----------------|---------|-------|
| Lệnh, PPSE, quote/trade mới, secdef | **Mã hợp đồng** | `41I1G8000` |
| OHLC REST, query loanPackages, nhiều WS OHLC | **symbolType** | `VN30F1M` |

Với `DerivativeTrading`, bạn chỉ truyền `symbol="VN30F1M"` — lớp này tự resolve và chọn đúng mã.

### Khởi tạo

```python
from dnse_auto_bot import DerivativeTrading, RiskConfig

trader = DerivativeTrading(
    default_symbol="VN30F1M",
    risk=RiskConfig(
        max_quantity=1,
        default_quantity=1,
        require_affordable=True,  # chặn place nếu qmax < qty
        dry_run=False,
    ),
)
```

### Danh mục tính năng

#### Mã giao dịch

| Method | Mô tả |
|--------|-------|
| `resolve(symbol)` | `VN30F1M` / `41I1G8000` → `ResolvedSymbol` (có cache) |
| `contract_of(symbol)` | Mã hợp đồng sàn |
| `trading_of(symbol)` | symbolType thân thiện |
| `list_instruments(enrich_quotes=True)` | Toàn bộ FU/DVX + quote tùy chọn |

#### Auth

| Method | Mô tả |
|--------|-------|
| `ensure_trading_token(...)` | OTP email → trading token (hoặc tái dùng `TRADING_TOKEN`) |
| `trading_token` | Lấy / gán token hiện tại |

#### Dữ liệu thị trường

| Method | Mô tả |
|--------|-------|
| `get_limits(symbol)` | Sàn / trần / tick `0.1` / lot `1` |
| `normalize_price(price, symbol)` | Căn tick phái sinh + biên độ |
| `get_quote(symbol)` | BBO (`bid` / `ask`) |
| `get_trade(symbol)` | Khớp gần nhất |
| `get_last_price(symbol)` | Giá cuối tốt nhất có sẵn |
| `get_ohlc(symbol, resolution, lookback_days)` | Nến lịch sử (`DERIVATIVE`) |
| `get_session()` | Phiên FIO |
| `is_tradable(symbol)` | Kiểm tra halt / hạn chế |

#### Rủi ro / tài khoản

| Method | Mô tả |
|--------|-------|
| `get_balances()` | `remainSecure`, `usedSecure`, … |
| `get_loan_package_id(symbol)` | Gói vay phái sinh (cache) |
| `get_ppse(symbol, price)` | `qmaxBuy` / `qmaxSell` |
| `can_afford(side, qty, symbol, price)` | Kiểm tra sức mua |
| `check_risk(side, qty, ...)` | Danh sách cổng rủi ro cứng |

#### Lệnh

| Method | Mô tả |
|--------|-------|
| `build_order(side, price, qty, symbol)` | Dựng payload (luôn dùng mã hợp đồng) |
| `place` / `buy` / `sell` | Đặt LO (NB/NS) |
| `modify(order_id, price=, quantity=)` | Sửa lệnh |
| `cancel(order_id)` | Hủy một lệnh |
| `get_order` / `get_orders` | Chi tiết / sổ lệnh |
| `wait_order(order_id, timeout=)` | Poll đến trạng thái kết thúc |
| `cancel_open_orders(symbol=)` | Hủy lệnh đang mở |

#### Vị thế

| Method | Mô tả |
|--------|-------|
| `get_positions()` | Toàn bộ vị thế phái sinh |
| `get_position(symbol)` | Vị thế một mã |
| `get_position_by_id(id)` | Chi tiết theo id |
| `close_position(id)` | Đóng theo id |
| `flatten(symbol=)` | Đóng hết (lọc tùy chọn) |

#### Helper cho bot

| Method | Mô tả |
|--------|-------|
| `snapshot(symbol)` | Snapshot một lần: limits, quote, PPSE, session, positions, orders |
| `market_order_price(side, ...)` | Gợi ý LO gần thị trường |
| `passive_order_price(side, ...)` | Sàn/trần (smoke API an toàn) |
| `events` | Nhật ký sự kiện nội bộ |

#### WebSocket (tự resolve mã)

| Method | Mô tả |
|--------|-------|
| `ws_connect` / `ws_disconnect` | Vòng đời kết nối |
| `subscribe_quotes` / `subscribe_trades` | Mã hợp đồng |
| `subscribe_ohlc` | symbolType (`VN30F1M`) |
| `subscribe_orders` / `subscribe_positions` | Private |
| `subscribe_order_event` / `subscribe_position_event` | Sự kiện private |

### Ví dụ sử dụng

```python
trader = DerivativeTrading(default_symbol="VN30F1M")
trader.ensure_trading_token()

# Đặt lệnh chỉ với mã thân thiện
trader.buy(price=1915.5, quantity=1, symbol="VN30F1M")
trader.sell(price=1916.0, quantity=1)  # dùng default_symbol

# Quản lý
orders = trader.get_orders()
trader.modify(order_id, price=1915.7)
trader.cancel(order_id)
trader.flatten("VN30F1M")
```

### Futures đang niêm yết (mẫu live)

| symbolType | Hợp đồng | Tên |
|------------|----------|-----|
| VN30F1M | 41I1G8000 | HĐTL VN30 1 tháng |
| VN30F2M | 41I1G9000 | HĐTL VN30 2 tháng |
| VN30F1Q | 41I1GC000 | HĐTL VN30 1 quý |
| VN30F2Q | 41I1H3000 | HĐTL VN30 2 quý |
| V100F1M | 41I2G8000 | HĐTL VN100 1 tháng |
| V100F2M | 41I2G9000 | HĐTL VN100 2 tháng |
| V100F1Q | 41I2GC000 | HĐTL VN100 1 quý |
| V100F2Q | 41I2H3000 | HĐTL VN100 2 quý |

**Độ chính xác phái sinh:** điểm chỉ số, tick **0.1**, lot **1**.  
Ký quỹ ban đầu VN30 điển hình ≈ `giá × 100_000 × initialRate` (~35 triệu+ VND / hợp đồng).

---

## Danh mục method DNSEClientV2

### Account & trading REST

| Method | Ghi chú |
|--------|---------|
| `get_accounts` | Nhà đầu tư + tiểu khoản |
| `get_balances` | Tiền cổ phiếu + secure phái sinh |
| `get_loan_packages(market_type, symbol)` | `STOCK` / `DERIVATIVE` |
| `get_ppse(...)` | Sức mua / bán |
| `get_orders` / `get_order_detail` / `get_order_history` | Sổ lệnh |
| `get_execution_detail` | Khớp lệnh |
| `get_positions` / `get_position_by_id` | `STOCK` \| `DERIVATIVE` |
| `get_close_price` | Giá đóng / tham chiếu |
| `get_corporate_action_history` | Quyền / sự kiện doanh nghiệp |
| `send_email_otp` / `create_trading_token` | Auth giao dịch |
| `post_order` / `put_order` / `cancel_order` | CRUD lệnh thô |
| `close_position` | **Chỉ DERIVATIVE** |

### Market data REST

| Method | Ghi chú |
|--------|---------|
| `get_instruments` | Lọc theo symbol / market / group / index |
| `get_security_definition` | Biên độ, cờ halt |
| `get_latest_trade` / `get_latest_quote` | Tick / BBO mới nhất |
| `get_trades` / `get_quotes` / `get_foreign_trading` | Lịch sử (giới hạn khoảng thời gian) |
| `get_ohlc(bar_type, query)` | `STOCK` / `DERIVATIVE` |
| `get_working_dates` | Lịch ngày làm việc |
| `get_lastest_session` / `get_trading_session` | Phiên (alias) |
| `get_list_care_by` | Chỉ broker |

### Helper cổ phiếu

| Method | Ghi chú |
|--------|---------|
| `get_order_limits` | Từ secdef |
| `normalize_order_price` / `normalize_order_quantity` | Độ chính xác |
| `build_stock_order` | Payload + PPSE |
| `read_email_otp` / `obtain_trading_token` | OTP IMAP |
| `place_stock_order` / `modify_stock_order` / `cancel_stock_order` | Luồng đầy đủ |

### Helper phái sinh (trên V2)

| Method | Ghi chú |
|--------|---------|
| `list_derivative_instruments` | Danh sách FU / DVX |
| `resolve_derivative_instrument` | Map symbolType ↔ hợp đồng |
| `get_derivative_order_limits` | Điểm / tick 0.1 / lot 1 |
| `build_derivative_order` / `place_derivative_order` | Ưu tiên mã hợp đồng trong payload |

Với bot, nên dùng **`DerivativeTrading`** thay vì gọi trực tiếp các helper này.

---

## WebSocket

Kết nối một lần, rồi subscribe:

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

### Kênh thị trường

| Method | Mục đích |
|--------|----------|
| `subscribe_trades` | Tick |
| `subscribe_trade_extra` | Tick + tổng hợp |
| `subscribe_quotes` | BBO / giá tốt nhất |
| `subscribe_ohlc` | Nến đang hình thành |
| `subscribe_ohlc_closed` | Nến đã đóng |
| `subscribe_sec_def` | Định nghĩa chứng khoán |
| `subscribe_expected_price` | Giá kỳ vọng ATO / ATC |
| `subscribe_foreign_trading` | Dòng khối ngoại |
| `subscribe_market_index` | Chỉ số |
| `subscribe_estimated_market_index` | Chỉ số ước tính |
| `subscribe_session` | Sự kiện phiên |

### Kênh private

| Method | Mục đích |
|--------|----------|
| `subscribe_order_event` | Cập nhật lệnh |
| `subscribe_position_event` | Cập nhật vị thế |
| `subscribe_orders` / `subscribe_positions` / `subscribe_account` | Snapshot / stream |
| `subscribe_broker_order_event` / `subscribe_broker_position_event` | Vai trò broker |

Thêm: `on(event, handler)`, `queue(event)`, `unsubscribe(channel, symbols)`, `ws_is_healthy()`.

WS phái sinh qua facade:

```python
trader = DerivativeTrading(default_symbol="VN30F1M")
await trader.ws_connect()
await trader.subscribe_quotes()   # → 41I1G8000
await trader.subscribe_ohlc()     # → VN30F1M
```

---

## Ví dụ chạy thử

Chạy từ thư mục gốc repo (đã cấu hình `.env`):

```console
# Hồi quy đầy đủ V2
python examples/test_all_dnse_client_v2.py

# Cơ bản
python examples/basic_usage.py
python examples/order_flow.py
python examples/place_order_recommended.py
python examples/trading_flow_live_test.py

# Phái sinh
python dnse_auto_bot/examples/derivative_ema_strategy.py
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
python dnse_auto_bot/examples/derivative_auto_trade_bot.py live
python dnse_auto_bot/examples/derivative_auto_trade_bot.py forever
```

| File | Mô tả |
|------|-------|
| `examples/test_all_dnse_client_v2.py` | Test live toàn bộ method REST + WS của V2 |
| `examples/basic_usage.py` | Demo REST + WS ngắn |
| `examples/order_flow.py` | Độ chính xác tick/lot cổ phiếu |
| `examples/place_order_recommended.py` | OTP → token → lệnh cổ phiếu |
| `examples/trading_flow_live_test.py` | Place/modify/cancel + ma trận lỗi |
| `dnse_auto_bot/examples/derivative_ema_strategy.py` | Pipeline EMA trên phái sinh |
| `dnse_auto_bot/examples/derivative_auto_trade_bot.py` | Bot chuyên nghiệp (`paper` / `live` / `smoke` / `forever`) |

### Chế độ bot (`dnse_auto_bot/examples/derivative_auto_trade_bot.py`)

| Mode | Hành vi |
|------|---------|
| `paper` | OHLC + tín hiệu strategy + cổng risk — **không đặt lệnh thật** |
| `smoke` | LO xa (sàn/trần) để tập OTP/place/detail |
| `live` | Place/close theo tín hiệu khi risk cho phép |
| `forever` | Vòng asyncio dài hạn + WS keepalive/reconnect |

```console
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
python dnse_auto_bot/examples/derivative_auto_trade_bot.py live
python dnse_auto_bot/examples/derivative_auto_trade_bot.py forever
```

Tham số env: xem [Biến môi trường](#biến-môi-trường) (hoặc `.env.example`).  
Thường dùng: `BOT_MODE`, `DERIV_SYMBOL`, `BOT_STRATEGY`, `BOT_RISK_PROFILE`, `SKIP_TOKEN`, `BOT_ENABLE_WS`.

### Strategy pluggable + rủi ro danh mục

| Module | Vai trò |
|--------|---------|
| `dnse_auto_bot/strategy.py` | `Strategy` ABC, `TradeSignal` (BUY/SELL/HOLD/CLOSE* → NB/NS), `EmaStrategy`, `HoldStrategy` |
| `dnse_auto_bot/strategies/` | Factory registry (`@register("ema")`, …) — đổi strategy qua config |
| `dnse_auto_bot/risk.py` | Profile `conservative\|balanced\|aggressive\|fixed_qty\|custom` + kill-switch / sizing |
| `dnse_auto_bot/runtime_helpers.py` | Event JSONL, journal CSV, state, health.json, instance lock |
| `dnse_auto_bot/engine/bot.py` | `DerivativeAutoBot` đa mã + execution pipeline |
| `dnse_auto_bot/sdk/trading.py` | Facade `DerivativeTrading` (`symbol="VN30F1M"` → tự map hợp đồng) |
| `dnse_auto_bot/configs/default.json` | Config engine theo phiên bản (mode, symbols, strategy, alerts) |

Config + registry (đổi strategy dễ dàng):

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

Vận hành: cảnh báo Telegram/Discord (`TELEGRAM_*` / `DISCORD_WEBHOOK_URL`), metrics live trong `health.json`, refresh trading-token qua `TokenManager`.

### Tuổi thọ WebSocket (quy tắc DNSE)

Tài liệu DNSE: mã **viết hoa**; WS tối đa **8 giờ**; server PING ~**3 phút**, client phải PONG trong **1 phút**; client có thể gửi PONG chủ động.

Đã triển khai trong `dnse.websocket.TradingClient`:

- Gửi application `{"action":"pong"}` chủ động ~90 giây/lần
- Trả lời `ping` server bằng `pong`
- Soft-rotate phiên trước 8h (`max_session_seconds=7h`)
- `max_retries <= 0` → reconnect không giới hạn + re-auth + re-subscribe
- Ép mã viết hoa khi subscribe
- Watchdog bot khởi động lại socket không khỏe

Artifact runtime: `dnse_auto_bot/runtime/{events.jsonl,journal.csv,state.json,health.json,bot.lock}`.

### Thư mục sample thô

| Thư mục | Nội dung |
|---------|----------|
| `trading-api/` | accounts, balances, PPSE, orders, OTP, post/put/cancel, positions, … |
| `marketdata-api/` | instruments, secdef, trades, quotes, OHLC, sessions, … |
| `websocket-marketdata/` | trade, quote, ohlc, index, foreign, session, … |
| `websocket-trading/` | order/position (kể cả broker) |
| `broker-api/` | care-by list (vai trò broker) |

---

## Ghi chú giá & độ chính xác

### Cổ phiếu

- Market data: **display** (`22.55`)
- Lệnh / PPSE: **VND** (`22550`)
- Luôn dùng `normalize_order_price` / `place_stock_order`

### Phái sinh

- Giá: **điểm chỉ số** (vd. `1915.5`)
- Tick **0.1**, lot **1**
- Nên dùng `DerivativeTrading` để `VN30F1M` tự map sang `41I1G8000` khi đặt lệnh
- Dùng thẳng `VN30F1M` trong `post_order` có thể nhận `STOCK_PRICE_UNDEFINED`
- Thiếu ký quỹ → lệnh nhận rồi `Rejected` / `PURCHASING_POWER_NOT_ENOUGH`

### Lỗi thường gặp (live)

| Mã | Ý nghĩa |
|----|---------|
| `INVALID_TRADING_TOKEN` | Thiếu / sai token |
| `INVALID_OTP` / `OA-301` | OTP sai hoặc hết hạn |
| `QMAX_EXCEED` / `PURCHASING_POWER_NOT_ENOUGH` | Không đủ sức mua |
| `CAN_NOT_PLACE_ORDER_ON_HALTED_SYMBOL` | Mã bị tạm ngừng |
| `EDIT_ORDER_INVALID_SESSION` | Sửa lệnh ngoài phiên liên tục |
| `UNSUPPORTED_MARKET_TYPE` | `close_position` trên STOCK |
| `BROKER-API-004` | Gọi API broker khi không có quyền broker |
| `STOCK_PRICE_UNDEFINED` | Sai dạng mã phái sinh khi đặt lệnh |

---

## Cài đặt

#### Yêu cầu

- Python 3.8+

#### Cài từ PyPI (package đã publish)

```console
pip install openapi-sdk
pip install --upgrade openapi-sdk
```

#### Workspace local

```console
pip install urllib3 websockets certifi python-dotenv msgpack
```

Đưa `dnse_auto_bot/` của repo này vào `PYTHONPATH` (hoặc chạy từ thư mục gốc repo).

---

## Dùng SDK tầng thấp

Tạo `DNSEClient` thô nếu không cần helper V2:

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

SDK gửi phiên bản API trong header `version`. Nếu bỏ `api_version`, dùng mặc định của package; cũng có thể set bằng `DNSE_API_VERSION`.

### Sample Trading API (`trading-api/`)

| Script | Mô tả |
|--------|-------|
| `get_accounts.py` | Tiểu khoản dưới API key |
| `get_balances.py` | Số dư tài sản |
| `get_loan_packages.py` | Gói vay (cần để đặt lệnh) |
| `get_ppse.py` | Sức mua / bán |
| `get_orders.py` | Sổ lệnh trong ngày |
| `get_order_detail.py` | Lệnh theo id |
| `get_order_history.py` | Lịch sử lệnh |
| `get_corporate_action_history.py` | Quyền / sự kiện |
| `get_execution_detail.py` | Khớp lệnh |
| `get_positions.py` | Vị thế |
| `get_position_by_id.py` | Vị thế theo id |
| `close_position.py` | Đóng vị thế (phái sinh) |
| `send_email_otp.py` | Yêu cầu OTP email |
| `create_trading_token.py` | Tạo trading token |
| `post_order.py` | Đặt lệnh |
| `cancel_order.py` | Hủy lệnh |
| `put_order.py` | Sửa lệnh |

### Sample market data (`marketdata-api/`)

| Script | Mô tả |
|--------|-------|
| `get_security_definition.py` | Secdef / biên độ |
| `get_instruments.py` | Danh sách instrument |
| `get_trades.py` | Lịch sử khớp |
| `get_latest_trade.py` | Khớp mới nhất |
| `get_quotes.py` / `get_latest_quote.py` | Báo giá |
| `get_ohlc.py` | Lịch sử OHLC |
| `get_close_price.py` | Giá đóng cửa |
| `get_working_dates.py` | Ngày làm việc |
| `get_trading_session.py` / `get_lastest_session.py` | Phiên |
| `get_foreign_trading.py` | Giao dịch khối ngoại |

### Sample WebSocket market

| Script | Mô tả |
|--------|-------|
| `sec_def.py` | Stream định nghĩa CK |
| `quote.py` | BBO |
| `trade.py` | Tick |
| `trade_extra.py` | Tick + tổng hợp |
| `ohlc.py` / `ohlc_closed.py` | Nến |
| `expected_price.py` | Giá kỳ vọng ATO/ATC |
| `foreign_investor.py` | Dòng khối ngoại |
| `market_index.py` / `estimated_market_index.py` | Chỉ số |
| `session.py` | Sự kiện phiên |

---

## Dry run

Đặt `dry_run=True` trên method REST để xem trước request đã ký mà không gửi:

```python
client.get_accounts(dry_run=True)
```

---

## Tài liệu API đầy đủ

Xem **[dnse-documents-api.md](dnse-documents-api.md)** để biết:

- Mẫu request/response đã kiểm chứng live
- Mã lỗi quan sát trong test production
- Luồng lệnh cổ phiếu khuyến nghị (mục 9)
- Ghi chú phái sinh (mục 10b / 10c — `DerivativeTrading`)

Đã xác minh với tài khoản live (`derivativeAccount: ACTIVE`) vào **2026-08-04**.
