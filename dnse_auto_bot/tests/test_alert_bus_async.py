#!/usr/bin/env python3
"""Alert bus async emit tests."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.alerts import AlertBus


class TestAlertBusAsync(unittest.TestCase):
    def test_emit_returns_quickly_with_slow_post(self):
        bus = AlertBus(
            {
                "enabled": True,
                "min_level": "info",
                "cooldown_seconds": 0,
                "telegram": {"bot_token": "t", "chat_id": "1"},
            }
        )

        def slow_post(text):
            time.sleep(0.5)

        with patch.object(bus, "_post_telegram", side_effect=slow_post):
            t0 = time.time()
            bus.emit("ping", level="info", symbol="X")
            elapsed = time.time() - t0
        self.assertLess(elapsed, 0.2)


if __name__ == "__main__":
    unittest.main()
