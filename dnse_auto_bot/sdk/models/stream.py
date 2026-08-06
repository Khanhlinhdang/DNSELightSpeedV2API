#!/usr/bin/env python3
"""Typed WebSocket payload models (optional; HardenedTradingClient stays transport)."""
from __future__ import annotations

from typing import Any, Dict, Optional, Type

from dnse_auto_bot.sdk.models import DnseBaseModel


class StreamTrade(DnseBaseModel):
    symbol: Optional[str] = None
    price: Optional[float] = None
    volume: Optional[int] = None
    timestamp: Optional[int] = None
    side: Optional[str] = None
    board_id: Optional[str] = None


class StreamTradeExtra(StreamTrade):
    total_volume: Optional[int] = None
    total_value: Optional[float] = None


class StreamQuote(DnseBaseModel):
    symbol: Optional[str] = None
    bid_price: Optional[float] = None
    bid_volume: Optional[int] = None
    ask_price: Optional[float] = None
    ask_volume: Optional[int] = None
    timestamp: Optional[int] = None
    board_id: Optional[str] = None


class StreamOhlc(DnseBaseModel):
    symbol: Optional[str] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: Optional[float] = None
    volume: Optional[int] = None
    resolution: Optional[str] = None
    time: Optional[int] = None
    timestamp: Optional[int] = None


class StreamExpectedPrice(DnseBaseModel):
    symbol: Optional[str] = None
    price: Optional[float] = None
    volume: Optional[int] = None
    timestamp: Optional[int] = None


class StreamSecurityDef(DnseBaseModel):
    symbol: Optional[str] = None
    ceiling: Optional[float] = None
    floor: Optional[float] = None
    ref_price: Optional[float] = None


class StreamOrder(DnseBaseModel):
    order_id: Optional[str] = None
    id: Optional[str] = None
    symbol: Optional[str] = None
    side: Optional[str] = None
    quantity: Optional[int] = None
    price: Optional[float] = None
    status: Optional[str] = None
    order_status: Optional[str] = None


class StreamPosition(DnseBaseModel):
    symbol: Optional[str] = None
    open_quantity: Optional[int] = None
    cost_price: Optional[float] = None
    market_price: Optional[float] = None
    side: Optional[str] = None
    id: Optional[str] = None


class StreamAccountUpdate(DnseBaseModel):
    account_no: Optional[str] = None
    balance: Optional[float] = None
    equity: Optional[float] = None


class StreamSession(DnseBaseModel):
    market_id: Optional[str] = None
    board_id: Optional[str] = None
    trading_session_id: Optional[str] = None
    tsc_prod_grp_id: Optional[str] = None


# Wire-type → model (official short codes + long names)
STREAM_TYPE_MAP: Dict[str, Type[DnseBaseModel]] = {
    "t": StreamTrade,
    "trade": StreamTrade,
    "te": StreamTradeExtra,
    "trade_extra": StreamTradeExtra,
    "q": StreamQuote,
    "quote": StreamQuote,
    "b": StreamOhlc,
    "ohlc": StreamOhlc,
    "bc": StreamOhlc,
    "ohlc_closed": StreamOhlc,
    "e": StreamExpectedPrice,
    "expected_price": StreamExpectedPrice,
    "sd": StreamSecurityDef,
    "sec_def": StreamSecurityDef,
    "security_definition": StreamSecurityDef,
    "o": StreamOrder,
    "order": StreamOrder,
    "order_event": StreamOrder,
    "p": StreamPosition,
    "position": StreamPosition,
    "position_event": StreamPosition,
    "a": StreamAccountUpdate,
    "account": StreamAccountUpdate,
    "s": StreamSession,
    "session": StreamSession,
}


def parse_stream_payload(payload: Any, event: Optional[str] = None) -> Any:
    """Parse WS model/dict into typed Stream* model when possible; else return as-is."""
    if payload is None:
        return None
    if isinstance(payload, DnseBaseModel):
        return payload
    data: Dict[str, Any]
    if hasattr(payload, "__dict__") and not isinstance(payload, dict):
        # pydantic/dataclass-like or SDK Ohlc/Trade objects
        data = {}
        for key in (
            "symbol",
            "price",
            "volume",
            "open",
            "high",
            "low",
            "close",
            "time",
            "resolution",
            "boardId",
            "board_id",
            "side",
            "id",
            "status",
            "quantity",
            "timestamp",
        ):
            if hasattr(payload, key):
                data[key] = getattr(payload, key)
        # also copy common attrs
        for key in dir(payload):
            if key.startswith("_"):
                continue
            try:
                val = getattr(payload, key)
            except Exception:
                continue
            if callable(val):
                continue
            data.setdefault(key, val)
    elif isinstance(payload, dict):
        data = payload
    else:
        return payload

    t_val = str(
        event
        or data.get("T")
        or data.get("t")
        or data.get("type")
        or data.get("_event")
        or ""
    )
    model_cls = STREAM_TYPE_MAP.get(t_val)
    if model_cls is None:
        return data
    try:
        return model_cls.model_validate(data)
    except Exception:
        return data


__all__ = [
    "StreamTrade",
    "StreamTradeExtra",
    "StreamQuote",
    "StreamOhlc",
    "StreamExpectedPrice",
    "StreamSecurityDef",
    "StreamOrder",
    "StreamPosition",
    "StreamAccountUpdate",
    "StreamSession",
    "STREAM_TYPE_MAP",
    "parse_stream_payload",
]
