"""SMC LQ Sweep → Order-Block strategy package.

Registry names: ``smc_lq_ob``, ``smc``.
Canonical modules: ``strategy``, ``joshua``.
"""
from __future__ import annotations

from . import strategy as _strategy
from .strategy import (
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

# Ensure @register side-effects from strategy module.
_ = _strategy
