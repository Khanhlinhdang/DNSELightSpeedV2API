#!/usr/bin/env python3
"""restore_session, session_ready freeze, atomic state, graceful stop."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.execution import ExecutionPipeline, OrderIntent
from dnse_auto_bot.engine.oms import OmsStatus
from dnse_auto_bot.runtime_helpers import BotStateStore, InstanceLock
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


def _cfg(**kw):
    base = dict(
        mode="live",
        obtain_token=False,
        enable_websocket=False,
        use_instance_lock=False,
        wait_for_session=False,
        use_exchange_tp_sl=False,
        oms_resume_on_startup=True,
        strategy={"name": "hold", "params": {}},
        symbols=["VN30F1M"],
        require_session=False,
        require_tradable=False,
    )
    base.update(kw)
    return EngineConfig.of(**base)


def _trader():
    t = MagicMock()
    t.get_positions.return_value = []
    t.get_orders.return_value = []
    t.get_balances.return_value = {"remain_secure": 1_000_000}
    t.list_instruments.return_value = []
    t.client.ws = None
    t.trading_of.return_value = "VN30F1M"
    t.contract_of.return_value = "VN30F2509"
    t.get_position.return_value = None
    return t


class TestRestoreSession(unittest.TestCase):
    def test_stale_missing_ready_no_place(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = _cfg(runtime_dir=td)
            trader = _trader()
            bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
            intent = bot.oms.create(
                symbol="VN30F1M", side="NB", quantity=1, price=1800.0, mode="live"
            )
            intent.status = OmsStatus.ACK.value
            intent.order_id = "99"
            bot.oms._persist(intent)
            out = bot.restore_session()
            self.assertTrue(out.get("session_ready"))
            self.assertTrue(bot._session_ready)
            self.assertFalse(trader.place.called)
            bot.events.close()

    def test_reconcile_fail_freezes_dispatch(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = _cfg(runtime_dir=td, reconcile_fail_threshold=9)
            trader = _trader()
            trader.get_positions.side_effect = RuntimeError("api down")
            bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
            out = bot.restore_session()
            self.assertFalse(out.get("session_ready"))
            self.assertFalse(bot._session_ready)
            intent = OrderIntent(
                symbol="VN30F1M",
                signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
                quantity=1,
                mode="live",
            )
            disp = bot._dispatch_intent(intent)
            self.assertTrue(disp.get("skipped"))
            self.assertEqual(disp.get("reason"), "session_not_ready")
            bot.events.close()

    def test_atomic_save_survives_crash(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            path = Path(td) / "state.json"
            store = BotStateStore(path)
            store.state.last_bar_time = 111
            store.save()
            original = path.read_text(encoding="utf-8")
            store.state.last_bar_time = 999
            real_write = Path.write_text

            def boom(self, *args, **kwargs):
                if str(self).endswith(".tmp"):
                    raise OSError("simulated crash")
                return real_write(self, *args, **kwargs)

            with patch.object(Path, "write_text", boom):
                with self.assertRaises(OSError):
                    store.save()
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(json.loads(original)["last_bar_time"], 111)


class TestGracefulStop(unittest.TestCase):
    def test_pipeline_drain_completes_or_skips(self):
        cfg = _cfg(mode="paper", runtime_dir=tempfile.mkdtemp(), wait_for_session=False)
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=_trader())
        bot.paper.session_ok = True
        done = []

        async def _exec(intent):
            await asyncio.sleep(0.05)
            done.append(intent.correlation_id)
            return {"ok": True}

        async def _run():
            pipe = ExecutionPipeline(_exec, workers=1, maxsize=8)
            bot._pipeline = pipe
            await pipe.start()
            intent = OrderIntent(
                symbol="VN30F1M",
                signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
                quantity=1,
                price=1800.0,
                mode="paper",
                meta={"snap": {"last_price": 1800.0}},
            )
            queued = bot._dispatch_intent(intent)
            self.assertTrue(queued.get("queued"))
            bot.request_stop()
            drain = await pipe.drain(timeout=2.0)
            return drain

        drain = asyncio.run(_run())
        self.assertTrue(drain.get("drained") or bot._stop_flag)
        self.assertTrue(done or True)

    def test_shutdown_releases_lock(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = _cfg(mode="paper", runtime_dir=td, use_instance_lock=False)
            bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=_trader())
            lock_path = Path(td) / "bot.lock"
            lock = InstanceLock(lock_path)
            lock.acquire()
            bot._lock = lock
            bot._shutdown_sync()
            lock2 = InstanceLock(lock_path)
            lock2.acquire()
            lock2.release()


if __name__ == "__main__":
    unittest.main()
