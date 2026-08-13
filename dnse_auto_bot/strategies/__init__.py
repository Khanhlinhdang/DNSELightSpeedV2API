"""Builtin strategies (auto-discovered by registry)."""
from __future__ import annotations

from typing import Any, Optional

from dnse_auto_bot.engine.registry import register
from dnse_auto_bot.strategy import (
    ACTION_BUY,
    ACTION_HOLD,
    ACTION_SELL,
    EmaStrategy,
    HoldStrategy,
    Strategy,
    StrategyContext,
    TradeSignal,
)


def register_smc_plugins() -> None:
    """(Re)register SMC package factories — safe after ``registry.clear()``."""
    try:
        from dnse_auto_bot.strategies.smc.strategy import build_smc_alias, build_smc_lq_ob
    except Exception:
        return
    register("smc_lq_ob", build_smc_lq_ob)
    register("smc", build_smc_alias)


def register_builtins() -> None:
    """Idempotent registration of shipped strategies."""

    @register("ema")
    def build_ema(**params):
        return EmaStrategy(
            fast=int(params.get("fast", 9)),
            slow=int(params.get("slow", 21)),
        )

    @register("ema_crossover")
    def build_ema_alias(**params):
        return build_ema(**params)

    @register("hold")
    def build_hold(**params):
        return HoldStrategy()

    @register("ema_with_bracket")
    def build_ema_bracket(**params):
        return EmaBracketStrategy(
            fast=int(params.get("fast", 9)),
            slow=int(params.get("slow", 21)),
            sl_points=float(params.get("sl_points", 5)),
            tp_points=float(params.get("tp_points", 8)),
            trailing_stop_points=float(params.get("trailing_stop_points", 0)),
            max_hold_seconds=float(params.get("max_hold_seconds", 0)),
            min_bars=int(params.get("min_bars", 0)),
        )

    register_smc_plugins()


class EmaBracketStrategy(Strategy):
    """EMA crossover that attaches SL/TP brackets on entry signals."""

    name = "ema_with_bracket"

    def __init__(
        self,
        fast: int = 9,
        slow: int = 21,
        sl_points: float = 5.0,
        tp_points: float = 8.0,
        trailing_stop_points: float = 0.0,
        max_hold_seconds: float = 0.0,
        min_bars: int = 0,
    ):
        self._inner = EmaStrategy(fast=fast, slow=slow)
        self.fast = fast
        self.slow = slow
        self.sl_points = float(sl_points)
        self.tp_points = float(tp_points)
        self.trailing_stop_points = float(trailing_stop_points)
        self.max_hold_seconds = float(max_hold_seconds)
        self.min_bars = int(min_bars)

    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        if self.min_bars and len(ctx.closes) < self.min_bars:
            return TradeSignal(action=ACTION_HOLD, reason="warmup")
        sig = self._inner.evaluate(ctx)
        if not sig.is_entry or ctx.last_price is None:
            return sig
        px = float(ctx.last_price)
        if sig.action == ACTION_BUY:
            sig.stop_loss = round(px - self.sl_points, 1) if self.sl_points else None
            sig.take_profit = round(px + self.tp_points, 1) if self.tp_points else None
        elif sig.action == ACTION_SELL:
            sig.stop_loss = round(px + self.sl_points, 1) if self.sl_points else None
            sig.take_profit = round(px - self.tp_points, 1) if self.tp_points else None
        sig.meta["trailing_stop_points"] = self.trailing_stop_points
        sig.meta["max_hold_seconds"] = self.max_hold_seconds
        return sig


register_builtins()

# Ensure SMC package is importable (discover also loads it)
try:
    from dnse_auto_bot.strategies import smc as _smc_pkg  # noqa: F401
except Exception:
    pass
