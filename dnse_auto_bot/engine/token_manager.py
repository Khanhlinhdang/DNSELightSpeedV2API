#!/usr/bin/env python3
"""Trading-token lifecycle: email OTP → IMAP read → create_trading_token."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

AlertFn = Callable[..., None]


@dataclass
class TokenState:
    token: Optional[str] = None
    obtained_at: float = 0.0
    refresh_count: int = 0
    last_error: str = ""
    consecutive_failures: int = 0
    next_retry_at: float = 0.0
    alert_emitted: bool = False


class TokenManager:
    """
    Manage DNSE trading tokens for long-running bots.

    Canonical flow (only path used by auto-bot):
      send_email_otp → read OTP from IMAP email → create_trading_token

    Failed refreshes use exponential backoff to avoid OTP spam.
    """

    def __init__(
        self,
        trader: Any,
        *,
        max_age_seconds: float = 6 * 3600,
        obtain_on_start: bool = True,
        base_backoff_sec: float = 30.0,
        max_backoff_sec: float = 900.0,
        alert_after_failures: int = 3,
        on_alert: Optional[AlertFn] = None,
    ):
        self.trader = trader
        self.max_age_seconds = float(max_age_seconds)
        self.obtain_on_start = obtain_on_start
        self.base_backoff_sec = float(base_backoff_sec)
        self.max_backoff_sec = float(max_backoff_sec)
        self.alert_after_failures = int(alert_after_failures)
        self.on_alert = on_alert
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

    def in_backoff(self) -> bool:
        return time.time() < float(self.state.next_retry_at or 0.0)

    def backoff_remaining(self) -> float:
        rem = float(self.state.next_retry_at or 0.0) - time.time()
        return max(0.0, rem)

    def _backoff_seconds(self) -> float:
        n = max(1, int(self.state.consecutive_failures))
        return min(self.max_backoff_sec, self.base_backoff_sec * (2 ** (n - 1)))

    def ensure(self, *, force: bool = False) -> str:
        if self.state.token and self.is_fresh() and not force:
            self.trader.trading_token = self.state.token
            return self.state.token
        return self.refresh(force=force)

    def refresh(self, *, force: bool = False) -> str:
        if not force and self.in_backoff():
            raise RuntimeError(
                f"token refresh backoff {self.backoff_remaining():.0f}s remaining "
                f"(last_error={self.state.last_error})"
            )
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
            self.state.consecutive_failures = 0
            self.state.next_retry_at = 0.0
            self.state.alert_emitted = False
            self.trader.trading_token = tok
            return tok
        except Exception as exc:
            self.state.last_error = str(exc)
            self.state.consecutive_failures += 1
            delay = self._backoff_seconds()
            self.state.next_retry_at = time.time() + delay
            logger.warning(
                "Token refresh failed (n=%s backoff=%.0fs): %s",
                self.state.consecutive_failures,
                delay,
                exc,
            )
            if (
                self.on_alert
                and self.state.consecutive_failures >= self.alert_after_failures
                and not self.state.alert_emitted
            ):
                try:
                    self.on_alert(
                        "token_refresh_failed",
                        level="critical",
                        error=str(exc),
                        failures=self.state.consecutive_failures,
                        backoff_sec=delay,
                    )
                    self.state.alert_emitted = True
                except Exception:
                    pass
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
            # Allow one immediate refresh attempt after invalid token.
            self.state.next_retry_at = 0.0
            return True
        return False

    def snapshot(self) -> Dict[str, Any]:
        return {
            "has_token": bool(self.state.token),
            "fresh": self.is_fresh(),
            "age_seconds": (time.time() - self.state.obtained_at) if self.state.obtained_at else None,
            "refresh_count": self.state.refresh_count,
            "last_error": self.state.last_error,
            "consecutive_failures": self.state.consecutive_failures,
            "in_backoff": self.in_backoff(),
            "backoff_remaining_sec": self.backoff_remaining(),
            "next_retry_at": self.state.next_retry_at or None,
            "flow": "email_otp",
        }
