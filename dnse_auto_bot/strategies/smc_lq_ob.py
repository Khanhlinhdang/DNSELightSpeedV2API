#!/usr/bin/env python3
"""Compatibility shim — canonical package is ``dnse_auto_bot.strategies.smc``.

Kept so existing examples/docs can continue::

    from dnse_auto_bot.strategies.smc_lq_ob import SmcLqObStrategy
"""
from __future__ import annotations

from dnse_auto_bot.strategies.smc.strategy import (  # noqa: F401
    DEFAULT_SMC_PARAMS,
    SmcLqObStrategy,
    build_smc_alias,
    build_smc_frame,
    build_smc_lq_ob,
    ohlc_context_to_frame,
    simulate_lq_ob_entries,
    simulate_lq_ob_last_entry,
)

__all__ = [
    "DEFAULT_SMC_PARAMS",
    "SmcLqObStrategy",
    "build_smc_lq_ob",
    "build_smc_alias",
    "build_smc_frame",
    "ohlc_context_to_frame",
    "simulate_lq_ob_entries",
    "simulate_lq_ob_last_entry",
]
