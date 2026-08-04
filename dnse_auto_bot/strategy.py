#!/usr/bin/env python3
"""
Pluggable strategy contract for DNSE derivative auto-trading.

Any strategy must return a :class:`TradeSignal` whose ``side`` maps to DNSE
order sides (``NB`` / ``NS``) or whose ``action`` can be normalized to them.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

# DNSE OpenAPI order sides
DNSE_BUY = "NB"
DNSE_SELL = "NS"

# High-level actions strategies may emit
ACTION_BUY = "BUY"
ACTION_SELL = "SELL"
ACTION_HOLD = "HOLD"
ACTION_CLOSE = "CLOSE"
ACTION_CLOSE_LONG = "CLOSE_LONG"
ACTION_CLOSE_SHORT = "CLOSE_SHORT"

VALID_ACTIONS = {
    ACTION_BUY,
    ACTION_SELL,
    ACTION_HOLD,
    ACTION_CLOSE,
    ACTION_CLOSE_LONG,
    ACTION_CLOSE_SHORT,
}


@dataclass
class TradeSignal:
    """
    Normalized strategy output consumed by :class:`DerivativeAutoBot`.

    Mapping to DNSE API:
      - BUY  → side NB (mua / long)
      - SELL → side NS (bán / short)
      - CLOSE* → close_position / flatten (không đặt NB/NS mới trừ khi strategy
        cung cấp side tường minh)
    """

    action: str = ACTION_HOLD
    reason: str = ""
    side: Optional[str] = None  # NB | NS | None
    quantity: Optional[int] = None
    price: Optional[float] = None
    order_type: str = "LO"
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    bias: Optional[str] = None
    strength: float = 0.0
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.action = str(self.action or ACTION_HOLD).upper().strip()
        if self.action not in VALID_ACTIONS:
            raise ValueError(f"Unsupported signal action: {self.action}")
        if self.side is not None:
            self.side = str(self.side).upper().strip()
            if self.side not in {DNSE_BUY, DNSE_SELL}:
                raise ValueError(f"Unsupported DNSE side: {self.side}")
        else:
            self.side = self.inferred_side()
        self.order_type = str(self.order_type or "LO").upper()

    def inferred_side(self) -> Optional[str]:
        if self.action == ACTION_BUY:
            return DNSE_BUY
        if self.action == ACTION_SELL:
            return DNSE_SELL
        return None

    @property
    def is_entry(self) -> bool:
        return self.action in {ACTION_BUY, ACTION_SELL}

    @property
    def is_exit(self) -> bool:
        return self.action in {ACTION_CLOSE, ACTION_CLOSE_LONG, ACTION_CLOSE_SHORT}

    @property
    def is_flat(self) -> bool:
        return self.action == ACTION_HOLD

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def hold(cls, reason: str = "hold", **meta: Any) -> "TradeSignal":
        return cls(action=ACTION_HOLD, reason=reason, meta=dict(meta))


@dataclass
class StrategyContext:
    """Market + account snapshot passed into ``Strategy.evaluate``."""

    symbol: str
    contract: str
    trading: str
    resolution: str
    ohlc: Dict[str, List[Any]]
    last_price: Optional[float] = None
    quote: Optional[Dict[str, Any]] = None
    trade: Optional[Dict[str, Any]] = None
    positions: List[Dict[str, Any]] = field(default_factory=list)
    orders: List[Dict[str, Any]] = field(default_factory=list)
    balances: Optional[Dict[str, Any]] = None
    session: Optional[Dict[str, Any]] = None
    bar_index: Optional[int] = None
    bar_time: Optional[int] = None
    extras: Dict[str, Any] = field(default_factory=dict)

    @property
    def closes(self) -> List[float]:
        return [float(x) for x in (self.ohlc.get("c") or [])]


class Strategy(ABC):
    """Base class for pluggable DNSE strategies."""

    name: str = "strategy"

    @abstractmethod
    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        """Return a :class:`TradeSignal` for the current context."""

    def on_start(self) -> None:
        """Optional hook when bot starts."""

    def on_stop(self) -> None:
        """Optional hook when bot stops."""


class EmaStrategy(Strategy):
    """Classic EMA crossover (reference implementation)."""

    name = "ema_crossover"

    def __init__(self, fast: int = 9, slow: int = 21):
        if fast >= slow:
            raise ValueError("ema fast must be < slow")
        self.fast = int(fast)
        self.slow = int(slow)

    @staticmethod
    def ema(values: Sequence[float], period: int) -> List[Optional[float]]:
        out: List[Optional[float]] = [None] * len(values)
        if len(values) < period:
            return out
        k = 2.0 / (period + 1)
        seed = sum(values[:period]) / period
        out[period - 1] = seed
        prev = seed
        for i in range(period, len(values)):
            prev = float(values[i]) * k + prev * (1.0 - k)
            out[i] = prev
        return out

    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        closes = ctx.closes
        if len(closes) < self.slow + 1:
            return TradeSignal.hold(
                "insufficient_bars",
                last_close=closes[-1] if closes else None,
            )
        fast_s = self.ema(closes, self.fast)
        slow_s = self.ema(closes, self.slow)
        pairs = [
            (i, fast_s[i], slow_s[i])
            for i in range(len(closes))
            if fast_s[i] is not None and slow_s[i] is not None
        ]
        if len(pairs) < 2:
            return TradeSignal.hold("insufficient_ema")
        _, f1, s1 = pairs[-2]
        _, f2, s2 = pairs[-1]
        meta = {
            "ema_fast_prev": f1,
            "ema_slow_prev": s1,
            "ema_fast": f2,
            "ema_slow": s2,
            "last_close": closes[-1],
        }
        if f1 <= s1 and f2 > s2:
            return TradeSignal(
                ACTION_BUY,
                "ema_cross_up",
                bias="bullish",
                strength=1.0,
                meta=meta,
            )
        if f1 >= s1 and f2 < s2:
            return TradeSignal(
                ACTION_SELL,
                "ema_cross_down",
                bias="bearish",
                strength=1.0,
                meta=meta,
            )
        bias = "bullish" if f2 > s2 else "bearish" if f2 < s2 else "neutral"
        return TradeSignal(
            ACTION_HOLD,
            "no_cross",
            bias=bias,
            meta=meta,
        )


class HoldStrategy(Strategy):
    """Always HOLD — useful for connectivity / paper smoke."""

    name = "hold"

    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        return TradeSignal.hold("hold_strategy", last_close=ctx.last_price)
