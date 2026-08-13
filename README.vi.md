# DNSE OpenAPI Python SDK

> Bản tiếng Việt · [English README](README.md) · [Tutorial dnse_auto_bot](dnse_auto_bot_tutorial.md) · [Viết strategy mới](dnse_auto_bot/strategies/README.md)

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
- [Portfolio risk](#portfolio-risk)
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
| Transport chính thức | `dnse_sdk.dnse` (`DNSEClient` / `TradingClient`) | REST đã ký + WebSocket gốc (không sửa) |
| Facade cao cấp | `dnse_auto_bot.sdk.DNSEClientV2` | **Khuyến nghị** — REST + WS harden + helper cổ phiếu/phái sinh |
| Độ chính xác lệnh | `dnse_auto_bot.sdk.order_utils` | Tick/lot, OTP IMAP, giới hạn cổ phiếu & phái sinh |
| Models / resources | `dnse_auto_bot.sdk.models`, `resources`, `errors` | Parse Pydantic opt-in, namespace resource, lỗi rate-limit |
| Engine | `dnse_auto_bot.engine` | Config, registry strategy, bot đa mã, paper/backtest, alerts/metrics |
| Gói bot phái sinh | `dnse_auto_bot` | Re-export công khai của SDK + engine |

Danh mục API: **[dnse_api.vi.md](dnse_api.vi.md)** · [English](dnse_api.md).

---

## Cấu trúc dự án

```text
dnse_sdk/                     # Gói OpenAPI chính thức (dnse_sdk/dnse) — chỉ dùng làm transport
dnse_auto_bot/
  sdk/
    client.py                 # Facade DNSEClientV2
    trading.py                # Tầng domain DerivativeTrading
    order_utils.py            # Tick/lot, OTP IMAP
    hardened_ws.py            # HardenedTradingClient (PONG / reconnect / xoay phiên)
    resources.py              # client.accounts|orders|positions|market|registration
    models/                   # Model Pydantic REST + stream (typed=True tùy chọn)
    errors.py / enums.py / sanitize.py
  engine/                     # config, registry, bot, RiskGateway, OMS, paper, backtest, SWITCH
  strategies/                 # factory @register — xem strategies/README.md
  ops/                        # watch_health (TTL health.json)
  configs/                    # default, paper, live_conservative, smc_paper, smc_live
  tests/                      # Unit + live integration (cần key trong .env)
  examples/                   # CLI bot, OTP, TP/SL, smoke/reverify, SMC
dnse_api.md / dnse_api.vi.md  # Tham chiếu method DNSEClientV2
dnse-documents-api.md         # Mẫu request/response đã kiểm chứng live
examples/                     # Script cổ phiếu / suite V2 (thư mục gốc)
trading-api/ …                # Mirror thêm dưới dnse_sdk/ — sample REST / WS thô
requirements.txt              # urllib3, websockets, certifi, python-dotenv, msgpack, pydantic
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
pip install -r requirements.txt
```

(`urllib3`, `websockets`, `certifi`, `python-dotenv`, `msgpack`, `pydantic>=2.0`)

### 3. Lời gọi đầu tiên

```python
from dnse_auto_bot import DNSEClientV2

client = DNSEClientV2()  # đọc .env
status, accounts = client.get_accounts()
# Parse typed tùy chọn qua resource facade:
status, accounts_m = client.accounts.list(typed=True)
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
| `TRADING_OTP` / `DNSE_OTP` | Không | — | Dán OTP thủ công thay vì đọc IMAP (debug) |

**Luồng token auto-bot (chuẩn):** `send_email_otp` → IMAP đọc OTP → `create_trading_token`.  
Live/smoke luôn dùng khi `obtain_token=true`. **Không** dựa vào shortcut `SKIP_TOKEN` / `TRADING_TOKEN` (`TokenManager` không còn seed từ `TRADING_TOKEN`).

### Bot tự động phái sinh

| Biến | Bắt buộc | Mặc định | Mô tả |
|------|----------|----------|-------|
| `BOT_CONFIG` | Không | `dnse_auto_bot/configs/default.json` | Đường dẫn JSON config engine |
| `BOT_MODE` | Không | từ JSON (`paper`) | `paper` \| `live` \| `smoke` \| `forever` (`forever` → live + `run_forever`) |
| `DERIV_SYMBOL` | Không | từ JSON | `symbolType` phái sinh (vd. `VN30F1M`). Thay `symbols` trong config bằng một mã |
| `BOT_STRATEGY` | Không | `ema` | Registry: `ema`, `ema_with_bracket`, `hold`, `smc_lq_ob`, hoặc `@register(...)` tùy chỉnh |
| `EMA_FAST` | Không | `9` | Chu kỳ EMA nhanh (khi dùng EMA) |
| `EMA_SLOW` | Không | `21` | Chu kỳ EMA chậm |
| `OHLC_RESOLUTION` | Không | `5` | Khung nến (phút dạng chuỗi: `1`, `5`, `15`, …) áp dụng mọi mã |
| `OHLC_LOOKBACK_DAYS` | Không | `5` | Số ngày lịch sử OHLC cho context strategy |
| `BOT_RISK_PROFILE` | Không | `balanced` | Preset danh mục — xem [Portfolio risk](#portfolio-risk): `conservative` \| `balanced` \| `aggressive` \| `fixed_qty` \| `custom` |
| `BOT_QTY` | Không | theo profile | Khối lượng lệnh mặc định (CLI / ghi đè risk) |
| `BOT_MAX_QTY` | Không | theo profile | Khối lượng tối đa mỗi lệnh |
| `BOT_REQUIRE_AFFORDABLE` | Không | `1` | `0` = vẫn đặt lệnh khi `qmax=0` (**nguy hiểm**) |
| `BOT_USE_EXCHANGE_TP_SL` | Không | live=`1` | `1` = sau fill đẩy SL/TP nested lên DNSE pnl-configs + GET verify; `0` = bot poll hard exit |
| `BOT_POLL_SECONDS` | Không | `60` | Giây giữa các vòng đánh giá |
| `BOT_MAX_LOOPS` | Không | `1` | Số vòng `bot.run()` đồng bộ (`run_forever` bỏ qua) |
| `BOT_ENABLE_WS` | Không | `1` | `0` = chỉ REST (không WebSocket) |
| `BOT_WS_MAX_RETRIES` | Không | `0` | Số lần reconnect WS; `0` = không giới hạn |
| `BOT_INSTANCE_LOCK` | Không | `1` | `0` = tắt khóa một instance `runtime/bot.lock` |
| `BOT_EXECUTION_WORKERS` | Không | `1` | Số worker pipeline thực thi async (`run_forever`) |
| `BOT_AGGRESSIVE_TICKS` | Không | `0` | Offset tick khi dựng giá LO kiểu aggressive |
| `BOT_PASSIVE` | Không | `0` | `1` = dùng giá bid/ask thụ động thay vì aggressive |
| `BOT_PAPER_SLIPPAGE_TICKS` | Không | `0` | Slippage mô phỏng (tick) ở chế độ paper |
| `BOT_OHLC_PERSIST` | Không | `1` | `0` = tắt cache nến `runtime/ohlc/` |
| `BOT_OMS_RESUME` | Không | `1` | `0` = không resume OMS lúc startup |

### Cảnh báo (alerts)

| Biến | Bắt buộc | Mặc định | Mô tả |
|------|----------|----------|-------|
| `ALERTS_ENABLED` | Không | `1` | `0` = chỉ ghi log, không gửi Telegram/Discord |
| `ALERTS_MIN_LEVEL` | Không | `warning` | Mức tối thiểu: `debug` \| `info` \| `warning` \| `error` \| `critical` |
| `TELEGRAM_BOT_TOKEN` | Không | — | Token BotFather Telegram |
| `TELEGRAM_CHAT_ID` | Không | — | ID chat / kênh; lệnh inbound `/status /kill /pause /switch` chỉ từ id này |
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
BOT_ENABLE_WS=0
BOT_MAX_LOOPS=1
BOT_USE_EXCHANGE_TP_SL=0
SKIP_LIVE_ORDER=1
```

**Live forever (cần ~35–40M remainSecure / qmax≥1 + IMAP email OTP):**

```env
BOT_MODE=forever
BOT_ENABLE_WS=1
BOT_RISK_PROFILE=conservative
BOT_QTY=1
BOT_REQUIRE_AFFORDABLE=1
BOT_USE_EXCHANGE_TP_SL=1
EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=your_gmail_app_password
```

---

## DNSEClientV2

`DNSEClientV2` (`dnse_auto_bot.sdk.client`) là **điểm vào cao cấp được khuyến nghị**.  
Danh sách method đầy đủ: **[dnse_api.vi.md](dnse_api.vi.md)** · [English](dnse_api.md).

**Mục đích**

- Một class cho REST + WebSocket trên `dnse_sdk.dnse` chính thức
- Đọc `api-key` / `secret-key` từ `.env`
- Tự resolve `account_no` / `investor_id` từ `get_accounts`
- Parse JSON (kèm sanitize `metadata` hỏng); tùy chọn ném `DNSEAPIError` khi `raise_on_error=True`
- Tự retry HTTP **429**; phân loại lỗi auth / session hết hạn / rate-limit
- `set_trading_token` + tự gắn token cho mutation lệnh / PnL / đóng vị thế
- Helper cổ phiếu & phái sinh; namespace resource (`client.accounts` …)

**Nhóm tính năng**

| Nhóm | Khả năng |
|------|----------|
| Tài khoản | `get_accounts`, balances (stock/derivative/bond/egg), gói vay, PPSE, `default_account_no` / `investor_id` / `custody_code` |
| Trading REST | Lệnh phân trang, chi tiết/lịch sử, khớp lệnh, vị thế, giá đóng cửa, corporate action |
| Auth / token | OTP email, IMAP, `obtain_trading_token`, `set_trading_token` |
| Luồng lệnh cổ phiếu | Limits, chuẩn hóa, `build/place/modify/cancel_stock_order` |
| Helper phái sinh | Resolve `VN30F1M`, limits, build/place, `close_position` |
| TP/SL sàn | Nested `pnl-configs` GET/POST, `set_tp_sl_position`, matcher verify |
| Market data | Instruments, secdef, trade/quote, **giá dự kiến**, khối ngoại, OHLC, phiên, ngày làm việc |
| Resources (DX) | `client.accounts` / `orders` / `positions` / `market` / `registration` — tùy chọn `typed=True` |
| Broker | `get_list_care_by` (cần quyền broker) |
| WebSocket | `HardenedTradingClient` + đủ kênh market/private; subscribe có `typed=True` |

```python
from dnse_auto_bot import DNSEClientV2, DNSEAPIError, DNSERateLimitError

client = DNSEClientV2(raise_on_error=True)
try:
    client.get_order_detail(order_id="1")
except DNSERateLimitError as e:
    print("retry_after", e.retry_after)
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
| `ensure_trading_token(...)` | Chuẩn: gửi OTP email → IMAP → trading token (cache trong process) |
| `trading_token` | Lấy / gán token trong bộ nhớ |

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
| `get_order` / `get_orders` | Chi tiết / sổ lệnh (`raise_on_error=False` → soft-fail) |
| `wait_order(order_id, timeout=)` | Poll đến trạng thái kết thúc |
| `cancel_open_orders(symbol=)` | Hủy lệnh đang mở |

#### Vị thế

| Method | Mô tả |
|--------|-------|
| `get_positions(raise_on_error=True)` | Toàn bộ vị thế phái sinh (`False` = soft-fail → `[]`) |
| `get_position(symbol)` | Vị thế một mã |
| `get_position_by_id(id)` | Chi tiết theo id |
| `set_tp_sl_position(id, …)` | Nested pnl-configs POST + tùy chọn GET verify |
| `get_tp_sl_position(id)` | GET pnl-configs hiện tại của deal |
| `close_position(id)` | Đóng theo id |
| `flatten(symbol=)` | Đóng hết (lọc tùy chọn) |

#### Helper cho bot

| Method | Mô tả |
|--------|-------|
| `snapshot(symbol)` | State pack; **soft-fail** `positions` / `orders` để HTTP 400 tạm không giết loop |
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

Bảng đầy đủ nằm trong **[dnse_api.vi.md](dnse_api.vi.md)**. Tóm tắt:

### Account & trading REST

| Method | Ghi chú |
|--------|---------|
| `get_accounts` | Nhà đầu tư + tiểu khoản |
| `get_balances` | Các khối `stock` / `derivative` / `bond` / `egg` |
| `get_loan_packages(market_type, symbol)` | `STOCK` / `DERIVATIVE` |
| `get_ppse(...)` | Sức mua / bán |
| `get_orders(..., page_index, page_size)` | Sổ lệnh trong ngày (**phân trang**, API `2026-07-23`+) |
| `get_order_detail` / `get_order_history` | Chi tiết / lịch sử (`order id` là **string**) |
| `get_execution_detail` | Khớp lệnh |
| `get_positions` / `get_position_by_id` | `STOCK` \| `DERIVATIVE` |
| `get_pnl_configs_position` / `get_position_pnl_configs` | GET TP/SL (alias) |
| `post_pnl_configs_position` / `post_position_pnl_configs` | POST TP/SL |
| `set_tp_sl_position` / `build_pnl_config_body` / `pnl_config_matches` | Nested OpenAPI + verify |
| `get_close_price` / `get_corporate_action_history` | Giá đóng / quyền |
| `send_email_otp` / `create_trading_token` / `obtain_trading_token` | Auth OTP email |
| `set_trading_token` | Lưu token cho mutation |
| `post_order` / `put_order` / `cancel_order` | CRUD thô (`POST /accounts/{accountNo}/orders`) |
| `close_position` | **Chỉ DERIVATIVE** |

### Market data REST

| Method | Ghi chú |
|--------|---------|
| `get_instruments` / `list_stock_instruments` | Lọc / phân trang cổ phiếu |
| `get_security_definition` | Biên độ, cờ halt |
| `get_latest_trade` / `get_latest_quote` | Tick / BBO mới nhất |
| `get_trades` / `get_quotes` / `get_foreign_trading` | Lịch sử (giới hạn khoảng thời gian) |
| `get_expected_price` | Giá dự khớp ATO/ATC (changelog 2026-08-06) |
| `get_ohlc(bar_type, query)` | `STOCK` / `DERIVATIVE` |
| `get_working_dates` | Lịch ngày làm việc |
| `get_lastest_session` / `get_trading_session` | Phiên (alias) |
| `get_list_care_by` | Chỉ broker |

### Resource facade (typed tùy chọn)

```python
st, bal = client.accounts.balances(typed=True)   # AccountBalanceResponse
st, book = client.orders.list(market_type="DERIVATIVE", typed=True)
```

Namespace: `client.accounts`, `client.orders`, `client.positions`, `client.market`, `client.registration`.

### Helper cổ phiếu / phái sinh

Như trước: `get_order_limits`, `build/place_*_order`, `resolve_derivative_instrument`, …  
Với bot, nên dùng **`DerivativeTrading`**.

---

## WebSocket

V2 dùng **`HardenedTradingClient`** (reconnect gần unlimited khi `max_retries<=0`, PONG chủ động ~90s, soft-rotate ~7h). Kết nối một lần, rồi subscribe:

```python
import asyncio
from dnse_auto_bot import DNSEClientV2

async def main():
    client = DNSEClientV2()
    await client.ws_connect()
    await client.subscribe_quotes(["HPG"], on_quote=print, board_id="G1")
    await client.subscribe_trades(["HPG"], on_trade=print, typed=True)  # StreamTrade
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

# Phái sinh / auto-bot
python dnse_auto_bot/examples/derivative_ema_strategy.py
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/smc_full_bot_example.py verify
python dnse_auto_bot/examples/test_otp_email_token_flow.py
```

| File | Mô tả |
|------|-------|
| `examples/test_all_dnse_client_v2.py` | Test live toàn bộ method REST + WS của V2 |
| `examples/basic_usage.py` | Demo REST + WS ngắn |
| `examples/order_flow.py` | Độ chính xác tick/lot cổ phiếu |
| `examples/place_order_recommended.py` | OTP → token → lệnh cổ phiếu |
| `examples/trading_flow_live_test.py` | Place/modify/cancel + ma trận lỗi |
| `dnse_auto_bot/examples/derivative_ema_strategy.py` | Walkthrough EMA: OTP, nested TP/SL, soft-fail |
| `dnse_auto_bot/examples/derivative_auto_trade_bot.py` | CLI engine (`paper` / `live` / `smoke` / `forever`) |
| `dnse_auto_bot/examples/smc_full_bot_example.py` | SMC đầy đủ + pipeline verify |
| `dnse_auto_bot/examples/test_otp_email_token_flow.py` | Luồng chuẩn email OTP → trading token |
| `dnse_auto_bot/examples/test_set_tp_sl_position.py` | Exchange pnl-configs set + verify |
| `dnse_auto_bot/examples/check_derivative_affordability.py` | Ước qmax / ký quỹ các mã FU |

### Chế độ bot (`dnse_auto_bot/examples/derivative_auto_trade_bot.py`)

| Mode | Hành vi |
|------|---------|
| `paper` | OHLC + strategy + risk — **không lệnh thật**, không OTP, PositionRisk local |
| `smoke` | LO xa (sàn/trần) để tập **email OTP** / place / detail |
| `live` | Place/close theo tín hiệu; mặc định **`use_exchange_tp_sl`** sau fill |
| `forever` | Vòng asyncio dài hạn + WS + reconcile + refresh token |

```console
python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
python dnse_auto_bot/examples/derivative_auto_trade_bot.py live
python dnse_auto_bot/examples/derivative_auto_trade_bot.py forever
python dnse_auto_bot/examples/smc_full_bot_example.py verify
```

Tham số env: xem [Biến môi trường](#biến-môi-trường) (hoặc `.env.example`).  
Thường dùng: `BOT_MODE`, `DERIV_SYMBOL`, `BOT_STRATEGY`, `BOT_RISK_PROFILE`, `BOT_USE_EXCHANGE_TP_SL`, `BOT_ENABLE_WS`, `EMAIL_*`.  
Tutorial: [dnse_auto_bot_tutorial.md](dnse_auto_bot_tutorial.md) · Engine: [dnse_auto_system_engine.md](dnse_auto_system_engine.md) · **Viết strategy:** [dnse_auto_bot/strategies/README.md](dnse_auto_bot/strategies/README.md).

### Strategy pluggable + rủi ro danh mục

| Module | Vai trò |
|--------|---------|
| `dnse_auto_bot/strategy.py` | `Strategy` ABC, `TradeSignal` (BUY/SELL/HOLD/CLOSE* → NB/NS), `EmaStrategy`, `HoldStrategy` |
| `dnse_auto_bot/strategies/` | Factory registry (`@register("ema")`, …) — [hướng dẫn viết](dnse_auto_bot/strategies/README.md) |
| `dnse_auto_bot/risk.py` | **Portfolio risk** preset + kill-switch / sizing — xem [Portfolio risk](#portfolio-risk) |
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

Paper / backtest parity (cùng `evaluate()` với live — [hướng dẫn](dnse_auto_bot/strategies/README.md)):

```python
from dnse_auto_bot import create_strategy, run_backtest

result = run_backtest(
    create_strategy("ema", {"fast": 9, "slow": 21}),
    symbol="VN30F1M",
    contract="41I1G8000",
    ohlc=ohlc_dict,  # keys t/o/h/l/c/v
)
```

Vận hành: cảnh báo Telegram/Discord (`TELEGRAM_*` / `DISCORD_WEBHOOK_URL`; lệnh `/status /kill /pause /switch`), metrics live trong `health.json`, refresh trading-token qua `TokenManager` (**chỉ email OTP**), exchange TP/SL qua nested `pnl-configs` khi `use_exchange_tp_sl=true`, `restore_session` + OHLC persist, soft-fail `get_orders`/`get_positions` trong snapshot/reconcile. Đổi strategy live qua `runtime/SWITCH` khi flat.

**Ký quỹ:** initial margin VN30 ≈ `price × 100_000 × initialRate` (~35–40M VND / lot). Leverage sản phẩm ≈ `1/initialRate` (~5.4×); nạp tiền tăng `qmax`, không đổi leverage sản phẩm.

---

## Portfolio risk

Nguồn: [`dnse_auto_bot/risk.py`](dnse_auto_bot/risk.py) — `RiskProfile`, `PortfolioRiskConfig`, `PortfolioRiskManager`.

Portfolio risk là lớp **pre-trade + kill-switch** của bot. **Khác** các lớp sau:

| Lớp | Module | Vai trò |
|-----|--------|---------|
| **Portfolio risk** | `risk.py` | Pause theo lỗ ngày / drawdown, max vị thế, cổng spread, sizing qty, flatten tín hiệu ngược |
| **Order risk (SDK)** | `OrderRiskConfig` trên `DerivativeTrading` | `require_affordable`, `qmax`, min remainSecure trước `place` |
| **Position risk** | `engine/position_risk.py` | SL/TP / trail / time-stop từng deal sau fill (hoặc nhường sàn khi `use_exchange_tp_sl`) |
| **Market gates** | `engine/market_gates.py` | Allowlist, phiên, tradable, tuổi quote (trước strategy) |

### `PortfolioRiskManager` làm gì

1. **`check_kill(...)`** — mỗi vòng eval: tạm dừng entry mới (và có thể flatten nếu `flatten_on_kill`) khi chạm lỗ ngày, drawdown, max open positions, hoặc min remainSecure.
2. **`check_pretrade(...)`** — trước OMS place: trần qty, một vị thế / mã, max spread, lệch giá tín hiệu vs last.
3. **`size_quantity(...)`** — kẹp qty vào `[0, max_quantity_per_order]`, dùng `default_quantity` nếu strategy không chỉ định.

PnL ngày cho kill có thể là:
- **Mark secure** (mặc định): `remainSecure − day_start_secure`, hoặc
- **PnL vị thế**: `realized + unrealized` khi `use_position_pnl_for_kill=true`.

Cấu hình:

```json
"risk_profile": "conservative",
"risk_overrides": {
  "default_quantity": 1,
  "max_loss_per_trade_points": 8,
  "daily_loss_limit_pct": 2.0,
  "use_position_pnl_for_kill": true
}
```

Env: `BOT_RISK_PROFILE=conservative` (ghi đè tên profile JSON). Tham số chi tiết vẫn lấy từ `risk_overrides` (+ `BOT_QTY` / `BOT_MAX_QTY` / `BOT_REQUIRE_AFFORDABLE` ở CLI ví dụ).

### Các profile được hỗ trợ (`RiskProfile`)

Giá trị mặc định từ `PortfolioRiskConfig.from_profile(...)`:

| Profile | Mục đích | default / max qty | max open | lỗ ngày % | max DD % | max spread (điểm) | Cờ nổi bật |
|---------|----------|-------------------|----------|-----------|----------|-------------------|------------|
| **`conservative`** | Live / bảo toàn vốn | 1 / 1 | 1 | **2%** | **5%** | **1.0** | `closed_bar_only=true`, không add vị thế |
| **`balanced`** | Mặc định paper / dùng chung | 1 / **2** | **2** | **5%** | **10%** | **2.0** | `closed_bar_only=true` |
| **`aggressive`** | Throughput cao / nghiên cứu | 1 / **5** | **5** | **10%** | **20%** | **5.0** | `allow_add_to_position=true`, **`closed_bar_only=false`** |
| **`fixed_qty`** | Size cố định, ít cổng | 1 / 1 | 1 | **tắt (0)** | **tắt (0)** | **tắt (0)** | Vẫn `require_affordable`, closed-bar, flatten ngược |
| **`custom`** | Nền trống | default dataclass (qty 1, kill **0=tắt**, …) | tương tự | tắt | tắt | tắt | Phải điền hết qua `risk_overrides` |

#### `conservative`

Preset an toàn nhất cho **tiền thật**. 1 lot, 1 vị thế mở, lọc spread chặt, chỉ vào lệnh trên nến đóng, ngưỡng lỗ ngày / drawdown thấp. Dùng trong `configs/live_conservative.json` và config SMC (thường kèm `risk_overrides` thêm).

#### `balanced`

Profile mặc định engine (`configs/default.json`, `paper.json`). Cho phép tới **2** lot / **2** vị thế mở, lỗ ngày nới hơn conservative — vẫn closed-bar và chặn khi không đủ sức mua.

#### `aggressive`

Giới hạn rộng hơn, cho phép **scale-in** (`allow_add_to_position`). Có thể đánh giá **trong nến** (`closed_bar_only=false`) — nhiễu / tín hiệu nhiều hơn; chỉ bật khi hiểu hệ quả.

#### `fixed_qty`

“Chỉ trade đúng size này” với **% lỗ ngày / drawdown / spread tắt** (0). Vẫn chặn place khi `require_affordable=true`, giữ one-position / closed-bar / flatten tín hiệu ngược. Phù hợp smoke hoặc thí nghiệm size; muốn kill thì bổ sung qua `risk_overrides`.

#### `custom`

Bắt đầu từ default dataclass (hầu hết kill **tắt**). Bắt buộc tự set `risk_overrides` — nếu không gần như không có bảo vệ danh mục.

### Nhóm tham số (mọi profile + overrides)

| Nhóm | Trường | Ý nghĩa |
|------|--------|---------|
| Sizing | `default_quantity`, `max_quantity_per_order`, `max_open_positions`, `one_position_per_symbol`, `allow_add_to_position` | Độ lớn / số deal |
| Margin | `require_affordable`, `min_remain_secure`, `margin_buffer` | Sức mua (mirror sang SDK `OrderRiskConfig`) |
| Kill-switch | `daily_loss_limit_pct`, `daily_loss_limit_vnd`, `daily_realized_loss_limit_vnd`, `max_drawdown_pct`, `pause_on_kill`, `use_position_pnl_for_kill` | Pause entry khi chạm ngưỡng |
| Chất lượng thị trường | `max_spread_points`, `max_price_deviation_points` | Chặn entry nếu BBO quá rộng / tín hiệu lệch last |
| Chính sách thực thi | `closed_bar_only`, `flatten_on_opposite_signal` | Cổng nến đóng + tín hiệu ngược → đóng |
| Bracket vị thế* | `max_loss_per_trade_points`, `max_hold_seconds`, `trailing_stop_points`, `point_value_vnd` | Đưa vào **PositionRisk** / quy đổi PnL kill (*không* thay pnl-configs sàn) |

\*SL/TP cứng từ strategy ưu tiên `set_tp_sl_position` khi `use_exchange_tp_sl=true`; các trường trên bổ sung cho lớp local.

### Ví dụ

```python
from dnse_auto_bot import PortfolioRiskConfig, RiskProfile, DerivativeAutoBot, load_config

risk = PortfolioRiskConfig.from_profile(
    RiskProfile.CONSERVATIVE,
    default_quantity=1,
    daily_loss_limit_pct=1.5,
    use_position_pnl_for_kill=True,
)
cfg = load_config("dnse_auto_bot/configs/live_conservative.json")
DerivativeAutoBot(cfg, portfolio_risk=risk).run()
```

Hướng dẫn tiếng Việt: [dnse_auto_bot_tutorial.md § Portfolio risk](dnse_auto_bot_tutorial.md#9-risk-gates-oms-remote-kill).

### Tuổi thọ WebSocket (quy tắc DNSE)

Tài liệu DNSE: mã **viết hoa**; WS tối đa **8 giờ**; server PING ~**3 phút**, client phải PONG trong **1 phút**; client có thể gửi PONG chủ động.

Đã triển khai trong `dnse_auto_bot.sdk.hardened_ws.HardenedTradingClient` (kế thừa `TradingClient` của `dnse_sdk`):

- Gửi application `{"action":"pong"}` chủ động ~90 giây/lần
- Trả lời `ping` server bằng `pong`
- Soft-rotate phiên trước 8h (`max_session_seconds=7h`)
- `max_retries <= 0` → reconnect không giới hạn + re-auth + re-subscribe
- Ép mã viết hoa khi subscribe
- Watchdog bot khởi động lại socket không khỏe

Artifact runtime: `dnse_auto_bot/runtime/{events.jsonl,journal.csv,state.json,health.json,oms_active.json,ohlc/,KILL,SWITCH,bot.lock}`.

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
- Exchange TP/SL: object nested `takeProfit` / `stopLoss`; giá tuyệt đối → `deltaPrice` dương từ `averagePrice` + side
- Soft-fail: dùng `get_orders(raise_on_error=False)` / `get_positions(raise_on_error=False)` trong bot dài hạn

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
pip install -r requirements.txt
```

Chạy từ thư mục gốc repo để import `dnse_auto_bot` và `dnse_sdk` (`from dnse_sdk.dnse import DNSEClient`).

---

## Dùng SDK tầng thấp

Ưu tiên V2 cho ứng dụng. Client chính thức thô:

```python
from dnse_sdk.dnse import DNSEClient

client = DNSEClient(
    api_key="your_api_key",
    api_secret="your_api_secret",
    base_url="https://openapi.dnse.com.vn",
    api_version="2026-07-23",
)

status, body = client.get_accounts(dry_run=False)
print(status, body)
```

SDK gửi phiên bản API trong header `version`. Nếu bỏ `api_version`, dùng mặc định của package; có thể ghi đè bằng `DNSE_API_VERSION`.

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

- **[dnse_auto_bot/strategies/README.md](dnse_auto_bot/strategies/README.md)** — viết strategy mới (cùng `evaluate` cho backtest và live)
- **[dnse_auto_system_engine.md](dnse_auto_system_engine.md)** — engine sau P0–P3 (RiskGateway, restore, SWITCH, deploy)
- **[dnse_api.vi.md](dnse_api.vi.md)** / **[dnse_api.md](dnse_api.md)** — bản đồ tính năng + danh mục method DNSEClientV2 (codebase hiện tại)
- **[dnse-documents-api.md](dnse-documents-api.md)** — mẫu request/response live, mã lỗi, luồng cổ phiếu/phái sinh

Đã xác minh với tài khoản live (`derivativeAccount: ACTIVE`); bề mặt changelog gồm **2026-07-23** / **2026-08-06** (lệnh phân trang, order id string, expected-price, pnl-configs nested, balances bond/egg).
