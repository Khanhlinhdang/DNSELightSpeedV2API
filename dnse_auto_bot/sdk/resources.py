#!/usr/bin/env python3
"""
Resource-oriented facades over ``DNSEClientV2`` (pattern from dnse Pydantic SDK).

Flat methods on V2 remain the source of truth; these namespaces improve discoverability:

    client.accounts.list()
    client.orders.place(...)
    client.positions.list(...)
    client.market.ohlc(...)
    client.registration.send_otp()

Pass ``typed=True`` to parse 2xx bodies into Pydantic models (opt-in; default keeps dict).
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Type, TypeVar, Union

from dnse_auto_bot.sdk.models import (
    AccountBalanceResponse,
    AccountsResponse,
    GetOrdersResponse,
    LoanPackageResponse,
    OrderHistoryResponse,
    OrderItem,
    PlaceOrderResponse,
    PositionsResponse,
    PpseResponse,
)

if TYPE_CHECKING:
    from dnse_auto_bot.sdk.client import DNSEClientV2, Response
    from dnse_auto_bot.sdk.models import PlaceOrderRequest, UpdateOrderRequest

T = TypeVar("T")


def _as_typed(status: int, body: Any, model: Type[T], typed: bool) -> Any:
    if not typed or body is None or status >= 400:
        return status, body
    if isinstance(body, model):
        return status, body
    if isinstance(body, dict):
        return status, model.model_validate(body)  # type: ignore[attr-defined]
    return status, body


class _ResourceBase:
    def __init__(self, client: "DNSEClientV2") -> None:
        self._client = client


class AccountsResource(_ResourceBase):
    def list(self, dry_run: bool = False, *, typed: bool = False) -> "Response":
        st, body = self._client.get_accounts(dry_run=dry_run)
        return _as_typed(st, body, AccountsResponse, typed)

    def balances(
        self,
        account_no: Optional[str] = None,
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        st, body = self._client.get_balances(account_no=account_no, dry_run=dry_run)
        return _as_typed(st, body, AccountBalanceResponse, typed)

    def loan_packages(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        symbol: Optional[str] = None,
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        st, body = self._client.get_loan_packages(
            account_no=account_no,
            market_type=market_type,
            symbol=symbol,
            dry_run=dry_run,
        )
        return _as_typed(st, body, LoanPackageResponse, typed)

    def ppse(
        self,
        symbol: str,
        price: float,
        loan_package_id: int,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        st, body = self._client.get_ppse(
            symbol=symbol,
            price=price,
            loan_package_id=loan_package_id,
            account_no=account_no,
            market_type=market_type,
            dry_run=dry_run,
        )
        return _as_typed(st, body, PpseResponse, typed)


class OrdersResource(_ResourceBase):
    def place(
        self,
        payload: Union[Dict[str, Any], "PlaceOrderRequest"],
        trading_token: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: str = "NORMAL",
        account_no: Optional[str] = None,
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        if hasattr(payload, "model_dump"):
            body = payload.model_dump(by_alias=True, exclude_none=True)  # type: ignore[union-attr]
        else:
            body = dict(payload)  # type: ignore[arg-type]
        st, resp = self._client.post_order(
            body,
            trading_token=trading_token,  # type: ignore[arg-type]
            market_type=market_type,
            order_category=order_category,
            account_no=account_no,
            dry_run=dry_run,
        )
        return _as_typed(st, resp, PlaceOrderResponse, typed)

    def list(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        page_index: Optional[int] = 0,
        page_size: Optional[int] = 50,
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        st, body = self._client.get_orders(
            account_no=account_no,
            market_type=market_type,
            order_category=order_category,
            page_index=page_index,
            page_size=page_size,
            dry_run=dry_run,
        )
        return _as_typed(st, body, GetOrdersResponse, typed)

    def get(
        self,
        order_id: Union[str, int],
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        st, body = self._client.get_order_detail(
            order_id,
            account_no=account_no,
            market_type=market_type,
            order_category=order_category,
            dry_run=dry_run,
        )
        return _as_typed(st, body, OrderItem, typed)

    def update(
        self,
        order_id: Union[str, int],
        payload: Union[Dict[str, Any], "UpdateOrderRequest"],
        trading_token: Optional[str] = None,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        if hasattr(payload, "model_dump"):
            body = payload.model_dump(by_alias=True, exclude_none=True)  # type: ignore[union-attr]
        else:
            body = dict(payload)  # type: ignore[arg-type]
        st, resp = self._client.put_order(
            order_id,
            body,
            trading_token=trading_token,  # type: ignore[arg-type]
            account_no=account_no,
            market_type=market_type,
            order_category=order_category,
            dry_run=dry_run,
        )
        return _as_typed(st, resp, OrderItem, typed)

    def cancel(
        self,
        order_id: Union[str, int],
        trading_token: Optional[str] = None,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        order_category: Optional[str] = "NORMAL",
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        st, body = self._client.cancel_order(
            order_id,
            trading_token=trading_token,  # type: ignore[arg-type]
            account_no=account_no,
            market_type=market_type,
            order_category=order_category,
            dry_run=dry_run,
        )
        return _as_typed(st, body, OrderItem, typed)

    def history(
        self,
        account_no: Optional[str] = None,
        *,
        typed: bool = False,
        **kwargs: Any,
    ) -> "Response":
        st, body = self._client.get_order_history(account_no=account_no, **kwargs)
        return _as_typed(st, body, OrderHistoryResponse, typed)


class PositionsResource(_ResourceBase):
    def list(
        self,
        account_no: Optional[str] = None,
        market_type: str = "STOCK",
        dry_run: bool = False,
        *,
        typed: bool = False,
    ) -> "Response":
        st, body = self._client.get_positions(
            account_no=account_no, market_type=market_type, dry_run=dry_run
        )
        return _as_typed(st, body, PositionsResponse, typed)

    def get(
        self,
        position_id: Union[str, int],
        market_type: str = "STOCK",
        dry_run: bool = False,
    ) -> "Response":
        return self._client.get_position_by_id(
            position_id, market_type=market_type, dry_run=dry_run
        )

    def close(
        self,
        position_id: Union[str, int],
        trading_token: Optional[str] = None,
        market_type: str = "DERIVATIVE",
        dry_run: bool = False,
    ) -> "Response":
        return self._client.close_position(
            position_id,
            trading_token=trading_token,  # type: ignore[arg-type]
            market_type=market_type,
            dry_run=dry_run,
        )

    def get_tp_sl(
        self,
        position_id: Union[str, int],
        market_type: str = "DERIVATIVE",
        dry_run: bool = False,
    ) -> "Response":
        return self._client.get_pnl_configs_position(
            position_id, market_type=market_type, dry_run=dry_run
        )

    def set_tp_sl(self, position_id: Union[str, int], **kwargs: Any) -> "Response":
        return self._client.set_tp_sl_position(position_id, **kwargs)


class MarketResource(_ResourceBase):
    def security_definition(
        self, symbol: str, board_id: Optional[str] = None, dry_run: bool = False
    ) -> "Response":
        return self._client.get_security_definition(
            symbol, board_id=board_id, dry_run=dry_run
        )

    def latest_quote(
        self, symbol: str, board_id: Optional[str] = None, dry_run: bool = False
    ) -> "Response":
        return self._client.get_latest_quote(symbol, board_id=board_id, dry_run=dry_run)

    def latest_trade(
        self, symbol: str, board_id: Optional[str] = None, dry_run: bool = False
    ) -> "Response":
        return self._client.get_latest_trade(symbol, board_id=board_id, dry_run=dry_run)

    def trades(self, symbol: str, **kwargs: Any) -> "Response":
        return self._client.get_trades(symbol, **kwargs)

    def quotes(self, symbol: str, **kwargs: Any) -> "Response":
        return self._client.get_quotes(symbol, **kwargs)

    def expected_price(self, symbol: str, **kwargs: Any) -> "Response":
        return self._client.get_expected_price(symbol, **kwargs)

    def ohlc(self, bar_type: str, query: Optional[Dict[str, Any]] = None, dry_run: bool = False) -> "Response":
        return self._client.get_ohlc(bar_type, query=query, dry_run=dry_run)

    def foreign_trading(self, symbol: str, **kwargs: Any) -> "Response":
        return self._client.get_foreign_trading(symbol, **kwargs)

    def working_dates(self, dry_run: bool = False) -> "Response":
        return self._client.get_working_dates(dry_run=dry_run)

    def session(self, **kwargs: Any) -> "Response":
        return self._client.get_lastest_session(**kwargs)


class RegistrationResource(_ResourceBase):
    def send_otp(self, dry_run: bool = False) -> "Response":
        return self._client.send_email_otp(dry_run=dry_run)

    def verify_otp(
        self,
        otp: str,
        *,
        otp_type: str = "email",
        dry_run: bool = False,
        store_token: bool = True,
    ) -> "Response":
        """Create trading token from OTP; optionally store on client."""
        status, body = self._client.create_trading_token(
            otp_type=otp_type, passcode=otp, dry_run=dry_run
        )
        if store_token and not dry_run and status < 400 and isinstance(body, dict):
            token = body.get("tradingToken") or body.get("trading_token") or body.get("token")
            if token:
                self._client.set_trading_token(str(token))
        return status, body


__all__ = [
    "AccountsResource",
    "OrdersResource",
    "PositionsResource",
    "MarketResource",
    "RegistrationResource",
]
