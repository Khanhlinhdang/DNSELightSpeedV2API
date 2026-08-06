#!/usr/bin/env python3
"""Rate-limit helpers and typed API errors (patterns from dnse Pydantic SDK)."""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True, slots=True)
class RateLimitInfo:
    """Parsed ``X-RateLimit-*`` headers."""

    limit: Optional[int] = None
    remaining: Optional[int] = None
    reset_at: Optional[int] = None

    @property
    def seconds_until_reset(self) -> float:
        if self.reset_at is None:
            return 0.0
        return max(0.0, float(self.reset_at) - time.time())


def parse_rate_limit_info(headers: Optional[Mapping[str, str]]) -> Optional[RateLimitInfo]:
    if not headers:
        return None
    lowered = {str(k).lower(): v for k, v in headers.items()}

    def _safe_int(key: str) -> Optional[int]:
        val = lowered.get(key)
        if val is None:
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    limit = _safe_int("x-ratelimit-limit")
    remaining = _safe_int("x-ratelimit-remaining")
    reset_at = _safe_int("x-ratelimit-reset")
    if limit is None and remaining is None and reset_at is None:
        return None
    return RateLimitInfo(limit=limit, remaining=remaining, reset_at=reset_at)


class DNSEAPIError(Exception):
    """Raised when a REST call returns a non-success HTTP status (if ``raise_on_error``)."""

    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = None,
        code: Optional[str] = None,
        body: Any = None,
        method: Optional[str] = None,
        rate_limit_info: Optional[RateLimitInfo] = None,
        retry_after: Optional[float] = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.body = body
        self.method = method
        self.rate_limit_info = rate_limit_info
        self.retry_after = retry_after

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.method:
            parts.append(f"method={self.method}")
        if self.status is not None:
            parts.append(f"status={self.status}")
        if self.code:
            parts.append(f"code={self.code}")
        return " | ".join(parts)


class DNSEAuthError(DNSEAPIError):
    """Authentication / authorization failure (401/403)."""


class DNSERateLimitError(DNSEAPIError):
    """HTTP 429 rate limited."""


class DNSESessionExpiredError(DNSEAuthError):
    """Trading token expired / invalid (``INVALID_TRADING_TOKEN``)."""


TOKEN_EXPIRY_CODES = frozenset({"INVALID_TRADING_TOKEN"})

__all__ = [
    "RateLimitInfo",
    "parse_rate_limit_info",
    "DNSEAPIError",
    "DNSEAuthError",
    "DNSERateLimitError",
    "DNSESessionExpiredError",
    "TOKEN_EXPIRY_CODES",
]
