#!/usr/bin/env python3
"""Shared enums for DNSE OpenAPI (adapted from dnse Pydantic SDK patterns)."""
from __future__ import annotations

from enum import Enum
from typing import Literal

MarketType = Literal["STOCK", "DERIVATIVE", "BOND"]
OrderCategory = Literal["NORMAL", "STOP", "OCO"]
OrderSide = Literal["NB", "NS"]
OrderType = Literal["LO", "ATO", "ATC", "MTL", "MOK", "MAK"]


class BoardId(str, Enum):
    """Board ID short codes accepted by DNSE market data APIs."""

    ALL = "AL"
    ROUND_LOT = "G1"
    AFTER_HOURS_PLO = "G3"
    ODD_LOT = "G4"
    PT_ROUND_LOT_MORNING = "T1"
    PT_ROUND_LOT_AFTERNOON = "T3"
    PT_ODD_LOT_MORNING = "T4"
    PT_ODD_LOT_AFTERNOON = "T6"
    G7 = "G7"
    T2 = "T2"


class MarketId(int, Enum):
    UNSPECIFIED = 0
    DVX = 3
    HCX = 4
    STO = 6
    STX = 7
    UPX = 8


class ProductGrpId(int, Enum):
    UNSPECIFIED = 0
    FBX = 3
    FIO = 4
    HCX = 5
    STO = 7
    STX = 8
    UPX = 9


__all__ = [
    "MarketType",
    "OrderCategory",
    "OrderSide",
    "OrderType",
    "BoardId",
    "MarketId",
    "ProductGrpId",
]
