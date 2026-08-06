#!/usr/bin/env python3
"""Pydantic models for DNSE REST responses (camelCase JSON ↔ snake_case attrs)."""
from __future__ import annotations

from typing import Any, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class DnseBaseModel(BaseModel):
    """Base model: accept camelCase API keys and snake_case Python attrs."""

    model_config = ConfigDict(
        populate_by_name=True,
        alias_generator=to_camel,
        extra="ignore",
    )


class AccountSubItem(DnseBaseModel):
    id: str
    deal_account: Optional[bool] = None
    derivative_account: Optional[bool] = None


class AccountsResponse(DnseBaseModel):
    accounts: List[AccountSubItem] = Field(default_factory=list)
    custody_code: Optional[str] = None
    investor_id: Optional[str] = None
    name: Optional[str] = None


class StockBalance(DnseBaseModel):
    available_cash: Optional[int] = None
    cash_dividend_receiving: Optional[int] = None
    deposit_fee_amount: Optional[int] = None
    deposit_interest: Optional[int] = None
    total_cash: Optional[int] = None
    total_debt: Optional[int] = None
    withdrawable_cash: Optional[int] = None
    secure_amount: Optional[int] = None
    order_secured: Optional[int] = None
    total_value: Optional[int] = None


class DerivativeBalance(DnseBaseModel):
    total_cash: Optional[int] = None
    available_cash: Optional[int] = None
    remain_secure: Optional[Union[int, float]] = None
    total_debt: Optional[int] = None
    total_value: Optional[int] = None


class BondBalance(DnseBaseModel):
    total_value: Optional[int] = None


class EggBalance(DnseBaseModel):
    total_value: Optional[int] = None


class AccountBalanceResponse(DnseBaseModel):
    stock: Optional[StockBalance] = None
    derivative: Optional[DerivativeBalance] = None
    bond: Optional[BondBalance] = None
    egg: Optional[EggBalance] = None


class LoanPackage(DnseBaseModel):
    id: Optional[int] = None
    name: Optional[str] = None
    interest_rate: Optional[float] = None
    initial_rate: Optional[float] = None
    maintenance_rate: Optional[float] = None
    liquid_rate: Optional[float] = None
    type: Optional[str] = None


class LoanPackageResponse(DnseBaseModel):
    loan_packages: List[LoanPackage] = Field(default_factory=list)


class PpseResponse(DnseBaseModel):
    price: Optional[float] = None
    qmax_buy: Optional[int] = None
    qmax_sell: Optional[int] = None
    pp0_buy: Optional[Any] = None
    pp0_short: Optional[Any] = None


class PlaceOrderRequest(DnseBaseModel):
    account_no: str
    symbol: str
    side: str
    order_type: str
    quantity: int
    price: Optional[float] = None
    loan_package_id: Optional[int] = None


class UpdateOrderRequest(DnseBaseModel):
    quantity: Optional[int] = None
    price: Optional[float] = None


class OrderItem(DnseBaseModel):
    """Single order; ``id`` is string per API 2026-07-23 (int coerced)."""

    id: Optional[str] = None
    account_no: Optional[str] = None
    symbol: Optional[str] = None
    side: Optional[str] = None
    order_type: Optional[str] = None
    order_status: Optional[str] = None
    order_category: Optional[str] = None
    market_type: Optional[str] = None
    quantity: Optional[int] = None
    fill_quantity: Optional[int] = None
    leave_quantity: Optional[int] = None
    canceled_quantity: Optional[int] = None
    price: Optional[float] = None
    average_price: Optional[float] = None
    price_secure: Optional[float] = None
    loan_package_id: Optional[int] = None
    trans_date: Optional[str] = None
    created_date: Optional[str] = None
    modified_date: Optional[str] = None
    metadata: Optional[str] = None
    error: Optional[str] = None

    @classmethod
    def model_validate(cls, obj, *args, **kwargs):  # type: ignore[override]
        if isinstance(obj, dict) and obj.get("id") is not None:
            obj = dict(obj)
            obj["id"] = str(obj["id"])
        return super().model_validate(obj, *args, **kwargs)


class PlaceOrderResponse(OrderItem):
    pass


class GetOrdersResponse(DnseBaseModel):
    orders: List[OrderItem] = Field(default_factory=list)
    total_records: Optional[int] = None
    page_index: Optional[int] = None
    page_size: Optional[int] = None
    total_pages: Optional[int] = None


class OrderHistoryResponse(DnseBaseModel):
    data: List[OrderItem] = Field(default_factory=list)
    total: Optional[int] = None
    page_index: Optional[int] = None
    page_number: Optional[int] = None
    page_size: Optional[int] = None


class DealItem(DnseBaseModel):
    id: Optional[Union[str, int]] = None
    account_no: Optional[str] = None
    symbol: Optional[str] = None
    side: Optional[str] = None
    status: Optional[str] = None
    open_quantity: Optional[int] = None
    trade_quantity: Optional[int] = None
    accumulate_quantity: Optional[int] = None
    closed_quantity: Optional[int] = None
    over_night_quantity: Optional[int] = None
    cost_price: Optional[float] = None
    market_price: Optional[float] = None
    break_even_price: Optional[float] = None
    average_close_price: Optional[float] = None
    loan_package_id: Optional[int] = None
    created_date: Optional[str] = None
    modified_date: Optional[str] = None


class PositionsResponse(DnseBaseModel):
    """GET positions — API field is ``positions`` (not ``deals``)."""

    positions: List[DealItem] = Field(default_factory=list)
    page_index: Optional[int] = None
    page_number: Optional[int] = None
    page_size: Optional[int] = None
    total: Optional[int] = None


class TwoFARequest(DnseBaseModel):
    otp: str
    otp_type: str = "email_otp"


class TwoFAResponse(DnseBaseModel):
    trading_token: Optional[str] = None
    token: Optional[str] = None


__all__ = [
    "DnseBaseModel",
    "AccountSubItem",
    "AccountsResponse",
    "StockBalance",
    "DerivativeBalance",
    "BondBalance",
    "EggBalance",
    "AccountBalanceResponse",
    "LoanPackage",
    "LoanPackageResponse",
    "PpseResponse",
    "PlaceOrderRequest",
    "UpdateOrderRequest",
    "OrderItem",
    "PlaceOrderResponse",
    "GetOrdersResponse",
    "OrderHistoryResponse",
    "DealItem",
    "PositionsResponse",
    "TwoFARequest",
    "TwoFAResponse",
]
