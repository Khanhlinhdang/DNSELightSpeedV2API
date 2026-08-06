#!/usr/bin/env python3
"""
DNSEClientV2 — unified facade over the full DNSE OpenAPI surface
(``dnse.api.DNSEClient`` REST + ``dnse.websocket.TradingClient`` WebSocket).

Credentials are loaded from ``.env`` keys ``api-key`` / ``secret-key`` by default.

See ``dnse-documents-api.md`` for full usage documentation verified against live API.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

from dnse_sdk.dnse import DNSEClient, TradingClient
from dnse_auto_bot.sdk.errors import (
    DNSEAPIError,
    DNSEAuthError,
    DNSERateLimitError,
    DNSESessionExpiredError,
    TOKEN_EXPIRY_CODES,
    RateLimitInfo,
    parse_rate_limit_info,
)
from dnse_auto_bot.sdk.hardened_ws import HardenedTradingClient
from dnse_auto_bot.sdk.order_utils import (
    DERIVATIVE_LOT_SIZE,
    DERIVATIVE_TICK_SIZE,
    DerivativeOrderLimits,
    OrderLimits,
    OrderValidationError,
    extract_otp_from_text,
    limits_from_derivative_secdef,
    limits_from_secdef,
    normalize_derivative_order_price,
    normalize_stock_order_price,
    normalize_stock_order_quantity,
    read_email_otp,
    resolve_otp,
    stock_tick_size_vnd,
    to_vnd_price,
)
from dnse_auto_bot.sdk.resources import (
    AccountsResource,
    MarketResource,
    OrdersResource,
    PositionsResource,
    RegistrationResource,
)
from dnse_auto_bot.sdk.sanitize import sanitize_metadata_json

JsonDict = Dict[str, Any]
Response = Tuple[int, Any]

_MAX_HTTP_RETRIES = 3
_RETRY_BASE_DELAY = 1.0

__all__ = [
    "DNSEClientV2",
    "DNSEAPIError",
    "DNSEAuthError",
    "DNSERateLimitError",
    "DNSESessionExpiredError",
    "RateLimitInfo",
    "OrderValidationError",
    "OrderLimits",
    "DerivativeOrderLimits",
]


def _load_credentials(
    api_key: Optional[str] = None,
    api_secret: Optional[str] = None,
    env_file: Optional[Union[str, Path]] = None,
) -> Tuple[str, str]:
    env_path = Path(env_file) if env_file else Path(__file__).resolve().parents[2] / ".env"
    if load_dotenv and env_path.exists():
        load_dotenv(env_path)
    elif env_path.exists() and load_dotenv is None:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

    key = api_key or os.getenv("api-key") or os.getenv("API_KEY") or os.getenv("DNSE_API_KEY")
    secret = (
        api_secret
        or os.getenv("secret-key")
        or os.getenv("SECRET_KEY")
        or os.getenv("DNSE_API_SECRET")
        or os.getenv("api-secret")
    )
    if not key or not secret:
        raise ValueError("api-key and secret-key are required (constructor args or .env)")
    return key, secret


def _parse_body(body: Any) -> Any:
    if body is None:
        return None
    if isinstance(body, (dict, list)):
        return body
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8")
    if isinstance(body, str):
        text = body.strip()
        if not text:
            return None
        sanitized = sanitize_metadata_json(text)
        try:
            return json.loads(sanitized)
        except json.JSONDecodeError:
            if sanitized is not text:
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    pass
            return body
    return body


def _maybe_typed_ws_cb(
    callback: Optional[Callable],
    event_hint: str,
    *,
    typed: bool,
) -> Optional[Callable]:
    """Wrap a WS callback to parse payloads into Stream* models when ``typed=True``."""
    if callback is None or not typed:
        return callback
    from dnse_auto_bot.sdk.models.stream import parse_stream_payload

    def _wrapped(payload: Any = None, *args: Any, **kwargs: Any) -> Any:
        # Official SDK may call as on_x(model) or on_x(payload=...).
        raw = payload
        if raw is None and args:
            raw = args[0]
            args = args[1:]
        if raw is None and "data" in kwargs:
            raw = kwargs.pop("data")
        parsed = parse_stream_payload(raw, event=event_hint)
        try:
            return callback(parsed, *args, **kwargs)
        except TypeError:
            return callback(parsed)

    return _wrapped


def _extract_error_code(data: Any) -> Optional[str]:
    if not isinstance(data, dict):
        return None
    for key in ("code", "errorCode", "error"):
        val = data.get(key)
        if val is not None:
            return str(val)
    return None


def _extract_error_message(data: Any, fallback: str = "") -> str:
    if isinstance(data, dict):
        for key in ("message", "msg", "description", "error"):
            if data.get(key):
                return str(data[key])
    if isinstance(data, str) and data:
        return data
    return fallback or "DNSE API request failed"


class DNSEClientV2:
    """
    High-level DNSE OpenAPI client combining REST and WebSocket.

    Purpose
    -------
    - One entry point for trading, market data, broker and realtime streams
    - Auto-load ``api-key`` / ``secret-key`` from ``.env``
    - Parse JSON responses and optionally raise ``DNSEAPIError`` on HTTP 4xx/5xx
    - Resolve default ``account_no`` / ``investor_id`` from ``get_accounts``

    REST methods return ``(status_code, parsed_body)``.
    WebSocket methods require ``await ws_connect()`` first (or ``async with``).

    Example
    -------
    >>> client = DNSEClientV2()
    >>> status, accounts = client.get_accounts()
    >>> status, quote = client.get_latest_quote("HPG", board_id="G1")
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        *,
        base_url: str = "https://openapi.dnse.com.vn",
        ws_url: str = "wss://ws-openapi.dnse.com.vn",
        api_version: Optional[str] = None,
        env_file: Optional[Union[str, Path]] = None,
        ws_encoding: str = "json",
        parse_json: bool = True,
        raise_on_error: bool = False,
        max_http_retries: int = _MAX_HTTP_RETRIES,
    ):
        """
        Args:
            api_key: DNSE API key. Defaults to env ``api-key``.
            api_secret: DNSE API secret. Defaults to env ``secret-key``.
            base_url: REST base URL.
            ws_url: WebSocket gateway base URL.
            api_version: Sent as ``version`` header (default official SDK: ``2026-07-23``).
            env_file: Optional path to ``.env``.
            ws_encoding: Default WS encoding: ``json`` or ``msgpack``.
            parse_json: Parse REST response bodies as JSON when possible.
            raise_on_error: If True, raise ``DNSEAPIError`` when HTTP status >= 400.
            max_http_retries: Retries on HTTP 429 (honours Retry-After when present).
        """
        self.api_key, self.api_secret = _load_credentials(api_key, api_secret, env_file)
        self.base_url = base_url.rstrip("/")
        self.ws_url = ws_url.rstrip("/")
        self.ws_encoding = ws_encoding
        self.parse_json = parse_json
        self.raise_on_error = raise_on_error
        self.max_http_retries = max(1, int(max_http_retries))

        self._rest = DNSEClient(
            api_key=self.api_key,
            api_secret=self.api_secret,
            base_url=self.base_url,
            api_version=api_version,
        )
        self._ws: Optional[HardenedTradingClient] = None
        self._account_cache: Optional[JsonDict] = None
        self._trading_token: Optional[str] = None
        self._last_rate_limit: Optional[RateLimitInfo] = None
        self._resources_ready = False
        # Lazy resource facades (set on first access via properties)
        self._accounts_res: Optional[AccountsResource] = None
        self._orders_res: Optional[OrdersResource] = None
        self._positions_res: Optional[PositionsResource] = None
        self._market_res: Optional[MarketResource] = None
        self._registration_res: Optional[RegistrationResource] = None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def set_trading_token(self, token: Optional[str]) -> None:
        """Store trading token for subsequent order / PnL / close mutations."""
        self._trading_token = str(token) if token else None

    def clear_trading_token(self) -> None:
        self._trading_token = None

    @property
    def trading_token(self) -> Optional[str]:
        return self._trading_token

    def _resolve_trading_token(self, trading_token: Optional[str] = None) -> str:
        token = trading_token or self._trading_token or os.getenv("TRADING_TOKEN")
        if not token:
            raise ValueError(
                "trading_token required (pass explicitly, call set_trading_token, or set TRADING_TOKEN)"
            )
        return str(token)

    @property
    def accounts(self) -> AccountsResource:
        if self._accounts_res is None:
            self._accounts_res = AccountsResource(self)
        return self._accounts_res

    @property
    def orders(self) -> OrdersResource:
        if self._orders_res is None:
            self._orders_res = OrdersResource(self)
        return self._orders_res

    @property
    def positions(self) -> PositionsResource:
        if self._positions_res is None:
            self._positions_res = PositionsResource(self)
        return self._positions_res

    @property
    def market(self) -> MarketResource:
        if self._market_res is None:
            self._market_res = MarketResource(self)
        return self._market_res

    @property
    def registration(self) -> RegistrationResource:
        if self._registration_res is None:
            self._registration_res = RegistrationResource(self)
        return self._registration_res

    @property
    def last_rate_limit(self) -> Optional[RateLimitInfo]:
        return self._last_rate_limit

    def _raise_for_status(
        self,
        status: int,
        parsed: Any,
        *,
        method: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        code = _extract_error_code(parsed)
        msg = _extract_error_message(parsed, f"HTTP {status}")
        rl = parse_rate_limit_info(headers) if headers else None
        if rl:
            self._last_rate_limit = rl
        retry_after = None
        if headers:
            raw = headers.get("Retry-After") or headers.get("retry-after")
            if raw:
                try:
                    retry_after = float(raw)
                except (TypeError, ValueError):
                    retry_after = None
        if status == 429:
            raise DNSERateLimitError(
                msg,
                status=status,
                code=code,
                body=parsed,
                method=method,
                rate_limit_info=rl,
                retry_after=retry_after,
            )
        if code in TOKEN_EXPIRY_CODES or (
            status in (401, 403) and code and "TOKEN" in str(code).upper()
        ):
            raise DNSESessionExpiredError(
                msg, status=status, code=code, body=parsed, method=method
            )
        if status in (401, 403):
            raise DNSEAuthError(msg, status=status, code=code, body=parsed, method=method)
        raise DNSEAPIError(msg, status=status, code=code, body=parsed, method=method)

    def _wrap(self, status: Any, body: Any, *, method: str) -> Response:
        if status is None and body is None:
            # dry_run
            return 0, None
        parsed = _parse_body(body) if self.parse_json else body
        code = int(status)
        if self.raise_on_error and code >= 400:
            self._raise_for_status(code, parsed, method=method)
        return code, parsed

    def _call(self, method_name: str, fn: Callable[..., Tuple[Any, Any]], *args, **kwargs) -> Response:
        last_status: Any = None
        last_body: Any = None
        for attempt in range(self.max_http_retries):
            try:
                status, body = fn(*args, **kwargs)
            except DNSEAPIError:
                raise
            except Exception as exc:
                raise DNSEAPIError(
                    f"Transport/client error: {exc}",
                    status=None,
                    code=type(exc).__name__,
                    body=None,
                    method=method_name,
                ) from exc

            last_status, last_body = status, body
            # dry_run
            if status is None and body is None:
                return 0, None

            code = int(status)
            if code == 429 and attempt + 1 < self.max_http_retries:
                parsed = _parse_body(body) if self.parse_json else body
                delay = _RETRY_BASE_DELAY * (2**attempt)
                time.sleep(delay)
                continue
            return self._wrap(status, body, method=method_name)

        return self._wrap(last_status, last_body, method=method_name)

    @property
    def rest(self) -> DNSEClient:
        """Underlying ``dnse.api.client.DNSEClient`` instance."""
        return self._rest

    @property
    def ws(self) -> Optional[TradingClient]:
        """Underlying hardened ``TradingClient`` after ``ws_connect``."""
        return self._ws

    @property
    def ws_is_healthy(self) -> bool:
        """True when WS is connected, authenticated and heartbeat is healthy."""
        return bool(self._ws and self._ws.is_healthy)

    @property
    def ws_is_connected(self) -> bool:
        """True when WS socket is up and authenticated."""
        return bool(self._ws and getattr(self._ws, "is_connected", False))

    # ------------------------------------------------------------------
    # Account helpers
    # ------------------------------------------------------------------
    def get_accounts(self, dry_run: bool = False) -> Response:
        """
        Lấy thông tin NĐT và danh sách tiểu khoản.

        Args:
            dry_run: Chỉ build request, không gọi mạng.

        Returns:
            ``(200, dict)`` ví dụ thực tế::

                {
                  "name": "...",
                  "custodyCode": "064C5CHE91",
                  "investorId": "1000602800",
                  "accounts": [{"id": "0003863448", "dealAccount": true, ...}]
                }

        Raises:
            DNSEAPIError: Khi ``raise_on_error=True`` và HTTP >= 400.
        """
        status, data = self._call("get_accounts", self._rest.get_accounts, dry_run=dry_run)
        if status == 200 and isinstance(data, dict):
            self._account_cache = data
        return status, data

    def default_account_no(self, refresh: bool = False) -> Optional[str]:
        """Trả về ``accounts[0].id`` (ví dụ ``0003863448``)."""
        if refresh or not self._account_cache:
            self.get_accounts()
        if not self._account_cache:
            return None
        accounts = self._account_cache.get("accounts") or []
        if accounts and isinstance(accounts[0], dict) and accounts[0].get("id"):
            return str(accounts[0]["id"])
        return None

    def investor_id(self, refresh: bool = False) -> Optional[str]:
        """Trả về ``investorId`` từ ``get_accounts``."""
        if refresh or not self._account_cache:
            self.get_accounts()
        if not self._account_cache:
            return None
        value = self._account_cache.get("investorId")
        return str(value) if value is not None else None

    def custody_code(self, refresh: bool = False) -> Optional[str]:
        """Trả về ``custodyCode`` từ ``get_accounts``."""
        if refresh or not self._account_cache:
            self.get_accounts()
        if not self._account_cache:
            return None
        value = self._account_cache.get("custodyCode")
        return str(value) if value is not None else None

    def _account(self, account_no: Optional[str]) -> str:
        account_no = account_no or self.default_account_no()
        if not account_no:
            raise ValueError("account_no is required (pass explicitly or call get_accounts first)")
        return account_no

    # ------------------------------------------------------------------
    # Trading API
    # ------------------------------------------------------------------
    def get_balances(self, account_no: Optional[str] = None, dry_run: bool = False) -> Response:
        """
        Số dư tiền / ký quỹ của tiểu khoản.

        Returns:
            ``(200, {"stock": {...}, "derivative": {...}})``
        """
        return self._call(
            "get_balances",
            self._rest.get_balances,
            self._account(account_no),
            dry_run=dry_run,
        )

    def get_loan_packages(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        symbol: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Danh sách gói vay (cần khi đặt lệnh / PPSE).

        Returns:
            ``(200, {"symbol": "HPG", "loanPackages": [{"id": 1775, "name": "GD Tiền mặt", ...}, ...]})``
        """
        return self._call(
            "get_loan_packages",
            self._rest.get_loan_packages,
            self._account(account_no),
            market_type,
            symbol=symbol,
            dry_run=dry_run,
        )

    def get_ppse(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        symbol: str = "HPG",
        price: Union[int, float] = 0,
        loan_package_id: Optional[Union[int, str]] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Sức mua / sức bán (PPSE) trước khi đặt lệnh.

        Args:
            price: Giá tham chiếu (với cổ phiếu thường là giá * 1000, ví dụ HPG ``22550``).
            loan_package_id: Id gói vay. Nếu ``None``, lấy gói đầu tiên từ ``get_loan_packages``.

        Returns:
            ``(200, {"qmaxBuy": 0, "qmaxSell": 0, "price": 22550, "pp0Buy": 0})``

        Errors (thực tế):
            HTTP 400 ``RESOURCE_NOT_FOUND`` — ``loanPackageId`` không tồn tại.
        """
        account_no = self._account(account_no)
        if loan_package_id is None:
            _, packages = self.get_loan_packages(account_no, market_type, symbol=symbol)
            loan_package_id = None
            if isinstance(packages, dict):
                items = packages.get("loanPackages") or []
                if items:
                    loan_package_id = items[0].get("id")
            if loan_package_id is None:
                raise ValueError("loan_package_id is required (none found for symbol)")
        return self._call(
            "get_ppse",
            self._rest.get_ppse,
            account_no,
            market_type,
            symbol,
            price,
            loan_package_id,
            dry_run=dry_run,
        )

    def get_orders(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        page_index: Optional[int] = 0,
        page_size: Optional[int] = 50,
        dry_run: bool = False,
    ) -> Response:
        """
        Sổ lệnh trong ngày (API ``2026-07-23``+: bắt buộc ``pageIndex``/``pageSize``).

        Supports ``orderCategory`` ``NORMAL`` | ``STOP`` | ``OCO`` and ``marketType``
        ``STOCK`` | ``DERIVATIVE`` | ``BOND`` per DNSE changelog 2026-08-06.
        ``orderId`` in response is ``string``.
        """
        return self._call(
            "get_orders",
            self._rest.get_orders,
            self._account(account_no),
            market_type,
            order_category=order_category,
            page_index=page_index,
            page_size=page_size,
            dry_run=dry_run,
        )

    def get_order_detail(
        self,
        order_id: Union[str, int],
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        dry_run: bool = False,
    ) -> Response:
        """
        Chi tiết một lệnh theo ``order_id``.

        Errors (thực tế):
            HTTP 400 ``RESOURCE_NOT_FOUND`` — không tìm thấy order id.
        """
        return self._call(
            "get_order_detail",
            self._rest.get_order_detail,
            self._account(account_no),
            order_id,
            market_type,
            order_category=order_category,
            dry_run=dry_run,
        )

    def get_execution_detail(
        self,
        order_id: Union[str, int],
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: str = "NORMAL",
        dry_run: bool = False,
    ) -> Response:
        """
        Chi tiết khớp lệnh theo ``order_id``.

        Errors (thực tế):
            HTTP 400 ``RESOURCE_NOT_FOUND`` — không tìm thấy order id.
        """
        return self._call(
            "get_execution_detail",
            self._rest.get_execution_detail,
            self._account(account_no),
            order_id,
            market_type,
            order_category=order_category,
            dry_run=dry_run,
        )

    def get_order_history(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        page_size: Optional[int] = None,
        page_index: Optional[int] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Lịch sử lệnh. ``from_date`` / ``to_date`` dạng ``YYYY-MM-DD``.

        Returns:
            ``(200, {"accountNo": "...", "data": [...], "total": N, ...})``
        """
        return self._call(
            "get_order_history",
            self._rest.get_order_history,
            self._account(account_no),
            market_type,
            from_date=from_date,
            to_date=to_date,
            page_size=page_size,
            page_index=page_index,
            dry_run=dry_run,
        )

    def get_corporate_action_history(
        self,
        account_no: Optional[str] = None,
        symbol: Optional[str] = None,
        ca_type: Optional[str] = None,
        ca_status: Optional[str] = None,
        page_index: Optional[int] = None,
        page_size: Optional[int] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Lịch sử quyền / corporate action.

        Returns:
            ``(200, {"accountNo": "...", "data": {"cashDividend": [], ...}, "pagination": {...}})``
        """
        return self._call(
            "get_corporate_action_history",
            self._rest.get_corporate_action_history,
            self._account(account_no),
            symbol=symbol,
            ca_type=ca_type,
            ca_status=ca_status,
            page_index=page_index,
            page_size=page_size,
            dry_run=dry_run,
        )

    def get_positions(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        dry_run: bool = False,
    ) -> Response:
        """Danh sách vị thế. ``market_type``: ``STOCK`` | ``DERIVATIVE``."""
        return self._call(
            "get_positions",
            self._rest.get_positions,
            self._account(account_no),
            market_type,
            dry_run=dry_run,
        )

    def get_position_by_id(
        self,
        position_id: Union[str, int],
        market_type: str = "STOCK",
        dry_run: bool = False,
    ) -> Response:
        """
        Chi tiết vị thế theo id.

        Errors (thực tế):
            HTTP 404 ``RESOURCE_NOT_FOUND`` — ``deal not found``.
        """
        return self._call(
            "get_position_by_id",
            self._rest.get_position_by_id,
            market_type,
            position_id,
            dry_run=dry_run,
        )

    def get_close_price(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Giá đóng cửa / giá tham chiếu gần nhất.

        Returns:
            ``(200, {"prices": [{"symbol": "HPG", "closePrice": 22.55, "boardId": "G1", ...}]})``
        """
        return self._call(
            "get_close_price",
            self._rest.get_close_price,
            symbol,
            board_id=board_id,
            dry_run=dry_run,
        )

    def send_email_otp(self, dry_run: bool = False) -> Response:
        """
        Gửi OTP qua email đã đăng ký (cần trước ``create_trading_token``).

        Returns (thực tế):
            ``(200, {"status": 200, "code": "OA-000", "message": "OK"})``

        Note:
            Gọi live sẽ gửi email OTP thật.
        """
        return self._call("send_email_otp", self._rest.send_email_otp, dry_run=dry_run)

    def create_trading_token(
        self,
        passcode: str,
        otp_type: str = "email_otp",
        dry_run: bool = False,
    ) -> Response:
        """
        Tạo trading token từ OTP.

        Args:
            passcode: Mã OTP nhận được.
            otp_type: Thường ``email_otp``.

        Errors (thực tế):
            HTTP 500 ``OA-301`` / ``INVALID_OTP`` — OTP sai, hết hạn hoặc chưa request.
        """
        return self._call(
            "create_trading_token",
            self._rest.create_trading_token,
            otp_type,
            passcode,
            dry_run=dry_run,
        )

    # ------------------------------------------------------------------
    # Order precision + full placement flow
    # ------------------------------------------------------------------
    def get_order_limits(self, symbol: str, board_id: str = "G1") -> OrderLimits:
        """
        Lấy trần/sàn/tick/lot từ ``get_security_definition``.

        Market data trả giá *display* (nghìn đồng). Limits được quy đổi sang VND.
        Retries briefly on HTTP 429 rate-limit.
        """
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            status, body = self.get_security_definition(symbol)
            if status == 429:
                time.sleep(1.5 * (attempt + 1))
                last_exc = DNSEAPIError(
                    f"Rate limited loading security definition for {symbol}",
                    status=status,
                    code=_extract_error_code(body),
                    body=body,
                    method="get_order_limits",
                )
                continue
            if status >= 400:
                raise DNSEAPIError(
                    f"Cannot load security definition for {symbol}",
                    status=status,
                    code=_extract_error_code(body),
                    body=body,
                    method="get_order_limits",
                )
            return limits_from_secdef(body, board_id=board_id)
        assert last_exc is not None
        raise last_exc

    def normalize_order_price(
        self,
        symbol: str,
        price: Union[int, float],
        *,
        board_id: str = "G1",
        unit: str = "auto",
        clamp: bool = True,
        mode: str = "nearest",
    ) -> Dict[str, Any]:
        """
        Chuẩn hóa giá lệnh theo tick HOSE + band trần/sàn.

        Args:
            price: Có thể là VND (``22550``) hoặc display (``22.55``).
            unit: ``auto`` | ``vnd`` | ``display``.

        Returns:
            ``{"price_vnd", "price_display", "tick_size_vnd", "notes", "limits"}``
        """
        limits = self.get_order_limits(symbol, board_id=board_id)
        result = normalize_stock_order_price(
            price,
            unit=unit,
            floor_vnd=limits.floor_vnd,
            ceiling_vnd=limits.ceiling_vnd,
            clamp=clamp,
            mode=mode,
        )
        result["limits"] = limits.to_dict()
        return result

    def normalize_order_quantity(
        self,
        quantity: Union[int, float],
        *,
        lot_size: int = 100,
        mode: str = "down",
    ) -> Dict[str, Any]:
        """Chuẩn hóa khối lượng theo lot (cổ phiếu G1: 100)."""
        return normalize_stock_order_quantity(quantity, lot_size=lot_size, mode=mode)

    def build_stock_order(
        self,
        symbol: str,
        side: str,
        price: Union[int, float],
        quantity: Union[int, float],
        *,
        account_no: Optional[str] = None,
        order_type: str = "LO",
        loan_package_id: Optional[Union[int, str]] = None,
        board_id: str = "G1",
        price_unit: str = "auto",
        market_type: str = "STOCK",
        clamp_price: bool = True,
        check_ppse: bool = True,
    ) -> Dict[str, Any]:
        """
        Build payload lệnh cổ phiếu đã chuẩn hóa precision.

        Returns dict:
          ``payload``, ``price_meta``, ``quantity_meta``, ``ppse``, ``limits``, ``warnings``
        """
        account_no = self._account(account_no)
        side = side.upper()
        if side not in ("NB", "NS"):
            raise OrderValidationError("side must be NB (buy) or NS (sell)")
        order_type = order_type.upper()

        limits = self.get_order_limits(symbol, board_id=board_id)
        if not limits.is_tradable:
            raise OrderValidationError(
                f"Symbol {symbol} not tradable "
                f"(securityStatus={limits.security_status}, "
                f"method={limits.trading_method_status}, "
                f"sanction={limits.trading_sanction_status}). "
                f"API may return CAN_NOT_PLACE_ORDER_ON_HALTED_SYMBOL."
            )

        price_meta = normalize_stock_order_price(
            price,
            unit=price_unit,
            floor_vnd=limits.floor_vnd,
            ceiling_vnd=limits.ceiling_vnd,
            clamp=clamp_price,
        )
        price_meta["limits"] = limits.to_dict()
        qty_meta = self.normalize_order_quantity(quantity, lot_size=limits.lot_size)
        price_vnd = int(price_meta["price_vnd"])
        qty = int(qty_meta["quantity"])

        if loan_package_id is None:
            _, loans = self.get_loan_packages(account_no, market_type, symbol=symbol)
            packages = (loans or {}).get("loanPackages") if isinstance(loans, dict) else []
            if not packages:
                raise OrderValidationError(f"No loan packages for {symbol}")
            loan_package_id = packages[0]["id"]

        warnings: List[str] = []
        warnings.extend(price_meta.get("notes") or [])
        warnings.extend(qty_meta.get("notes") or [])
        warnings.extend(limits.tradability_warnings)

        ppse = None
        if check_ppse:
            status, ppse = self.get_ppse(
                account_no,
                market_type,
                symbol,
                price_vnd,
                loan_package_id,
            )
            if status >= 400:
                raise DNSEAPIError(
                    "get_ppse failed while building order",
                    status=status,
                    code=_extract_error_code(ppse),
                    body=ppse,
                    method="build_stock_order",
                )
            qmax_buy = int((ppse or {}).get("qmaxBuy") or 0)
            qmax_sell = int((ppse or {}).get("qmaxSell") or 0)
            # qmax is in shares; lot-constrained max buy
            lot_buy_max = (qmax_buy // limits.lot_size) * limits.lot_size
            lot_sell_max = (qmax_sell // limits.lot_size) * limits.lot_size
            if side == "NB" and qty > qmax_buy:
                warnings.append(
                    f"quantity {qty} > qmaxBuy {qmax_buy} (risk QMAX_EXCEED)"
                )
            if side == "NB" and lot_buy_max < limits.lot_size:
                warnings.append(
                    f"qmaxBuy {qmax_buy} < lot {limits.lot_size} "
                    f"(cannot place minimum lot; effectiveLotMax={lot_buy_max})"
                )
            if side == "NS" and qty > qmax_sell:
                warnings.append(
                    f"quantity {qty} > qmaxSell {qmax_sell} (risk QMAX_EXCEED)"
                )
            notional = price_vnd * qty
            warnings.append(f"estimated_notional_vnd={notional}")

        payload = {
            "accountNo": account_no,
            "symbol": symbol.upper(),
            "side": side,
            "orderType": order_type,
            "price": price_vnd if order_type == "LO" else 0,
            "quantity": qty,
            "loanPackageId": int(loan_package_id),
        }
        return {
            "payload": payload,
            "market_type": market_type,
            "price_meta": price_meta,
            "quantity_meta": qty_meta,
            "ppse": ppse,
            "limits": limits.to_dict(),
            "warnings": warnings,
        }

    def read_email_otp(
        self,
        *,
        timeout: float = 90.0,
        poll_interval: float = 3.0,
        sender_contains: str = "dnse.com",
        subject_contains: str = "OTP",
        after_ts: Optional[float] = None,
    ) -> str:
        """
        Đọc OTP 6 số từ email DNSE qua IMAP.

        Cần ``EMAIL_ADDRESS`` + ``EMAIL_PASSWORD`` (hoặc ``EMAIL_APP_PASSWORD``) trong ``.env``.
        Chỉ nhận mail từ ``*dnse.com*`` / subject chứa ``OTP``.
        """
        return read_email_otp(
            timeout=timeout,
            poll_interval=poll_interval,
            sender_contains=sender_contains,
            subject_contains=subject_contains,
            after_ts=after_ts,
        )

    def obtain_trading_token(
        self,
        *,
        otp: Optional[str] = None,
        otp_type: str = "email_otp",
        send_otp: bool = True,
        read_from_email: bool = True,
        email_timeout: float = 90.0,
    ) -> Dict[str, Any]:
        """
        Luồng OTP đầy đủ: gửi email OTP → đọc OTP → tạo trading token.

        OTP resolution order:
          1. ``otp`` argument
          2. env ``TRADING_OTP`` / ``DNSE_OTP``
          3. IMAP email (nếu ``read_from_email=True``)

        Returns:
            ``{"trading_token", "otp", "send_status", "token_status", "token_body"}``
        """
        import time as _time

        send_status, send_body = None, None
        send_ts = _time.time()
        if send_otp:
            send_status, send_body = self.send_email_otp()
            if send_status >= 400:
                raise DNSEAPIError(
                    "send_email_otp failed",
                    status=send_status,
                    code=_extract_error_code(send_body),
                    body=send_body,
                    method="obtain_trading_token",
                )
            send_ts = _time.time()

        resolved = resolve_otp(
            otp,
            send_time=send_ts,
            wait_email=read_from_email,
            timeout=email_timeout,
        )
        token_status, token_body = self.create_trading_token(resolved, otp_type=otp_type)
        if token_status >= 400:
            raise DNSEAPIError(
                "create_trading_token failed",
                status=token_status,
                code=_extract_error_code(token_body),
                body=token_body,
                method="obtain_trading_token",
            )

        trading_token = None
        if isinstance(token_body, dict):
            for key in ("tradingToken", "trading_token", "token", "data"):
                val = token_body.get(key)
                if isinstance(val, str) and val:
                    trading_token = val
                    break
                if isinstance(val, dict):
                    trading_token = (
                        val.get("tradingToken")
                        or val.get("trading_token")
                        or val.get("token")
                    )
                    if trading_token:
                        break
        if not trading_token:
            raise DNSEAPIError(
                "Trading token field not found in response",
                status=token_status,
                body=token_body,
                method="obtain_trading_token",
            )
        return {
            "trading_token": trading_token,
            "otp": resolved,
            "send_status": send_status,
            "send_body": send_body,
            "token_status": token_status,
            "token_body": token_body,
        }

    def place_stock_order(
        self,
        symbol: str,
        side: str,
        price: Union[int, float],
        quantity: Union[int, float],
        *,
        trading_token: Optional[str] = None,
        otp: Optional[str] = None,
        obtain_token: bool = False,
        account_no: Optional[str] = None,
        order_type: str = "LO",
        loan_package_id: Optional[Union[int, str]] = None,
        board_id: str = "G1",
        price_unit: str = "auto",
        market_type: str = "STOCK",
        order_category: str = "NORMAL",
        clamp_price: bool = True,
        check_ppse: bool = True,
        allow_qmax_warning: bool = False,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """
        Luồng đặt lệnh trọn vẹn: chuẩn hóa price/qty → (OTP/token) → ``post_order``.

        Set ``obtain_token=True`` để tự ``send_email_otp`` + đọc OTP email + tạo token.
        """
        built = self.build_stock_order(
            symbol,
            side,
            price,
            quantity,
            account_no=account_no,
            order_type=order_type,
            loan_package_id=loan_package_id,
            board_id=board_id,
            price_unit=price_unit,
            market_type=market_type,
            clamp_price=clamp_price,
            check_ppse=check_ppse,
        )
        warnings = list(built["warnings"])
        if not allow_qmax_warning and any("QMAX_EXCEED" in w for w in warnings):
            raise OrderValidationError("; ".join(warnings))
        if not allow_qmax_warning and any("cannot place minimum lot" in w for w in warnings):
            raise OrderValidationError("; ".join(warnings))

        token_info = None
        if obtain_token:
            token_info = self.obtain_trading_token(otp=otp, send_otp=True, read_from_email=True)
            trading_token = token_info["trading_token"]
        if not trading_token:
            # Prefer email OTP over TRADING_TOKEN shortcut (aligned with auto-bot).
            token_info = self.obtain_trading_token(otp=otp, send_otp=True, read_from_email=True)
            trading_token = token_info["trading_token"]
        if not trading_token:
            raise ValueError(
                "trading_token required (pass trading_token= or obtain_token=True "
                "for send_email_otp → IMAP → create_trading_token)"
            )

        status, body = self.post_order(
            built["payload"],
            trading_token=trading_token,
            market_type=market_type,
            order_category=order_category,
            dry_run=dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                _extract_error_message(body, f"post_order failed HTTP {status}"),
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="place_stock_order",
            )
        return {
            "status": status,
            "body": body,
            "built": built,
            "token_info": token_info,
            "warnings": warnings,
            "order_id": body.get("id") if isinstance(body, dict) else None,
        }

    def modify_stock_order(
        self,
        order_id: Union[str, int],
        *,
        price: Optional[Union[int, float]] = None,
        quantity: Optional[Union[int, float]] = None,
        symbol: Optional[str] = None,
        trading_token: Optional[str] = None,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: str = "NORMAL",
        board_id: str = "G1",
        price_unit: str = "auto",
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """
        Sửa lệnh: chuẩn hóa price/qty rồi ``put_order``.

        Nếu truyền ``symbol`` thì price được normalize theo secdef.
        """
        if price is None and quantity is None:
            raise ValueError("modify_stock_order requires price and/or quantity")
        if not trading_token:
            trading_token = os.getenv("TRADING_TOKEN")
        if not trading_token:
            raise ValueError("trading_token required")

        payload: JsonDict = {}
        meta: Dict[str, Any] = {}
        if price is not None:
            if symbol:
                price_meta = self.normalize_order_price(
                    symbol, price, board_id=board_id, unit=price_unit
                )
                payload["price"] = int(price_meta["price_vnd"])
                meta["price_meta"] = price_meta
            else:
                payload["price"] = int(to_vnd_price(price, unit=price_unit))
        if quantity is not None:
            qty_meta = self.normalize_order_quantity(quantity)
            payload["quantity"] = int(qty_meta["quantity"])
            meta["quantity_meta"] = qty_meta

        status, body = self.put_order(
            order_id,
            payload,
            trading_token=trading_token,
            account_no=account_no,
            market_type=market_type,
            order_category=order_category,
            dry_run=dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                _extract_error_message(body, f"put_order failed HTTP {status}"),
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="modify_stock_order",
            )
        return {"status": status, "body": body, "payload": payload, **meta}

    def cancel_stock_order(
        self,
        order_id: Union[str, int],
        *,
        trading_token: Optional[str] = None,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: str = "NORMAL",
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Hủy lệnh với error wrapping rõ ràng."""
        if not trading_token:
            trading_token = os.getenv("TRADING_TOKEN")
        if not trading_token:
            raise ValueError("trading_token required")
        status, body = self.cancel_order(
            order_id,
            trading_token=trading_token,
            account_no=account_no,
            market_type=market_type,
            order_category=order_category,
            dry_run=dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                _extract_error_message(body, f"cancel_order failed HTTP {status}"),
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="cancel_stock_order",
            )
        return {"status": status, "body": body}

    # ------------------------------------------------------------------
    # Derivative (index futures) helpers
    # ------------------------------------------------------------------
    def list_derivative_instruments(
        self,
        *,
        security_group_id: str = "FU",
        market_id: str = "DVX",
        limit: int = 100,
        page: int = 1,
        enrich_quotes: bool = True,
    ) -> List[JsonDict]:
        """
        Danh sách HĐTL đang niêm yết (``securityGroupId=FU``, ``marketId=DVX``).

        Mỗi phần tử gồm ``symbol`` (mã hợp đồng, vd ``41I1G8000``), ``symbolType``
        (vd ``VN30F1M``), và optionally ``quote`` / ``trade`` / ``secdef``.
        """
        status, body = self.get_instruments(
            security_group_id=security_group_id,
            market_id=market_id,
            limit=limit,
            page=page,
        )
        if status >= 400:
            raise DNSEAPIError(
                "get_instruments(FU) failed",
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="list_derivative_instruments",
            )
        rows = (body or {}).get("data") if isinstance(body, dict) else body
        instruments: List[JsonDict] = []
        for row in rows or []:
            item = dict(row)
            item["contract_symbol"] = row.get("symbol")
            item["trading_symbol"] = row.get("symbolType") or row.get("symbol")
            if enrich_quotes:
                code = str(row.get("symbol") or "")
                st_sd, sd = self.get_security_definition(code)
                item["secdef_status"] = st_sd
                item["secdef"] = sd
                st_q, q = self.get_latest_quote(code, board_id="G1")
                item["quote_status"] = st_q
                quotes = (q or {}).get("quotes") if isinstance(q, dict) else None
                item["quote"] = (quotes or [None])[0]
                st_t, t = self.get_latest_trade(code, board_id="G1")
                item["trade_status"] = st_t
                trades = (t or {}).get("trades") if isinstance(t, dict) else None
                item["trade"] = (trades or [None])[0]
            instruments.append(item)
        return instruments

    def resolve_derivative_instrument(self, symbol: str) -> JsonDict:
        """
        Resolve ``VN30F1M`` / ``41I1G8000`` → contract + trading symbol.

        Returns:
            ``{"contract_symbol", "trading_symbol", "symbol_type", "name", "raw"}``
        """
        needle = (symbol or "").strip().upper()
        if not needle:
            raise OrderValidationError("Empty derivative symbol")
        status, body = self.get_instruments(security_group_id="FU", market_id="DVX", limit=100)
        if status >= 400:
            raise DNSEAPIError(
                "Cannot list FU instruments",
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="resolve_derivative_instrument",
            )
        rows = (body or {}).get("data") if isinstance(body, dict) else body
        for row in rows or []:
            code = str(row.get("symbol") or "").upper()
            stype = str(row.get("symbolType") or "").upper()
            if needle in {code, stype}:
                return {
                    "contract_symbol": row.get("symbol"),
                    "trading_symbol": row.get("symbolType") or row.get("symbol"),
                    "symbol_type": row.get("symbolType"),
                    "name": row.get("name") or row.get("shortName"),
                    "raw": row,
                }
        raise OrderValidationError(f"Derivative symbol not found in FU list: {symbol}")

    def get_derivative_order_limits(
        self,
        symbol: str,
        board_id: str = "G1",
    ) -> DerivativeOrderLimits:
        """Trần/sàn/tick/lot phái sinh (giá điểm chỉ số, tick 0.1, lot 1)."""
        resolved = self.resolve_derivative_instrument(symbol)
        contract = str(resolved["contract_symbol"])
        body: Any = None
        status = 0
        last_err: Optional[DNSEAPIError] = None
        for attempt in range(4):
            status, body = self.get_security_definition(contract)
            if status == 200 and body:
                break
            if status == 429:
                time.sleep(0.6 * (attempt + 1))
                continue
            last_err = DNSEAPIError(
                f"Cannot load derivative secdef for {contract}",
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="get_derivative_order_limits",
            )
            if status >= 500:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise last_err
        if status >= 400 or not body:
            raise last_err or DNSEAPIError(
                f"Cannot load derivative secdef for {contract}",
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="get_derivative_order_limits",
            )
        return limits_from_derivative_secdef(
            body,
            board_id=board_id,
            symbol_type=str(resolved.get("symbol_type") or ""),
            tick=DERIVATIVE_TICK_SIZE,
            lot_size=DERIVATIVE_LOT_SIZE,
        )

    def build_derivative_order(
        self,
        symbol: str,
        side: str,
        price: Union[int, float],
        quantity: Union[int, float] = 1,
        *,
        account_no: Optional[str] = None,
        order_type: str = "LO",
        loan_package_id: Optional[Union[int, str]] = None,
        board_id: str = "G1",
        clamp_price: bool = True,
        check_ppse: bool = True,
        order_symbol: str = "contract",
    ) -> Dict[str, Any]:
        """
        Build payload lệnh phái sinh đã chuẩn hóa.

        Args:
            symbol: ``VN30F1M`` hoặc mã hợp đồng ``41I1G8000``.
            order_symbol: ``contract`` → mã hợp đồng (khuyến nghị; ``VN30F1M``
                có thể trả ``STOCK_PRICE_UNDEFINED``); ``trading`` → ``symbolType``.
        """
        account_no = self._account(account_no)
        side = side.upper()
        if side not in ("NB", "NS"):
            raise OrderValidationError("side must be NB (buy) or NS (sell)")
        order_type = order_type.upper()

        resolved = self.resolve_derivative_instrument(symbol)
        contract = str(resolved["contract_symbol"])
        trading = str(resolved["trading_symbol"])
        limits = self.get_derivative_order_limits(contract, board_id=board_id)
        if not limits.is_tradable:
            raise OrderValidationError(
                f"Derivative {trading} not tradable "
                f"(securityStatus={limits.security_status})"
            )

        price_meta = normalize_derivative_order_price(
            price,
            floor=limits.floor,
            ceiling=limits.ceiling,
            tick=limits.tick_size,
            clamp=clamp_price,
        )
        qty_meta = self.normalize_order_quantity(
            quantity, lot_size=limits.lot_size, mode="down"
        )
        price_pts = float(price_meta["price"])
        qty = int(qty_meta["quantity"])

        if loan_package_id is None:
            _, loans = self.get_loan_packages(
                account_no, "DERIVATIVE", symbol=trading
            )
            packages = (loans or {}).get("loanPackages") if isinstance(loans, dict) else []
            if not packages:
                raise OrderValidationError(f"No DERIVATIVE loan packages for {trading}")
            loan_package_id = packages[0]["id"]

        warnings: List[str] = []
        warnings.extend(price_meta.get("notes") or [])
        warnings.extend(qty_meta.get("notes") or [])

        ppse = None
        if check_ppse:
            # PPSE accepts contract code; symbolType often returns price=0.
            status, ppse = self.get_ppse(
                account_no,
                "DERIVATIVE",
                contract,
                price_pts,
                loan_package_id,
            )
            if status >= 400:
                raise DNSEAPIError(
                    "get_ppse(DERIVATIVE) failed",
                    status=status,
                    code=_extract_error_code(ppse),
                    body=ppse,
                    method="build_derivative_order",
                )
            qmax_buy = int((ppse or {}).get("qmaxBuy") or 0)
            qmax_sell = int((ppse or {}).get("qmaxSell") or 0)
            if side == "NB" and qty > qmax_buy:
                warnings.append(f"quantity {qty} > qmaxBuy {qmax_buy} (risk QMAX_EXCEED)")
            if side == "NS" and qty > qmax_sell:
                warnings.append(f"quantity {qty} > qmaxSell {qmax_sell} (risk QMAX_EXCEED)")
            if side == "NB" and qmax_buy < limits.lot_size:
                warnings.append(
                    f"qmaxBuy {qmax_buy} < lot {limits.lot_size} "
                    f"(insufficient derivative margin / remainSecure)"
                )

        order_sym = trading if order_symbol == "trading" else contract
        payload = {
            "accountNo": account_no,
            "symbol": order_sym,
            "side": side,
            "orderType": order_type,
            "price": price_pts if order_type == "LO" else 0,
            "quantity": qty,
            "loanPackageId": int(loan_package_id),
        }
        return {
            "payload": payload,
            "market_type": "DERIVATIVE",
            "resolved": resolved,
            "price_meta": price_meta,
            "quantity_meta": qty_meta,
            "ppse": ppse,
            "limits": limits.to_dict(),
            "warnings": warnings,
        }

    def place_derivative_order(
        self,
        symbol: str,
        side: str,
        price: Union[int, float],
        quantity: Union[int, float] = 1,
        *,
        trading_token: Optional[str] = None,
        otp: Optional[str] = None,
        obtain_token: bool = False,
        account_no: Optional[str] = None,
        order_type: str = "LO",
        loan_package_id: Optional[Union[int, str]] = None,
        board_id: str = "G1",
        clamp_price: bool = True,
        check_ppse: bool = True,
        allow_qmax_warning: bool = False,
        order_symbol: str = "contract",
        order_category: str = "NORMAL",
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Đặt lệnh phái sinh: chuẩn hóa → (OTP/token) → ``post_order(DERIVATIVE)``."""
        built = self.build_derivative_order(
            symbol,
            side,
            price,
            quantity,
            account_no=account_no,
            order_type=order_type,
            loan_package_id=loan_package_id,
            board_id=board_id,
            clamp_price=clamp_price,
            check_ppse=check_ppse,
            order_symbol=order_symbol,
        )
        warnings = list(built["warnings"])
        if not allow_qmax_warning and any("QMAX_EXCEED" in w for w in warnings):
            raise OrderValidationError("; ".join(warnings))
        if not allow_qmax_warning and any("insufficient derivative margin" in w for w in warnings):
            raise OrderValidationError("; ".join(warnings))

        token_info = None
        if obtain_token:
            token_info = self.obtain_trading_token(otp=otp, send_otp=True, read_from_email=True)
            trading_token = token_info["trading_token"]
        if not trading_token:
            trading_token = os.getenv("TRADING_TOKEN")
        if not trading_token:
            raise ValueError(
                "trading_token required (pass trading_token=, obtain_token=True, or TRADING_TOKEN env)"
            )

        status, body = self.post_order(
            built["payload"],
            trading_token=trading_token,
            market_type="DERIVATIVE",
            order_category=order_category,
            dry_run=dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                _extract_error_message(body, f"post_order(DERIVATIVE) failed HTTP {status}"),
                status=status,
                code=_extract_error_code(body),
                body=body,
                method="place_derivative_order",
            )
        return {
            "status": status,
            "body": body,
            "built": built,
            "token_info": token_info,
            "warnings": warnings,
            "order_id": body.get("id") if isinstance(body, dict) else None,
        }

    def post_order(
        self,
        payload: JsonDict,
        trading_token: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: str = "NORMAL",
        account_no: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Đặt lệnh mới qua official ``POST /accounts/{accountNo}/orders``.

        Supports ``orderCategory`` NORMAL/STOP/OCO and marketType STOCK/DERIVATIVE/BOND
        (see changelog 2026-08-06). ``account_no`` defaults from payload or default account.
        ``trading_token`` defaults to ``set_trading_token`` / env ``TRADING_TOKEN``.
        """
        acct = account_no or self._account(
            (payload or {}).get("accountNo") or (payload or {}).get("account_no")
        )
        return self._call(
            "post_order",
            self._rest.post_order,
            acct,
            market_type,
            payload,
            self._resolve_trading_token(trading_token),
            order_category=order_category,
            dry_run=dry_run,
        )

    def put_order(
        self,
        order_id: Union[str, int],
        payload: JsonDict,
        trading_token: Optional[str] = None,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        dry_run: bool = False,
    ) -> Response:
        """
        Sửa lệnh. ``payload`` thường ``{"price", "quantity"}``.

        Errors (thực tế):
            HTTP 400 ``INVALID_TRADING_TOKEN``.
        """
        return self._call(
            "put_order",
            self._rest.put_order,
            self._account(account_no),
            str(order_id),
            market_type,
            payload,
            self._resolve_trading_token(trading_token),
            order_category=order_category,
            dry_run=dry_run,
        )

    def cancel_order(
        self,
        order_id: Union[str, int],
        trading_token: Optional[str] = None,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        dry_run: bool = False,
    ) -> Response:
        """
        Hủy lệnh.

        Errors (thực tế):
            HTTP 400 ``INVALID_TRADING_TOKEN``.
        """
        return self._call(
            "cancel_order",
            self._rest.cancel_order,
            self._account(account_no),
            str(order_id),
            market_type,
            self._resolve_trading_token(trading_token),
            order_category=order_category,
            dry_run=dry_run,
        )

    def close_position(
        self,
        position_id: Union[str, int],
        trading_token: Optional[str] = None,
        market_type: str = "DERIVATIVE",
        dry_run: bool = False,
    ) -> Response:
        """
        Đóng vị thế phái sinh theo id.

        Args:
            market_type: Thực tế chỉ ``DERIVATIVE`` được hỗ trợ.
                ``STOCK`` trả HTTP 400 ``UNSUPPORTED_MARKET_TYPE``.

        Errors (thực tế):
            HTTP 403 ``INVALID_TRADING_TOKEN`` (DERIVATIVE + token sai).
            HTTP 400 ``UNSUPPORTED_MARKET_TYPE`` (STOCK).
        """
        return self._call(
            "close_position",
            self._rest.close_position,
            position_id,
            market_type,
            self._resolve_trading_token(trading_token),
            dry_run=dry_run,
        )

    def get_pnl_configs_position(
        self,
        position_id: Union[str, int],
        market_type: str = "DERIVATIVE",
        dry_run: bool = False,
    ) -> Response:
        """
        Lấy cấu hình TP/SL (alias → official ``GET /positions/{id}/pnl-configs``).

        Changelog 2026-08-06: endpoint mới ``/positions/{id}/pnl-configs`` (khuyến nghị).
        """
        return self._call(
            "get_pnl_configs_position",
            self._rest.get_position_pnl_configs,
            market_type,
            position_id,
            dry_run=dry_run,
        )

    def post_pnl_configs_position(
        self,
        position_id: Union[str, int],
        body: JsonDict,
        market_type: str = "DERIVATIVE",
        trading_token: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """Alias → official ``POST /positions/{id}/pnl-configs``."""
        return self._call(
            "post_pnl_configs_position",
            self._rest.post_position_pnl_configs,
            market_type,
            position_id,
            body,
            self._resolve_trading_token(trading_token),
            dry_run=dry_run,
        )

    def get_position_pnl_configs(
        self,
        position_id: Union[str, int],
        market_type: str = "DERIVATIVE",
        dry_run: bool = False,
    ) -> Response:
        """Official name for ``get_pnl_configs_position``."""
        return self.get_pnl_configs_position(
            position_id, market_type=market_type, dry_run=dry_run
        )

    def post_position_pnl_configs(
        self,
        position_id: Union[str, int],
        body: JsonDict,
        market_type: str = "DERIVATIVE",
        trading_token: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """Official name for ``post_pnl_configs_position``."""
        return self.post_pnl_configs_position(
            position_id,
            body,
            market_type=market_type,
            trading_token=trading_token,
            dry_run=dry_run,
        )

    def set_tp_sl_position(
        self,
        position_id: Union[str, int],
        *,
        trading_token: Optional[str] = None,
        market_type: str = "DERIVATIVE",
        take_profit_enabled: Optional[bool] = None,
        stop_loss_enabled: Optional[bool] = None,
        take_profit_strategy: str = "DELTA_PRICE",
        stop_loss_strategy: str = "DELTA_PRICE",
        take_profit_order_type: str = "FASTEST",
        stop_loss_order_type: str = "FASTEST",
        take_profit_delta_price: Optional[float] = None,
        stop_loss_delta_price: Optional[float] = None,
        take_profit_rate: Optional[float] = None,
        stop_loss_rate: Optional[float] = None,
        take_profit_order_delta_price: Optional[float] = None,
        stop_loss_order_delta_price: Optional[float] = None,
        trailing_enabled: Optional[bool] = None,
        entry_price: Optional[float] = None,
        side: Optional[str] = None,
        take_profit: Optional[float] = None,
        stop_loss: Optional[float] = None,
        body: Optional[JsonDict] = None,
        verify: bool = True,
        verify_retries: int = 5,
        verify_delay_sec: float = 0.35,
        dry_run: bool = False,
    ) -> Response:
        """
        Cài / cập nhật chốt lời & cắt lỗ theo position (deal) trên sàn.

        Endpoint: ``POST /accounts/positions/{id}/pnl-configs?marketType=DERIVATIVE``

        Body (OpenAPI nested)::

            {
              "takeProfit": {"enabled", "strategy", "rate|deltaPrice", "orderMethod", "orderDeltaPrice"},
              "stopLoss":  {"enabled", "strategy", "rate|deltaPrice", "orderMethod", "orderDeltaPrice"},
              "trailingEnabled": false
            }

        Sau POST, ``verify=True`` gọi GET và đối chiếu nested config.
        """
        if body is None:
            body = self.build_pnl_config_body(
                take_profit_enabled=take_profit_enabled,
                stop_loss_enabled=stop_loss_enabled,
                take_profit_strategy=take_profit_strategy,
                stop_loss_strategy=stop_loss_strategy,
                take_profit_order_type=take_profit_order_type,
                stop_loss_order_type=stop_loss_order_type,
                take_profit_delta_price=take_profit_delta_price,
                stop_loss_delta_price=stop_loss_delta_price,
                take_profit_rate=take_profit_rate,
                stop_loss_rate=stop_loss_rate,
                take_profit_order_delta_price=take_profit_order_delta_price,
                stop_loss_order_delta_price=stop_loss_order_delta_price,
                trailing_enabled=trailing_enabled,
                entry_price=entry_price,
                side=side,
                take_profit=take_profit,
                stop_loss=stop_loss,
            )
        status, resp = self._call(
            "set_tp_sl_position",
            self._rest.post_position_pnl_configs,
            market_type,
            position_id,
            body,
            self._resolve_trading_token(trading_token),
            dry_run=dry_run,
        )
        if dry_run or status >= 400 or not verify:
            return status, resp

        last_cfg: Any = None
        last_get_status = None
        for attempt in range(max(1, int(verify_retries))):
            if attempt:
                time.sleep(max(0.0, float(verify_delay_sec)))
            gst, cfg = self.get_pnl_configs_position(
                position_id, market_type=market_type, dry_run=False
            )
            last_get_status, last_cfg = gst, cfg
            if gst < 400 and isinstance(cfg, dict) and self.pnl_config_matches(body, cfg):
                return status, {
                    "set": resp,
                    "verified": True,
                    "config": cfg,
                    "expected": body,
                    "verify_attempts": attempt + 1,
                }

        raise DNSEAPIError(
            "set_tp_sl_position POST ok but GET verify failed "
            f"(get_status={last_get_status})",
            status=last_get_status if last_get_status is not None else status,
            code=_extract_error_code(last_cfg) if isinstance(last_cfg, dict) else "VERIFY_FAILED",
            body={
                "set": resp,
                "verified": False,
                "config": last_cfg,
                "expected": body,
                "verify_attempts": max(1, int(verify_retries)),
            },
            method="set_tp_sl_position.verify",
        )

    @staticmethod
    def _unwrap_pnl_config(actual: Any) -> JsonDict:
        """Normalize GET/POST pnl-config payloads (nested OpenAPI or flat legacy)."""
        if not isinstance(actual, dict):
            return {}
        cfg = actual
        for key in ("data", "config", "pnlConfig"):
            nested = actual.get(key)
            if isinstance(nested, dict) and (
                "takeProfit" in nested
                or "stopLoss" in nested
                or "takeProfitEnabled" in nested
                or "dealId" in nested
            ):
                cfg = nested
                break
        # Upgrade flat legacy → nested view for matching
        if "takeProfit" not in cfg and (
            "takeProfitEnabled" in cfg or "takeProfitDeltaPrice" in cfg or "takeProfitStrategy" in cfg
        ):
            cfg = {
                **cfg,
                "takeProfit": {
                    "enabled": cfg.get("takeProfitEnabled"),
                    "strategy": cfg.get("takeProfitStrategy"),
                    "deltaPrice": cfg.get("takeProfitDeltaPrice"),
                    "rate": cfg.get("takeProfitRate"),
                    "orderMethod": cfg.get("takeProfitOrderType") or cfg.get("takeProfitOrderMethod"),
                    "orderDeltaPrice": cfg.get("takeProfitOrderDeltaPrice"),
                },
                "stopLoss": {
                    "enabled": cfg.get("stopLossEnabled"),
                    "strategy": cfg.get("stopLossStrategy"),
                    "deltaPrice": cfg.get("stopLossDeltaPrice"),
                    "rate": cfg.get("stopLossRate"),
                    "orderMethod": cfg.get("stopLossOrderType") or cfg.get("stopLossOrderMethod"),
                    "orderDeltaPrice": cfg.get("stopLossOrderDeltaPrice"),
                },
                "trailingEnabled": cfg.get("trailingEnabled"),
            }
        return cfg

    @staticmethod
    def pnl_config_matches(
        expected: JsonDict,
        actual: Any,
        *,
        delta_tol: float = 0.05,
        rate_tol: float = 1e-6,
    ) -> bool:
        """
        Compare POST intent vs GET ``get-pnl-configs-position`` response.

        Supports nested OpenAPI schema (``takeProfit`` / ``stopLoss`` objects)
        and flat legacy Lightspeed fields.
        """
        if not isinstance(actual, dict):
            return False
        exp = DNSEClientV2._unwrap_pnl_config(expected)
        cfg = DNSEClientV2._unwrap_pnl_config(actual)

        status = str(cfg.get("status") or "").upper()
        if status and status not in {"ACTIVE", "ENABLED", "OK"}:
            return False

        def _near(a: Any, b: Any, tol: float) -> bool:
            try:
                return abs(float(a) - float(b)) <= tol
            except (TypeError, ValueError):
                return False

        def _side_ok(name: str) -> bool:
            e = exp.get(name) if isinstance(exp.get(name), dict) else None
            a = cfg.get(name) if isinstance(cfg.get(name), dict) else None
            if not e:
                return True
            if not a:
                return False
            if "enabled" in e and a.get("enabled") is not None:
                if bool(a.get("enabled")) != bool(e.get("enabled")):
                    return False
            if e.get("enabled") is False:
                return True
            if e.get("strategy") and a.get("strategy"):
                if str(a.get("strategy")).upper() != str(e.get("strategy")).upper():
                    return False
            if e.get("deltaPrice") is not None:
                if not _near(a.get("deltaPrice"), e.get("deltaPrice"), delta_tol):
                    return False
            if e.get("rate") is not None:
                if not _near(a.get("rate"), e.get("rate"), rate_tol):
                    return False
            if e.get("orderMethod") and a.get("orderMethod"):
                if str(a.get("orderMethod")).upper() != str(e.get("orderMethod")).upper():
                    return False
            return True

        if not _side_ok("takeProfit"):
            return False
        if not _side_ok("stopLoss"):
            return False
        if "trailingEnabled" in exp and "trailingEnabled" in cfg:
            if bool(cfg.get("trailingEnabled")) != bool(exp.get("trailingEnabled")):
                return False
        return True

    @staticmethod
    def build_pnl_config_body(
        *,
        take_profit_enabled: Optional[bool] = None,
        stop_loss_enabled: Optional[bool] = None,
        take_profit_strategy: str = "DELTA_PRICE",
        stop_loss_strategy: str = "DELTA_PRICE",
        take_profit_order_type: str = "FASTEST",
        stop_loss_order_type: str = "FASTEST",
        take_profit_delta_price: Optional[float] = None,
        stop_loss_delta_price: Optional[float] = None,
        take_profit_rate: Optional[float] = None,
        stop_loss_rate: Optional[float] = None,
        take_profit_order_delta_price: Optional[float] = None,
        stop_loss_order_delta_price: Optional[float] = None,
        trailing_enabled: Optional[bool] = None,
        entry_price: Optional[float] = None,
        side: Optional[str] = None,
        take_profit: Optional[float] = None,
        stop_loss: Optional[float] = None,
    ) -> JsonDict:
        """
        Build nested OpenAPI body for ``set_tp_sl_position``.

        Absolute ``take_profit`` / ``stop_loss`` + ``entry_price`` + ``side``
        are converted to positive ``deltaPrice`` (DELTA_PRICE strategy).
        """
        tp_delta = take_profit_delta_price
        sl_delta = stop_loss_delta_price
        if entry_price is not None and side is not None:
            pos_side = str(side).upper()
            is_long = pos_side in {"NB", "LONG", "BUY"}
            if take_profit is not None and tp_delta is None:
                tp_delta = (
                    float(take_profit) - float(entry_price)
                    if is_long
                    else float(entry_price) - float(take_profit)
                )
            if stop_loss is not None and sl_delta is None:
                sl_delta = (
                    float(entry_price) - float(stop_loss)
                    if is_long
                    else float(stop_loss) - float(entry_price)
                )

        tp_on = take_profit_enabled
        sl_on = stop_loss_enabled
        if tp_on is None:
            tp_on = bool(
                (tp_delta is not None and float(tp_delta) > 0)
                or (take_profit_rate is not None and float(take_profit_rate) > 0)
            )
        if sl_on is None:
            sl_on = bool(
                (sl_delta is not None and float(sl_delta) > 0)
                or (stop_loss_rate is not None and float(stop_loss_rate) < 0)
            )

        tp_method = str(take_profit_order_type or "FASTEST").upper()
        sl_method = str(stop_loss_order_type or "FASTEST").upper()
        tp_order_delta = take_profit_order_delta_price
        sl_order_delta = stop_loss_order_delta_price
        if tp_order_delta is None:
            tp_order_delta = 0
        if sl_order_delta is None:
            sl_order_delta = 0

        take_profit_obj: JsonDict = {
            "enabled": bool(tp_on),
            "strategy": take_profit_strategy,
            "orderMethod": tp_method,
            "orderDeltaPrice": int(tp_order_delta) if tp_method == "FASTEST" else float(tp_order_delta),
        }
        stop_loss_obj: JsonDict = {
            "enabled": bool(sl_on),
            "strategy": stop_loss_strategy,
            "orderMethod": sl_method,
            "orderDeltaPrice": 0.0 if sl_method == "FASTEST" else float(sl_order_delta),
        }
        if tp_delta is not None and str(take_profit_strategy).upper() == "DELTA_PRICE":
            take_profit_obj["deltaPrice"] = abs(float(tp_delta))
        if sl_delta is not None and str(stop_loss_strategy).upper() == "DELTA_PRICE":
            stop_loss_obj["deltaPrice"] = abs(float(sl_delta))
        if take_profit_rate is not None and str(take_profit_strategy).upper() == "PNL_RATE":
            take_profit_obj["rate"] = float(take_profit_rate)
        if stop_loss_rate is not None and str(stop_loss_strategy).upper() == "PNL_RATE":
            stop_loss_obj["rate"] = float(stop_loss_rate)

        body: JsonDict = {
            "takeProfit": take_profit_obj,
            "stopLoss": stop_loss_obj,
            "trailingEnabled": bool(trailing_enabled) if trailing_enabled is not None else False,
        }
        return body

    # ------------------------------------------------------------------
    # Broker API
    # ------------------------------------------------------------------
    def get_list_care_by(self, dry_run: bool = False) -> Response:
        """
        Danh sách tài khoản care-by (chỉ tài khoản **broker**).

        Errors (thực tế với API key NĐT thường):
            HTTP 400 ``BROKER-API-004`` — ``Not found broker``.
        """
        return self._call("get_list_care_by", self._rest.get_list_care_by, dry_run=dry_run)

    # ------------------------------------------------------------------
    # Market data API
    # ------------------------------------------------------------------
    def get_instruments(
        self,
        symbol: Optional[str] = None,
        market_id: Optional[str] = None,
        security_group_id: Optional[str] = None,
        index_name: Optional[str] = None,
        limit: Optional[int] = None,
        page: Optional[int] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Danh sách mã / metadata. ``symbol`` có thể ``\"HPG,SSI\"``.

        DNSE pagination is **1-based**. ``page=0`` is coerced to ``1`` (API
        otherwise returns HTTP 400 ``BAD_REQUEST``).
        """
        if page is not None and int(page) <= 0:
            page = 1
        return self._call(
            "get_instruments",
            self._rest.get_instruments,
            symbol=symbol,
            market_id=market_id,
            security_group_id=security_group_id,
            index_name=index_name,
            limit=limit,
            page=page,
            dry_run=dry_run,
        )

    def list_stock_instruments(
        self,
        *,
        security_group_id: str = "ST",
        market_ids: Optional[List[str]] = None,
        limit: int = 100,
        max_pages: int = 200,
    ) -> List[JsonDict]:
        """
        Paginate equity instruments (``securityGroupId=ST`` by default).

        Markets (when ``market_ids`` is None): merge unique symbols from
        ``STO`` (HOSE), ``STX`` (HNX), ``UPX`` (UPCOM). Pass ``market_ids=[]``
        (empty list) to query ``securityGroupId`` only (all markets).
        """
        markets: Optional[List[Optional[str]]]
        if market_ids is None:
            markets = ["STO", "STX", "UPX"]
        elif len(market_ids) == 0:
            markets = [None]
        else:
            markets = list(market_ids)

        by_symbol: Dict[str, JsonDict] = {}
        for mid in markets:
            page = 1
            while page <= max_pages:
                kwargs: Dict[str, Any] = {
                    "security_group_id": security_group_id,
                    "limit": limit,
                    "page": page,
                }
                if mid:
                    kwargs["market_id"] = mid
                status, body = self.get_instruments(**kwargs)
                if status >= 400:
                    raise DNSEAPIError(
                        f"get_instruments(ST market={mid}) failed",
                        status=status,
                        code=_extract_error_code(body),
                        body=body,
                        method="list_stock_instruments",
                    )
                rows = list((body or {}).get("data") or []) if isinstance(body, dict) else []
                total = int((body or {}).get("total") or 0) if isinstance(body, dict) else 0
                for row in rows:
                    sym = str(row.get("symbol") or "").upper()
                    if not sym:
                        continue
                    item = dict(row)
                    item["trading_symbol"] = sym
                    by_symbol[sym] = item
                if not rows or (total and page * limit >= total) or len(rows) < limit:
                    break
                page += 1
        return list(by_symbol.values())

    def get_security_definition(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """Thông tin niêm yết / trần sàn. Returns list theo board."""
        return self._call(
            "get_security_definition",
            self._rest.get_security_definition,
            symbol,
            board_id=board_id,
            dry_run=dry_run,
        )

    def get_latest_trade(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """Tick khớp gần nhất. Returns ``{\"trades\": [...]}``."""
        return self._call(
            "get_latest_trade",
            self._rest.get_latest_trade,
            symbol,
            board_id=board_id,
            dry_run=dry_run,
        )

    def get_latest_quote(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """BBO gần nhất. Returns ``{\"quotes\": [{\"bid\": [...], \"offer\": [...]}]}``."""
        return self._call(
            "get_latest_quote",
            self._rest.get_latest_quote,
            symbol,
            board_id=board_id,
            dry_run=dry_run,
        )

    def get_trades(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        from_date: Optional[int] = None,
        to_date: Optional[int] = None,
        limit: Optional[int] = None,
        order: Optional[str] = None,
        next_page_token: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Lịch sử tick. ``from_date`` / ``to_date`` là unix seconds.

        Errors (thực tế):
            HTTP 400 ``range exceeds maximum time range`` — khoảng thời gian quá lớn
            (thực nghiệm: cửa sổ ≈ 1 giờ hoạt động ổn).
        """
        return self._call(
            "get_trades",
            self._rest.get_trades,
            symbol,
            board_id=board_id,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            order=order,
            next_page_token=next_page_token,
            dry_run=dry_run,
        )

    def get_quotes(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        from_date: Optional[int] = None,
        to_date: Optional[int] = None,
        limit: Optional[int] = None,
        order: Optional[str] = None,
        next_page_token: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """Lịch sử quote. Cùng giới hạn time-range như ``get_trades``."""
        return self._call(
            "get_quotes",
            self._rest.get_quotes,
            symbol,
            board_id=board_id,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            order=order,
            next_page_token=next_page_token,
            dry_run=dry_run,
        )

    def get_expected_price(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        from_date: Optional[int] = None,
        to_date: Optional[int] = None,
        limit: Optional[int] = None,
        order: Optional[str] = None,
        next_page_token: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Giá dự khớp (ATO/ATC) — changelog 2026-08-06.
        Official: ``GET /price/{symbol}/expected-price``.
        """
        return self._call(
            "get_expected_price",
            self._rest.get_expected_price,
            symbol,
            board_id=board_id,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            order=order,
            next_page_token=next_page_token,
            dry_run=dry_run,
        )

    def get_foreign_trading(
        self,
        symbol: str,
        board_id: Optional[str] = None,
        from_date: Optional[int] = None,
        to_date: Optional[int] = None,
        limit: Optional[int] = None,
        order: Optional[str] = None,
        next_page_token: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """Giao dịch khối ngoại. Cùng giới hạn time-range như ``get_trades``."""
        return self._call(
            "get_foreign_trading",
            self._rest.get_foreign_trading,
            symbol,
            board_id=board_id,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            order=order,
            next_page_token=next_page_token,
            dry_run=dry_run,
        )

    def get_ohlc(
        self,
        bar_type: str = "STOCK",
        query: Optional[JsonDict] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        OHLC lịch sử.

        Args:
            query: ví dụ ``{"symbol": "HPG", "resolution": "1D", "from": ts, "to": ts}``.

        Returns:
            ``(200, {"t": [...], "o": [...], "h": [...], "l": [...], "c": [...], "v": [...]})``
        """
        return self._call("get_ohlc", self._rest.get_ohlc, bar_type, query=query, dry_run=dry_run)

    def get_working_dates(self, dry_run: bool = False) -> Response:
        """Danh sách ngày làm việc sàn. Returns ``{\"workingDates\": [\"YYYY-MM-DD\", ...]}``."""
        return self._call("get_working_dates", self._rest.get_working_dates, dry_run=dry_run)

    def get_lastest_session(
        self,
        tsc_prod_grp_id: Optional[str] = None,
        board_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """
        Phiên giao dịch hiện tại / gần nhất.

        Args:
            tsc_prod_grp_id: Ví dụ ``STX``, ``FIO``.
            board_id: Ví dụ ``G1``.
        """
        return self._call(
            "get_lastest_session",
            self._rest.get_lastest_session,
            tsc_prod_grp_id=tsc_prod_grp_id,
            board_id=board_id,
            dry_run=dry_run,
        )

    def get_trading_session(
        self,
        tsc_prod_grp_id: Optional[str] = None,
        board_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> Response:
        """Alias của ``get_lastest_session`` (cùng endpoint ``/market/trading-session``)."""
        return self.get_lastest_session(
            tsc_prod_grp_id=tsc_prod_grp_id,
            board_id=board_id,
            dry_run=dry_run,
        )

    # ------------------------------------------------------------------
    # WebSocket lifecycle
    # ------------------------------------------------------------------
    async def ws_connect(
        self,
        encoding: Optional[str] = None,
        *,
        max_retries: int = 0,
        heartbeat_interval: float = 25.0,
    ) -> TradingClient:
        """
        Kết nối + HMAC auth tới WS gateway.

        Uses ``HardenedTradingClient`` (unlimited reconnect when ``max_retries<=0``,
        proactive PONG, 7h session rotate). Returns authenticated client.
        """
        encoding = encoding or self.ws_encoding
        if self._ws is not None:
            await self.ws_disconnect()
        self._ws = HardenedTradingClient(
            api_key=self.api_key,
            api_secret=self.api_secret,
            base_url=self.ws_url,
            encoding=encoding,
            max_retries=max_retries,
            heartbeat_interval=heartbeat_interval,
        )
        await self._ws.connect()
        return self._ws

    async def ws_disconnect(self) -> None:
        """Ngắt kết nối WebSocket."""
        if self._ws is not None:
            await self._ws.disconnect()
            self._ws = None

    def _require_ws(self) -> TradingClient:
        if self._ws is None:
            raise RuntimeError("Call await client.ws_connect() before using WebSocket methods")
        return self._ws

    def on(self, event: str, handler: Callable) -> None:
        """Đăng ký callback cho event WS (``trade``, ``quote``, ``error``, ...)."""
        self._require_ws().on(event, handler)

    def queue(self, event: str) -> asyncio.Queue:
        """Lấy queue async cho event (dùng thay callback)."""
        return self._require_ws().queue(event)

    async def unsubscribe(self, channel: str, symbols: List[str]) -> None:
        """Hủy subscribe channel (ví dụ ``tick.G1.json``)."""
        await self._require_ws().unsubscribe(channel, symbols)

    # ------------------------------------------------------------------
    # WebSocket market data
    # ------------------------------------------------------------------
    async def subscribe_trades(
        self,
        symbols: List[str],
        on_trade: Optional[Callable] = None,
        board_id: Optional[str] = "G1",
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Realtime tick (channel ``tick.{board}.json``). ``typed=True`` → ``StreamTrade``."""
        await self._require_ws().subscribe_trades(
            symbols,
            on_trade=_maybe_typed_ws_cb(on_trade, "trade", typed=typed),
            encoding=encoding or self.ws_encoding,
            board_id=board_id,
        )

    async def subscribe_trade_extra(
        self,
        symbols: List[str],
        on_trade_extra: Optional[Callable] = None,
        board_id: Optional[str] = "G1",
        encoding: Optional[str] = None,
    ) -> None:
        """Realtime tick kèm metric tổng hợp (``tick_extra``)."""
        await self._require_ws().subscribe_trade_extra(
            symbols,
            on_trade_extra=on_trade_extra,
            encoding=encoding or self.ws_encoding,
            board_id=board_id,
        )

    async def subscribe_quotes(
        self,
        symbols: List[str],
        on_quote: Optional[Callable] = None,
        board_id: Optional[str] = "G1",
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Realtime BBO (``top_price``). ``typed=True`` → ``StreamQuote``."""
        await self._require_ws().subscribe_quotes(
            symbols,
            on_quote=_maybe_typed_ws_cb(on_quote, "quote", typed=typed),
            encoding=encoding or self.ws_encoding,
            board_id=board_id,
        )

    async def subscribe_ohlc(
        self,
        symbols: List[str],
        resolution: Optional[str] = "1",
        on_ohlc: Optional[Callable] = None,
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Realtime OHLC đang chạy. ``typed=True`` → ``StreamOhlc``."""
        await self._require_ws().subscribe_ohlc(
            symbols,
            resolution=resolution,
            on_ohlc=_maybe_typed_ws_cb(on_ohlc, "ohlc", typed=typed),
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_ohlc_closed(
        self,
        symbols: List[str],
        resolution: Optional[str] = "1",
        on_ohlc: Optional[Callable] = None,
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Realtime nến đã đóng. ``typed=True`` → ``StreamOhlc``."""
        await self._require_ws().subscribe_ohlc_closed(
            symbols,
            resolution=resolution,
            on_ohlc=_maybe_typed_ws_cb(on_ohlc, "ohlc_closed", typed=typed),
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_sec_def(
        self,
        symbols: List[str],
        on_sec_def: Optional[Callable] = None,
        board_id: Optional[str] = "G1",
        encoding: Optional[str] = None,
    ) -> None:
        """Realtime security definition."""
        await self._require_ws().subscribe_sec_def(
            symbols,
            on_sec_def=on_sec_def,
            encoding=encoding or self.ws_encoding,
            board_id=board_id,
        )

    async def subscribe_expected_price(
        self,
        symbols: List[str],
        on_expected_price: Optional[Callable] = None,
        board_id: Optional[str] = "G1",
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Giá dự kiến ATO/ATC. ``typed=True`` → ``StreamExpectedPrice``."""
        await self._require_ws().subscribe_expected_price(
            symbols,
            on_expected_price=_maybe_typed_ws_cb(
                on_expected_price, "expected_price", typed=typed
            ),
            encoding=encoding or self.ws_encoding,
            board_id=board_id,
        )

    async def subscribe_foreign_trading(
        self,
        symbols: List[str],
        board_id: str = "G1",
        on_trade: Optional[Callable] = None,
        encoding: Optional[str] = None,
    ) -> None:
        """Realtime khối ngoại."""
        await self._require_ws().subscribe_foreign_trading(
            symbols,
            board_id=board_id,
            on_trade=on_trade,
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_market_index(
        self,
        market_index: str,
        on_market_index: Optional[Callable] = None,
        encoding: Optional[str] = None,
    ) -> None:
        """Realtime chỉ số (ví dụ ``VNINDEX``, ``HNX``, ``VN30``)."""
        await self._require_ws().subscribe_market_index(
            market_index,
            on_market_index=on_market_index,
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_estimated_market_index(
        self,
        estimated_market_index: str,
        on_estimated_market_index: Optional[Callable] = None,
        encoding: Optional[str] = None,
    ) -> None:
        """Realtime chỉ số ước tính (ví dụ ``VN30``)."""
        await self._require_ws().subscribe_estimated_market_index(
            estimated_market_index,
            on_estimated_market_index=on_estimated_market_index,
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_session(
        self,
        product_group_id: str = "STX",
        board_id: str = "G1",
        on_session: Optional[Callable] = None,
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Realtime trạng thái phiên giao dịch. ``typed=True`` → ``StreamSession``."""
        await self._require_ws().subscribe_session(
            product_group_id=product_group_id,
            board_id=board_id,
            on_session=_maybe_typed_ws_cb(on_session, "session", typed=typed),
            encoding=encoding or self.ws_encoding,
        )

    # ------------------------------------------------------------------
    # WebSocket trading / private
    # ------------------------------------------------------------------
    async def subscribe_order_event(
        self,
        market_type: str = "STOCK",
        on_order_event: Optional[Callable] = None,
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Realtime sự kiện lệnh. ``typed=True`` → ``StreamOrder``."""
        await self._require_ws().subscribe_order_event(
            market_type=market_type,
            on_order_event=_maybe_typed_ws_cb(on_order_event, "order_event", typed=typed),
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_position_event(
        self,
        market_type: str = "STOCK",
        on_position_event: Optional[Callable] = None,
        encoding: Optional[str] = None,
        *,
        typed: bool = False,
    ) -> None:
        """Realtime sự kiện vị thế. ``typed=True`` → ``StreamPosition``."""
        await self._require_ws().subscribe_position_event(
            market_type=market_type,
            on_position_event=_maybe_typed_ws_cb(
                on_position_event, "position_event", typed=typed
            ),
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_broker_order_event(
        self,
        investor_id: Optional[str] = None,
        market_type: str = "STOCK",
        on_order_event: Optional[Callable] = None,
        encoding: Optional[str] = None,
    ) -> None:
        """
        Realtime lệnh khách hàng (chỉ tài khoản **broker**).

        Errors (thực tế với NĐT thường):
            Server WS trả ``internal error`` ngay sau subscribe.
        """
        investor_id = investor_id or self.investor_id()
        if not investor_id:
            raise ValueError("investor_id is required for broker order channel")
        await self._require_ws().subscribe_broker_order_event(
            investor_id=str(investor_id),
            market_type=market_type,
            on_order_event=on_order_event,
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_broker_position_event(
        self,
        investor_id: Optional[str] = None,
        market_type: str = "STOCK",
        on_position_event: Optional[Callable] = None,
        encoding: Optional[str] = None,
    ) -> None:
        """
        Realtime vị thế khách hàng (chỉ tài khoản **broker**).

        Errors (thực tế với NĐT thường):
            Server WS trả ``internal error`` ngay sau subscribe.
        """
        investor_id = investor_id or self.investor_id()
        if not investor_id:
            raise ValueError("investor_id is required for broker position channel")
        await self._require_ws().subscribe_broker_position_event(
            investor_id=str(investor_id),
            market_type=market_type,
            on_position_event=on_position_event,
            encoding=encoding or self.ws_encoding,
        )

    async def subscribe_orders(
        self, on_order: Optional[Callable] = None, *, typed: bool = False
    ) -> None:
        """Subscribe channel legacy ``orders``. ``typed=True`` → ``StreamOrder``."""
        await self._require_ws().subscribe_orders(
            on_order=_maybe_typed_ws_cb(on_order, "order", typed=typed)
        )

    async def subscribe_positions(
        self, on_position: Optional[Callable] = None, *, typed: bool = False
    ) -> None:
        """Subscribe channel legacy ``positions``. ``typed=True`` → ``StreamPosition``."""
        await self._require_ws().subscribe_positions(
            on_position=_maybe_typed_ws_cb(on_position, "position", typed=typed)
        )

    async def subscribe_account(
        self, on_account: Optional[Callable] = None, *, typed: bool = False
    ) -> None:
        """Subscribe cập nhật tài khoản realtime. ``typed=True`` → ``StreamAccountUpdate``."""
        await self._require_ws().subscribe_account(
            on_account=_maybe_typed_ws_cb(on_account, "account", typed=typed)
        )

    async def __aenter__(self) -> "DNSEClientV2":
        await self.ws_connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.ws_disconnect()
