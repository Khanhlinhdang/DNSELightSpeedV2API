#!/usr/bin/env python3
"""
Portfolio / pre-trade risk profiles for DNSE derivative bots.

Separate from ``dnse_auto_bot.trading.RiskConfig`` (per-order qty / affordability).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


class RiskProfile(str, Enum):
    """Selectable risk portfolios."""

    CONSERVATIVE = "conservative"
    BALANCED = "balanced"
    AGGRESSIVE = "aggressive"
    FIXED_QTY = "fixed_qty"
    CUSTOM = "custom"


@dataclass
class PortfolioRiskConfig:
    """Tunable portfolio risk parameters."""

    profile: RiskProfile = RiskProfile.BALANCED

    # Sizing
    default_quantity: int = 1
    max_quantity_per_order: int = 1
    max_open_positions: int = 1
    one_position_per_symbol: bool = True

    # Equity / margin gates (VND secure for DNSE derivatives)
    min_remain_secure: int = 0
    require_affordable: bool = True
    margin_buffer: float = 1.0

    # Kill-switch / daily loss (on remainSecure mark or tracked equity)
    daily_loss_limit_vnd: float = 0.0  # 0 = disabled
    daily_loss_limit_pct: float = 0.0  # of day_start_secure
    max_drawdown_pct: float = 0.0  # of peak secure; 0 = disabled
    pause_on_kill: bool = True

    # Pre-trade market quality
    max_spread_points: float = 0.0  # 0 = disabled (index points)
    max_price_deviation_points: float = 0.0  # vs last; 0 = disabled

    # Execution policy
    allow_add_to_position: bool = False
    flatten_on_opposite_signal: bool = True
    closed_bar_only: bool = True

    # Position brackets / PnL kill
    max_loss_per_trade_points: float = 0.0
    max_hold_seconds: float = 0.0
    trailing_stop_points: float = 0.0
    use_position_pnl_for_kill: bool = False
    point_value_vnd: float = 100_000.0
    daily_realized_loss_limit_vnd: float = 0.0

    extras: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["profile"] = self.profile.value
        return d

    @classmethod
    def from_profile(cls, profile: RiskProfile | str, **overrides: Any) -> "PortfolioRiskConfig":
        if isinstance(profile, RiskProfile):
            p = profile
        else:
            p = RiskProfile(str(profile).strip().lower())
        base = {
            RiskProfile.CONSERVATIVE: cls(
                profile=p,
                default_quantity=1,
                max_quantity_per_order=1,
                max_open_positions=1,
                require_affordable=True,
                daily_loss_limit_pct=2.0,
                max_drawdown_pct=5.0,
                max_spread_points=1.0,
                flatten_on_opposite_signal=True,
                closed_bar_only=True,
            ),
            RiskProfile.BALANCED: cls(
                profile=p,
                default_quantity=1,
                max_quantity_per_order=2,
                max_open_positions=2,
                require_affordable=True,
                daily_loss_limit_pct=5.0,
                max_drawdown_pct=10.0,
                max_spread_points=2.0,
                flatten_on_opposite_signal=True,
                closed_bar_only=True,
            ),
            RiskProfile.AGGRESSIVE: cls(
                profile=p,
                default_quantity=1,
                max_quantity_per_order=5,
                max_open_positions=5,
                require_affordable=True,
                daily_loss_limit_pct=10.0,
                max_drawdown_pct=20.0,
                max_spread_points=5.0,
                allow_add_to_position=True,
                flatten_on_opposite_signal=True,
                closed_bar_only=False,
            ),
            RiskProfile.FIXED_QTY: cls(
                profile=p,
                default_quantity=1,
                max_quantity_per_order=1,
                max_open_positions=1,
                require_affordable=True,
                flatten_on_opposite_signal=True,
                closed_bar_only=True,
            ),
            RiskProfile.CUSTOM: cls(profile=p),
        }[p]
        for k, v in overrides.items():
            if hasattr(base, k):
                setattr(base, k, v)
            else:
                base.extras[k] = v
        base.profile = p
        return base


@dataclass
class RiskDecision:
    ok: bool
    reason: str = ""
    quantity: int = 0
    details: Dict[str, Any] = field(default_factory=dict)


def utc_day_key(ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(
        ts or datetime.now(tz=timezone.utc).timestamp(),
        tz=timezone.utc,
    )
    return dt.strftime("%Y-%m-%d")


class PortfolioRiskManager:
    """Kill-switch + pre-trade gates for DNSE derivative portfolios."""

    def __init__(self, cfg: PortfolioRiskConfig):
        self.cfg = cfg
        self.entries_paused: bool = False
        self.pause_reason: str = ""
        self.day_key: str = utc_day_key()
        self.day_start_secure: float = 0.0
        self.peak_secure: float = 0.0

    def reset_day_if_needed(self, remain_secure: float) -> None:
        key = utc_day_key()
        if key != self.day_key or self.day_start_secure <= 0:
            self.day_key = key
            self.day_start_secure = float(remain_secure)
        self.peak_secure = max(self.peak_secure, float(remain_secure), self.day_start_secure)

    def pause(self, reason: str) -> None:
        self.entries_paused = True
        self.pause_reason = reason

    def resume(self) -> None:
        self.entries_paused = False
        self.pause_reason = ""

    def check_kill(
        self,
        *,
        remain_secure: float,
        open_positions: int,
        unrealized_pnl_vnd: float = 0.0,
        realized_pnl_vnd: float = 0.0,
    ) -> RiskDecision:
        self.reset_day_if_needed(remain_secure)
        if self.entries_paused:
            return RiskDecision(False, f"entries_paused:{self.pause_reason}")
        if self.cfg.max_open_positions > 0 and open_positions >= self.cfg.max_open_positions:
            return RiskDecision(False, f"max_open_positions={open_positions}")
        if self.cfg.min_remain_secure > 0 and remain_secure < self.cfg.min_remain_secure:
            return RiskDecision(False, f"min_remain_secure={remain_secure}")

        day_pnl = float(remain_secure) - float(self.day_start_secure or remain_secure)
        if self.cfg.use_position_pnl_for_kill:
            day_pnl = float(realized_pnl_vnd) + float(unrealized_pnl_vnd)

        if self.cfg.daily_realized_loss_limit_vnd > 0 and realized_pnl_vnd <= -abs(
            self.cfg.daily_realized_loss_limit_vnd
        ):
            reason = f"daily_realized_loss_vnd={realized_pnl_vnd:.0f}"
            if self.cfg.pause_on_kill:
                self.pause(reason)
            return RiskDecision(False, reason)

        if self.cfg.daily_loss_limit_vnd > 0 and day_pnl <= -abs(self.cfg.daily_loss_limit_vnd):
            reason = f"daily_loss_vnd={day_pnl:.0f}"
            if self.cfg.pause_on_kill:
                self.pause(reason)
            return RiskDecision(False, reason)
        if self.cfg.daily_loss_limit_pct > 0 and self.day_start_secure > 0:
            lim = self.day_start_secure * self.cfg.daily_loss_limit_pct / 100.0
            if day_pnl <= -abs(lim):
                reason = f"daily_loss_pct={day_pnl:.0f}"
                if self.cfg.pause_on_kill:
                    self.pause(reason)
                return RiskDecision(False, reason)
        if self.cfg.max_drawdown_pct > 0 and self.peak_secure > 0:
            dd = (self.peak_secure - remain_secure) / self.peak_secure * 100.0
            if dd >= self.cfg.max_drawdown_pct:
                reason = f"max_drawdown_pct={dd:.2f}"
                if self.cfg.pause_on_kill:
                    self.pause(reason)
                return RiskDecision(False, reason)
        return RiskDecision(True, "ok")

    def check_pretrade(
        self,
        *,
        quantity: int,
        last_price: Optional[float],
        signal_price: Optional[float],
        bid: Optional[float],
        ask: Optional[float],
        has_symbol_position: bool,
    ) -> RiskDecision:
        qty = int(quantity)
        if qty <= 0:
            return RiskDecision(False, "quantity<=0")
        if qty > self.cfg.max_quantity_per_order:
            return RiskDecision(False, f"max_quantity_per_order={qty}")
        if self.cfg.one_position_per_symbol and has_symbol_position and not self.cfg.allow_add_to_position:
            return RiskDecision(False, "one_position_per_symbol")
        if (
            self.cfg.max_spread_points > 0
            and bid is not None
            and ask is not None
            and ask >= bid
        ):
            spread = float(ask) - float(bid)
            if spread > self.cfg.max_spread_points:
                return RiskDecision(False, f"spread_points={spread}")
        if (
            self.cfg.max_price_deviation_points > 0
            and last_price
            and signal_price
        ):
            dev = abs(float(signal_price) - float(last_price))
            if dev > self.cfg.max_price_deviation_points:
                return RiskDecision(False, f"price_deviation={dev}")
        return RiskDecision(True, "ok", quantity=qty)

    def size_quantity(self, requested: Optional[int]) -> int:
        q = int(requested if requested is not None else self.cfg.default_quantity)
        return max(0, min(q, self.cfg.max_quantity_per_order))
