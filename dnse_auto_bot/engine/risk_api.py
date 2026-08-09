#!/usr/bin/env python3
"""Engine risk_api — validate PortfolioRisk overrides against known fields."""
from __future__ import annotations

import logging
from dataclasses import fields
from typing import Any, Dict, List, Tuple

from dnse_auto_bot.risk import PortfolioRiskConfig, PortfolioRiskManager, RiskProfile

logger = logging.getLogger(__name__)

_KNOWN_RISK_KEYS = {f.name for f in fields(PortfolioRiskConfig)} | {"profile"}


def validate_risk_overrides(
    overrides: Dict[str, Any] | None,
    *,
    strict: bool = False,
) -> Tuple[Dict[str, Any], List[str]]:
    """
    Split risk_overrides into known fields vs unknown keys.

    Returns ``(clean, unknown)``. When ``strict`` and unknown present, raises ValueError.
    """
    raw = dict(overrides or {})
    clean: Dict[str, Any] = {}
    unknown: List[str] = []
    for k, v in raw.items():
        if k in _KNOWN_RISK_KEYS:
            clean[k] = v
        else:
            unknown.append(str(k))
    if unknown:
        msg = f"unknown risk_overrides keys: {unknown}"
        if strict:
            raise ValueError(msg)
        logger.warning(msg)
    return clean, unknown


def build_portfolio_risk(
    profile: str | RiskProfile,
    overrides: Dict[str, Any] | None = None,
    *,
    strict: bool = False,
) -> Tuple[PortfolioRiskConfig, PortfolioRiskManager, List[str]]:
    clean, unknown = validate_risk_overrides(overrides, strict=strict)
    cfg = PortfolioRiskConfig.from_profile(profile, **clean)
    return cfg, PortfolioRiskManager(cfg), unknown
