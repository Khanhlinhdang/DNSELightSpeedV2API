#!/usr/bin/env python3
"""Trading-token lifecycle: email OTP → IMAP read → create_trading_token."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


@dataclass
class TokenState:
    token: Optional[str] = None
    obtained_at: float = 0.0
    refresh_count: int = 0
    last_error: str = ""


class TokenManager:
    """
    Manage DNSE trading tokens for long-running bots.

    Canonical flow (only path used by auto-bot):
      send_email_otp → read OTP from IMAP email → create_trading_token
    """

    def __init__(
        self,
        trader: Any,
        *,
        max_age_seconds: float = 6 * 3600,
        obtain_on_start: bool = True,
    ):
        self.trader = trader
        self.max_age_seconds = float(max_age_seconds)
        self.obtain_on_start = obtain_on_start
        self.state = TokenState()

    @property
    def token(self) -> Optional[str]:
        return self.state.token

    def is_fresh(self) -> bool:
        if not self.state.token:
            return False
        if self.max_age_seconds <= 0:
            return True
        return (time.time() - self.state.obtained_at) < self.max_age_seconds

    def ensure(self, *, force: bool = False) -> str:
        if self.state.token and self.is_fresh() and not force:
            self.trader.trading_token = self.state.token
            return self.state.token
        return self.refresh()

    def refresh(self) -> str:
        logger.info("Refreshing trading token via email OTP flow")
        try:
            tok = self.trader.ensure_trading_token(
                force_refresh=True,
                send_otp=True,
                read_from_email=True,
            )
            self.state.token = tok
            self.state.obtained_at = time.time()
            self.state.refresh_count += 1
            self.state.last_error = ""
            self.trader.trading_token = tok
            return tok
        except Exception as exc:
            self.state.last_error = str(exc)
            raise

    def invalidate(self, reason: str = "") -> None:
        logger.warning("Invalidating trading token: %s", reason)
        self.state.token = None
        self.state.obtained_at = 0.0
        self.trader.trading_token = None
        self.state.last_error = reason

    def handle_api_error(self, exc: Exception) -> bool:
        """Return True if caller should retry after refresh."""
        text = str(exc).upper()
        code = getattr(exc, "code", "") or ""
        if "INVALID_TRADING_TOKEN" in text or str(code).upper() == "INVALID_TRADING_TOKEN":
            self.invalidate(str(exc))
            return True
        return False

    def snapshot(self) -> Dict[str, Any]:
        return {
            "has_token": bool(self.state.token),
            "fresh": self.is_fresh(),
            "age_seconds": (time.time() - self.state.obtained_at) if self.state.obtained_at else None,
            "refresh_count": self.state.refresh_count,
            "last_error": self.state.last_error,
            "flow": "email_otp",
        }
