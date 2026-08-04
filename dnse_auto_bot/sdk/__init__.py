"""SDK layer: DNSE API client, order precision, derivative trading facade."""
from __future__ import annotations

from .client import DNSEAPIError, DNSEClientV2
from .order_utils import (
    DERIVATIVE_LOT_SIZE,
    DERIVATIVE_TICK_SIZE,
    DerivativeOrderLimits,
    OrderLimits,
    OrderValidationError,
    normalize_derivative_order_price,
    normalize_stock_order_price,
    normalize_stock_order_quantity,
    read_email_otp,
    stock_tick_size_vnd,
    to_vnd_price,
)
from .trading import DerivativeTrading, OrderRiskConfig, ResolvedSymbol, RiskConfig

__all__ = [
    "DNSEClientV2",
    "DNSEAPIError",
    "OrderValidationError",
    "OrderLimits",
    "DerivativeOrderLimits",
    "DERIVATIVE_TICK_SIZE",
    "DERIVATIVE_LOT_SIZE",
    "normalize_stock_order_price",
    "normalize_stock_order_quantity",
    "normalize_derivative_order_price",
    "read_email_otp",
    "stock_tick_size_vnd",
    "to_vnd_price",
    "DerivativeTrading",
    "OrderRiskConfig",
    "RiskConfig",
    "ResolvedSymbol",
]
