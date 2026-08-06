#!/usr/bin/env python3
"""Simple failure circuit breaker for reconcile / trading pause."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class CircuitBreaker:
    """
    Trip after ``threshold`` consecutive failures; stay open for ``cooldown_sec``.

    While open, callers should pause new trading. Success resets failure count
    and closes the circuit.
    """

    threshold: int = 5
    cooldown_sec: float = 120.0
    failures: int = 0
    opened_at: float = 0.0
    last_error: str = ""
    trips: int = 0

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = 0.0
        self.last_error = ""

    def record_failure(self, error: str = "") -> bool:
        """
        Record a failure. Returns True if this call newly opens the circuit.
        """
        self.failures += 1
        self.last_error = str(error or "")
        if self.failures >= max(1, int(self.threshold)) and not self.is_open:
            self.opened_at = time.time()
            self.trips += 1
            return True
        return False

    @property
    def is_open(self) -> bool:
        if self.opened_at <= 0:
            return False
        if time.time() - self.opened_at >= float(self.cooldown_sec):
            # Cooldown elapsed — half-open: allow one attempt (not fully closed).
            return False
        return True

    @property
    def trading_paused(self) -> bool:
        """True while circuit is hard-open (within cooldown)."""
        return self.is_open

    def allow_probe(self) -> bool:
        """True when closed or cooldown elapsed (half-open probe)."""
        return not self.is_open

    def snapshot(self) -> Dict[str, Any]:
        return {
            "failures": self.failures,
            "threshold": self.threshold,
            "cooldown_sec": self.cooldown_sec,
            "is_open": self.is_open,
            "trading_paused": self.trading_paused,
            "opened_at": self.opened_at or None,
            "last_error": self.last_error,
            "trips": self.trips,
        }
