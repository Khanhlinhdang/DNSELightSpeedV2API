#!/usr/bin/env python3
"""Telegram inbound commands + quiet hours."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.alerts import AlertBus
from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.strategy import HoldStrategy


class _Resp:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestTelegramCommands(unittest.TestCase):
    def test_foreign_chat_ignored(self):
        bus = AlertBus(
            {
                "enabled": True,
                "telegram": {"bot_token": "t", "chat_id": "111"},
                "cooldown_seconds": 0,
            }
        )
        payload = {
            "ok": True,
            "result": [
                {
                    "update_id": 9,
                    "message": {"chat": {"id": 999}, "text": "/kill"},
                }
            ],
        }
        with patch("urllib.request.urlopen", return_value=_Resp(payload)):
            msgs = bus.poll_updates()
        self.assertEqual(msgs, [])

    def test_kill_calls_stop(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = EngineConfig.of(
                mode="paper",
                obtain_token=False,
                enable_websocket=False,
                use_instance_lock=False,
                wait_for_session=False,
                flatten_on_kill=True,
                strategy={"name": "hold", "params": {}},
                symbols=["VN30F1M"],
                runtime_dir=td,
                alerts={"enabled": False, "telegram": {"bot_token": "t", "chat_id": "42"}},
            )
            bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=MagicMock())
            reply = bot.handle_telegram_command("/kill", chat_id="42")
            self.assertEqual(reply, "kill_ok")
            self.assertTrue(bot._stop_flag)
            self.assertTrue((Path(td) / "KILL").exists())
            bot.events.close()

    def test_foreign_chat_command_noop(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = EngineConfig.of(
                mode="paper",
                obtain_token=False,
                enable_websocket=False,
                use_instance_lock=False,
                strategy={"name": "hold", "params": {}},
                symbols=["VN30F1M"],
                runtime_dir=td,
                alerts={"enabled": False, "telegram": {"bot_token": "t", "chat_id": "42"}},
            )
            bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=MagicMock())
            reply = bot.handle_telegram_command("/kill", chat_id="999")
            self.assertEqual(reply, "")
            self.assertFalse(bot._stop_flag)
            bot.events.close()

    def test_quiet_hours_block_info_not_critical(self):
        bus = AlertBus(
            {
                "enabled": True,
                "min_level": "info",
                "cooldown_seconds": 0,
                "quiet_hours": "00:00-23:59",
                "telegram": {"bot_token": "t", "chat_id": "1"},
            }
        )
        self.assertTrue(bus.in_quiet_hours(datetime(2026, 1, 1, 12, 0)))
        posted = []

        def _cap(text):
            posted.append(text)

        with patch.object(bus, "_post_telegram", side_effect=_cap):
            bus.emit("ping", level="info", symbol="X")
            time.sleep(0.15)
            self.assertEqual(posted, [])
            bus.emit("down", level="critical", symbol="X")
            time.sleep(0.25)
        self.assertTrue(any("down" in x for x in posted))


if __name__ == "__main__":
    unittest.main()
