#!/usr/bin/env python3
"""Single entry-risk gate: remote_kill → circuit → session → gates → kill → pretrade → afford → OMS rate."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from dnse_auto_bot.engine.affordability import AffordabilitySnapshot
from dnse_auto_bot.engine.market_gates import GateDecision
from dnse_auto_bot.risk import RiskDecision


@dataclass
class GatewayDecision:
    ok: bool
    reason: str
    stage: str
    quantity: int = 0
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "stage": self.stage,
            "quantity": self.quantity,
            "details": self.details,
        }


def _block(stage: str, reason: str, **details: Any) -> GatewayDecision:
    return GatewayDecision(False, reason=reason, stage=stage, quantity=0, details=dict(details))


def evaluate_entry(
    *,
    remote_kill: bool = False,
    circuit_paused: bool = False,
    session_ready: bool = True,
    market_open: bool = True,
    wait_for_session: bool = False,
    gate: Optional[GateDecision] = None,
    kill: Optional[RiskDecision] = None,
    pretrade: Optional[RiskDecision] = None,
    afford: Optional[AffordabilitySnapshot] = None,
    skip_afford: bool = False,
    oms_rate_block: Optional[str] = None,
    day_budget_block: Optional[str] = None,
    want_qty: int = 0,
) -> GatewayDecision:
    """
    Ordered entry blockers. First failure wins so eval and live share reason codes.
    """
    if remote_kill:
        return _block("remote_kill", "remote_kill")
    if circuit_paused:
        return _block("circuit", "circuit_open")
    if not session_ready:
        return _block("session", "session_not_ready")
    if wait_for_session and not market_open:
        return _block("session", "session_closed")
    if gate is not None and not gate.ok:
        return _block("gates", gate.reason or "gate_block")
    if kill is not None and not kill.ok:
        return _block("kill", kill.reason or "kill_block")
    if pretrade is not None and not pretrade.ok:
        return _block("pretrade", pretrade.reason or "pretrade_block", quantity=pretrade.quantity)
    qty = int(want_qty or 0)
    if not skip_afford and afford is not None:
        if not afford.affordable:
            return _block(
                "afford",
                "underfunded",
                qmax=afford.qmax,
                want_qty=afford.want_qty,
                remain_secure=afford.remain_secure,
            )
        if afford.effective_qty > 0:
            qty = int(afford.effective_qty)
    if oms_rate_block:
        return _block("oms_rate", str(oms_rate_block))
    if day_budget_block:
        return _block("oms_rate", str(day_budget_block))
    return GatewayDecision(True, reason="ok", stage="ok", quantity=qty)


def evaluate_entry_for_bot(bot: Any, **kwargs: Any) -> GatewayDecision:
    """Build ordered entry decision from a bot instance plus optional overrides."""
    return evaluate_entry(
        remote_kill=bool(bot._remote_kill_active()),
        circuit_paused=bool(bot.reconcile_breaker.trading_paused),
        session_ready=bool(getattr(bot, "_session_ready", True)),
        market_open=bool(getattr(bot, "_market_open", True)),
        wait_for_session=bool(bot.config.wait_for_session),
        **kwargs,
    )
