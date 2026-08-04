#!/usr/bin/env python3
"""Paper broker — simulate fills with fee / qmax / session parity knobs."""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from dnse_auto_bot.strategy import TradeSignal


@dataclass
class PaperFill:
    id: str
    symbol: str
    side: str
    quantity: int
    price: float
    ts: float
    signal_action: str
    reason: str = ""
    fee_points: float = 0.0


@dataclass
class PaperPosition:
    symbol: str
    side: str  # LONG | SHORT
    quantity: int
    avg_price: float
    unrealized: float = 0.0


@dataclass
class PaperBroker:
    """In-memory paper exchange for DNSE derivative signals."""

    slippage_ticks: float = 0.0
    tick_size: float = 0.1
    fee_points: float = 0.0
    qmax: int = 100
    session_ok: bool = True
    cash_secure: float = 0.0
    fills: List[PaperFill] = field(default_factory=list)
    positions: Dict[str, PaperPosition] = field(default_factory=dict)
    orders: List[Dict[str, Any]] = field(default_factory=list)
    realized_pnl: float = 0.0
    fees_paid: float = 0.0

    def reset(self) -> None:
        self.fills.clear()
        self.positions.clear()
        self.orders.clear()
        self.realized_pnl = 0.0
        self.fees_paid = 0.0

    def _slip(self, side: str, price: float) -> float:
        slip = self.slippage_ticks * self.tick_size
        if side == "NB":
            return round(price + slip, 1)
        return round(price - slip, 1)

    def execute(
        self,
        *,
        symbol: str,
        signal: TradeSignal,
        price: float,
        quantity: int,
    ) -> Dict[str, Any]:
        if not self.session_ok:
            return {"skipped": True, "reason": "session_blocked", "mode": "paper"}
        if signal.is_exit:
            return self.close(symbol, price=price, reason=signal.reason)

        if not signal.is_entry or not signal.side:
            return {"skipped": True, "reason": f"no_entry:{signal.action}"}

        if int(quantity) > int(self.qmax):
            return {
                "mode": "paper",
                "skipped": True,
                "reason": "qmax_exceed",
                "qmax": self.qmax,
            }

        fill_px = self._slip(signal.side, float(price))
        fee = float(self.fee_points) * int(quantity)
        fill = PaperFill(
            id=str(uuid.uuid4())[:8],
            symbol=symbol,
            side=signal.side,
            quantity=int(quantity),
            price=fill_px,
            ts=time.time(),
            signal_action=signal.action,
            reason=signal.reason,
            fee_points=fee,
        )
        self.fills.append(fill)
        self.fees_paid += fee
        self.orders.append(
            {
                "id": fill.id,
                "symbol": symbol,
                "side": signal.side,
                "price": fill_px,
                "quantity": quantity,
                "orderStatus": "Filled",
                "marketType": "DERIVATIVE",
                "paper": True,
            }
        )
        pos_side = "LONG" if signal.side == "NB" else "SHORT"
        existing = self.positions.get(symbol)
        if existing and existing.side != pos_side:
            self.close(symbol, price=fill_px, reason="reverse")
            existing = None
        if existing is None:
            self.positions[symbol] = PaperPosition(symbol, pos_side, quantity, fill_px)
        else:
            total = existing.quantity + quantity
            existing.avg_price = (
                (existing.avg_price * existing.quantity + fill_px * quantity) / total
            )
            existing.quantity = total
        return {
            "mode": "paper",
            "fill": asdict(fill),
            "position": asdict(self.positions[symbol]),
            "oms_status": "Filled",
        }

    def close(self, symbol: str, *, price: float, reason: str = "") -> Dict[str, Any]:
        pos = self.positions.pop(symbol, None)
        if not pos:
            return {"skipped": True, "reason": "no_position", "mode": "paper"}
        sign = 1 if pos.side == "LONG" else -1
        pnl = (float(price) - pos.avg_price) * sign * pos.quantity
        fee = float(self.fee_points) * pos.quantity
        self.fees_paid += fee
        self.realized_pnl += pnl - fee
        return {
            "mode": "paper",
            "closed": asdict(pos),
            "pnl_points": pnl - fee,
            "fee_points": fee,
            "reason": reason,
            "oms_status": "Filled",
        }

    def snapshot(self) -> Dict[str, Any]:
        return {
            "positions": [asdict(p) for p in self.positions.values()],
            "fills": [asdict(f) for f in self.fills[-50:]],
            "realized_pnl_points": self.realized_pnl,
            "fees_paid_points": self.fees_paid,
            "n_orders": len(self.orders),
            "qmax": self.qmax,
        }
