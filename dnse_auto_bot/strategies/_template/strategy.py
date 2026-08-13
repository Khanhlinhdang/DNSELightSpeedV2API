#!/usr/bin/env python3
"""
Skeleton strategy for newcomers.

After copying this folder to ``strategies/<your_name>/``:

1. Rename the class and set ``name``.
2. Implement ``evaluate``.
3. Uncomment ``@register(...)`` and choose a unique registry name.
4. Import the package from ``strategies/__init__.py`` (or rely on discover).
5. Point JSON config ``strategy.name`` at that registry name.

This template file does **not** call ``@register`` so discovering
``_template`` never pollutes the live registry.
"""
from __future__ import annotations

from typing import Any

from dnse_auto_bot.strategy import (
    ACTION_HOLD,
    Strategy,
    StrategyContext,
    TradeSignal,
)

# from dnse_auto_bot.engine.registry import register


class MyStrategy(Strategy):
    """Replace with your strategy logic."""

    name = "my_strategy"

    def __init__(self, **params: Any):
        self.params = dict(params)

    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        # Example: hold until you add real entry/exit rules.
        if not ctx.closes:
            return TradeSignal(action=ACTION_HOLD, reason="no_bars")
        return TradeSignal(action=ACTION_HOLD, reason="template_hold")


# Uncomment after copying out of _template:
# @register("my_strategy")
# def build_my_strategy(**params: Any) -> MyStrategy:
#     return MyStrategy(**params)
