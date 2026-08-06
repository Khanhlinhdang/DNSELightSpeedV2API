"""SDK layer: DNSE API client, order precision, derivative trading facade."""
from __future__ import annotations

from .client import DNSEClientV2
from .enums import BoardId, MarketId, MarketType, OrderCategory, ProductGrpId
from .errors import (
    DNSEAPIError,
    DNSEAuthError,
    DNSERateLimitError,
    DNSESessionExpiredError,
    RateLimitInfo,
    parse_rate_limit_info,
)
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
from .sanitize import sanitize_metadata_json
from .trading import DerivativeTrading, OrderRiskConfig, ResolvedSymbol, RiskConfig

__all__ = [
    "DNSEClientV2",
    "DNSEAPIError",
    "DNSEAuthError",
    "DNSERateLimitError",
    "DNSESessionExpiredError",
    "RateLimitInfo",
    "parse_rate_limit_info",
    "BoardId",
    "MarketId",
    "MarketType",
    "OrderCategory",
    "ProductGrpId",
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
    "sanitize_metadata_json",
    "DerivativeTrading",
    "OrderRiskConfig",
    "RiskConfig",
    "ResolvedSymbol",
]
