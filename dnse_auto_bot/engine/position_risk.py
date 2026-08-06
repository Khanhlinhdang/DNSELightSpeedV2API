#!/usr/bin/env python3
"""Position-level risk: SL / TP / trailing / time-stop brackets."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from dnse_auto_bot.strategy import ACTION_CLOSE, TradeSignal


def bracket_key(symbol: str, contract: Optional[str] = None, trading: Optional[str] = None) -> str:
    """Prefer trading alias, then contract, then symbol (derivatives-aware)."""
    for cand in (trading, contract, symbol):
        if cand:
            return str(cand).strip().upper()
    return str(symbol or "").strip().upper()


@dataclass
class PositionBracket:
    symbol: str
    side: str  # LONG | SHORT
    quantity: int
    entry_price: float
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    trailing_stop_points: float = 0.0
    trail_peak: Optional[float] = None  # best favorable price for trail
    opened_at: float = field(default_factory=time.time)
    max_hold_seconds: float = 0.0
    max_loss_points: float = 0.0
    # When True, hard SL/TP (and max_loss_points) are managed by exchange pnl-configs.
    exchange_tp_sl: bool = False
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PositionBracket":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


@dataclass
class PositionRiskConfig:
    max_loss_per_trade_points: float = 0.0
    max_hold_seconds: float = 0.0
    trailing_stop_points: float = 0.0
    point_value_vnd: float = 100_000.0  # VN30 futures approx
    use_position_pnl_for_kill: bool = True
    daily_realized_loss_limit_vnd: float = 0.0


class PositionRiskEngine:
    """Track open brackets and emit CLOSE signals when risk is hit."""

    def __init__(self, cfg: Optional[PositionRiskConfig] = None):
        self.cfg = cfg or PositionRiskConfig()
        self.brackets: Dict[str, PositionBracket] = {}
        self.realized_pnl_points: float = 0.0
        self.realized_pnl_vnd: float = 0.0

    def load(self, data: Dict[str, Any]) -> None:
        self.brackets = {
            k: PositionBracket.from_dict(v)
            for k, v in (data.get("brackets") or {}).items()
        }
        self.realized_pnl_points = float(data.get("realized_pnl_points") or 0.0)
        self.realized_pnl_vnd = float(data.get("realized_pnl_vnd") or 0.0)

    def dump(self) -> Dict[str, Any]:
        return {
            "brackets": {k: v.to_dict() for k, v in self.brackets.items()},
            "realized_pnl_points": self.realized_pnl_points,
            "realized_pnl_vnd": self.realized_pnl_vnd,
        }

    def register_from_signal(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        entry_price: float,
        signal: TradeSignal,
        contract: Optional[str] = None,
        trading: Optional[str] = None,
        key: Optional[str] = None,
    ) -> PositionBracket:
        pos_side = "LONG" if side in {"NB", "LONG", "BUY"} else "SHORT"
        sl = signal.stop_loss
        tp = signal.take_profit
        trail = float(signal.meta.get("trailing_stop_points") or self.cfg.trailing_stop_points or 0)
        max_hold = float(signal.meta.get("max_hold_seconds") or self.cfg.max_hold_seconds or 0)
        max_loss = float(signal.meta.get("max_loss_points") or self.cfg.max_loss_per_trade_points or 0)
        br_key = key or bracket_key(symbol, contract=contract, trading=trading)
        br = PositionBracket(
            symbol=br_key,
            side=pos_side,
            quantity=int(quantity),
            entry_price=float(entry_price),
            stop_loss=float(sl) if sl is not None else None,
            take_profit=float(tp) if tp is not None else None,
            trailing_stop_points=trail,
            trail_peak=float(entry_price),
            max_hold_seconds=max_hold,
            max_loss_points=max_loss,
            meta={"alias_symbol": symbol, "contract": contract, "trading": trading},
        )
        self.brackets[br_key] = br
        return br

    def get(self, symbol: str, *, contract: Optional[str] = None, trading: Optional[str] = None) -> Optional[PositionBracket]:
        key = bracket_key(symbol, contract=contract, trading=trading)
        if key in self.brackets:
            return self.brackets[key]
        # Fallback: legacy symbol-only keys
        for cand in (trading, contract, symbol):
            if cand and str(cand) in self.brackets:
                return self.brackets[str(cand)]
            if cand and str(cand).upper() in self.brackets:
                return self.brackets[str(cand).upper()]
        return self.brackets.get(symbol)

    def mark_exchange_tp_sl(
        self,
        symbol: str,
        enabled: bool = True,
        *,
        contract: Optional[str] = None,
        trading: Optional[str] = None,
    ) -> None:
        br = self.get(symbol, contract=contract, trading=trading)
        if br is not None:
            br.exchange_tp_sl = bool(enabled)

    def clear(
        self,
        symbol: str,
        *,
        exit_price: Optional[float] = None,
        contract: Optional[str] = None,
        trading: Optional[str] = None,
    ) -> None:
        key = bracket_key(symbol, contract=contract, trading=trading)
        br = self.brackets.pop(key, None)
        if br is None:
            for cand in (trading, contract, symbol):
                if cand and cand in self.brackets:
                    br = self.brackets.pop(cand, None)
                    break
                if cand and str(cand).upper() in self.brackets:
                    br = self.brackets.pop(str(cand).upper(), None)
                    break
        if br and exit_price is not None:
            sign = 1 if br.side == "LONG" else -1
            pnl = (float(exit_price) - br.entry_price) * sign * br.quantity
            self.realized_pnl_points += pnl
            self.realized_pnl_vnd += pnl * self.cfg.point_value_vnd

    def unrealized_points(self, marks: Dict[str, float]) -> float:
        total = 0.0
        for sym, br in self.brackets.items():
            px = marks.get(sym)
            if px is None:
                # try alias lookups
                for alt in (br.meta.get("alias_symbol"), br.meta.get("trading"), br.meta.get("contract")):
                    if alt and alt in marks:
                        px = marks[alt]
                        break
            if px is None:
                continue
            sign = 1 if br.side == "LONG" else -1
            total += (float(px) - br.entry_price) * sign * br.quantity
        return total

    def check(
        self,
        symbol: str,
        *,
        last_price: Optional[float],
        now: Optional[float] = None,
        contract: Optional[str] = None,
        trading: Optional[str] = None,
    ) -> Optional[TradeSignal]:
        br = self.get(symbol, contract=contract, trading=trading)
        if not br or last_price is None:
            return None
        px = float(last_price)
        now_ts = float(now if now is not None else time.time())

        # Update trailing peak
        if br.trailing_stop_points > 0:
            if br.side == "LONG":
                br.trail_peak = max(br.trail_peak or px, px)
                trail_stop = float(br.trail_peak) - br.trailing_stop_points
                if px <= trail_stop:
                    return TradeSignal(action=ACTION_CLOSE, reason=f"trailing_stop@{px}")
            else:
                br.trail_peak = min(br.trail_peak or px, px)
                trail_stop = float(br.trail_peak) + br.trailing_stop_points
                if px >= trail_stop:
                    return TradeSignal(action=ACTION_CLOSE, reason=f"trailing_stop@{px}")

        # Hard SL/TP / max-loss: skip when exchange pnl-configs owns them.
        if not br.exchange_tp_sl:
            if br.stop_loss is not None:
                if br.side == "LONG" and px <= br.stop_loss:
                    return TradeSignal(action=ACTION_CLOSE, reason=f"stop_loss@{px}")
                if br.side == "SHORT" and px >= br.stop_loss:
                    return TradeSignal(action=ACTION_CLOSE, reason=f"stop_loss@{px}")

            if br.take_profit is not None:
                if br.side == "LONG" and px >= br.take_profit:
                    return TradeSignal(action=ACTION_CLOSE, reason=f"take_profit@{px}")
                if br.side == "SHORT" and px <= br.take_profit:
                    return TradeSignal(action=ACTION_CLOSE, reason=f"take_profit@{px}")

            if br.max_loss_points > 0:
                sign = 1 if br.side == "LONG" else -1
                pnl = (px - br.entry_price) * sign
                if pnl <= -abs(br.max_loss_points):
                    return TradeSignal(action=ACTION_CLOSE, reason=f"max_loss_points={pnl}")

        if br.max_hold_seconds > 0 and (now_ts - br.opened_at) >= br.max_hold_seconds:
            return TradeSignal(action=ACTION_CLOSE, reason="max_hold_seconds")

        return None

    def check_all(self, marks: Dict[str, float]) -> List[TradeSignal]:
        out: List[TradeSignal] = []
        for sym, px in marks.items():
            sig = self.check(sym, last_price=px)
            if sig:
                sig.meta["symbol"] = sym
                out.append(sig)
        return out
