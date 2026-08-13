#!/usr/bin/env python3
"""
DerivativeAutoBot — live-ready DNSE derivative auto-trader.

Integrates: config/registry, market gates, position risk, OMS, reconcile,
remote kill, paper/live/smoke, alerts/metrics, multi-symbol + execution pipeline.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from dnse_auto_bot.engine.alerts import AlertBus
from dnse_auto_bot.engine.affordability import AffordabilityTracker, evaluate_affordability
from dnse_auto_bot.engine.circuit_breaker import CircuitBreaker
from dnse_auto_bot.engine.config import BotConfig, EngineConfig, SymbolSpec, load_config
from dnse_auto_bot.engine.execution import ExecutionPipeline, OrderIntent
from dnse_auto_bot.engine.market_gates import MarketGateConfig, evaluate_market_gates
from dnse_auto_bot.engine.metrics import LiveMetrics
from dnse_auto_bot.engine.ohlc_buffer import OhlcBufferStore
from dnse_auto_bot.engine.oms import OrderManagementSystem
from dnse_auto_bot.engine.paper_broker import PaperBroker
from dnse_auto_bot.engine.position_risk import PositionBracket, PositionRiskConfig, PositionRiskEngine
from dnse_auto_bot.engine.registry import create as create_strategy
from dnse_auto_bot.engine.session_watch import SessionStatus, SessionWatchConfig, SessionWatcher
from dnse_auto_bot.engine.token_manager import TokenManager
from dnse_auto_bot.engine.eval_cycle import EvalCycleMixin
from dnse_auto_bot.engine.live_executor import LiveExecutorMixin
from dnse_auto_bot.engine.runtime_loops import RuntimeLoopsMixin
from dnse_auto_bot.risk import PortfolioRiskConfig, PortfolioRiskManager
from dnse_auto_bot.runtime_helpers import (
    BotStateStore,
    EventLogger,
    HealthWriter,
    InstanceLock,
    TradeJournal,
)
from dnse_auto_bot.sdk.trading import (
    DNSEAPIError,
    DerivativeTrading,
    OrderRiskConfig,
    OrderValidationError,
)
from dnse_auto_bot.strategy import (
    ACTION_BUY,
    ACTION_SELL,
    Strategy,
    StrategyContext,
    TradeSignal,
)

logger = logging.getLogger(__name__)
PKG_ROOT = Path(__file__).resolve().parents[1]


class DerivativeAutoBot(EvalCycleMixin, LiveExecutorMixin, RuntimeLoopsMixin):
    """Derivative auto-trader facade — loops/exec live in mixins."""

    def __init__(
        self,
        config: Optional[Union[EngineConfig, Dict[str, Any], str, Path]] = None,
        strategy: Optional[Strategy] = None,
        portfolio_risk: Optional[PortfolioRiskConfig] = None,
        trader: Optional[DerivativeTrading] = None,
    ):
        self.config = self._normalize_config(config)
        self._strategies: Dict[str, Strategy] = {}
        if strategy is not None:
            self.strategy = strategy
            self._strategies["__default__"] = strategy
        else:
            self.strategy = create_strategy(
                self.config.strategy.name,
                self.config.strategy.params,
            )
            self._strategies["__default__"] = self.strategy

        overrides = dict(self.config.risk_overrides or {})
        if self.config.closed_bar_only is not None:
            overrides["closed_bar_only"] = self.config.closed_bar_only
        self._unknown_risk_keys: List[str] = []
        if portfolio_risk is not None:
            self.portfolio_cfg = portfolio_risk
        else:
            from dnse_auto_bot.engine.risk_api import validate_risk_overrides

            clean, unknown = validate_risk_overrides(
                overrides,
                strict=bool(getattr(self.config, "strict_config", False)),
            )
            self._unknown_risk_keys = list(unknown)
            self.portfolio_cfg = PortfolioRiskConfig.from_profile(
                self.config.risk_profile, **clean
            )
        self.portfolio = PortfolioRiskManager(self.portfolio_cfg)

        self.trader = trader or DerivativeTrading(
            default_symbol=self.config.symbol,
            risk=OrderRiskConfig(
                max_quantity=self.portfolio_cfg.max_quantity_per_order,
                default_quantity=self.portfolio_cfg.default_quantity,
                require_affordable=self.portfolio_cfg.require_affordable,
                allow_qmax_warning=not self.portfolio_cfg.require_affordable,
                min_remain_secure=self.portfolio_cfg.min_remain_secure,
            ),
        )

        runtime = Path(self.config.runtime_dir)
        runtime.mkdir(parents=True, exist_ok=True)
        self.runtime = runtime
        self.events = EventLogger(runtime / "events.jsonl")
        self.journal = TradeJournal(runtime / "journal.csv")
        self.state_store = BotStateStore(runtime / "state.json")
        self.health = HealthWriter(runtime / "health.json")
        self.alerts = AlertBus(self.config.alerts)
        self.metrics = LiveMetrics()
        self.tokens = TokenManager(
            self.trader,
            obtain_on_start=self.config.obtain_token,
            on_alert=lambda event, **kw: self.alerts.emit(event, **kw),
        )
        self.paper = PaperBroker(
            slippage_ticks=self.config.paper_slippage_ticks,
            fee_points=self.config.paper_fee_points,
            qmax=self.config.paper_qmax,
        )
        self.position_risk = PositionRiskEngine(
            PositionRiskConfig(
                max_loss_per_trade_points=self.portfolio_cfg.max_loss_per_trade_points,
                max_hold_seconds=self.portfolio_cfg.max_hold_seconds,
                trailing_stop_points=self.portfolio_cfg.trailing_stop_points,
                point_value_vnd=self.config.point_value_vnd or self.portfolio_cfg.point_value_vnd,
                use_position_pnl_for_kill=self.portfolio_cfg.use_position_pnl_for_kill,
                daily_realized_loss_limit_vnd=self.portfolio_cfg.daily_realized_loss_limit_vnd,
            )
        )
        if self.state_store.state.position_risk:
            self.position_risk.load(self.state_store.state.position_risk)

        self.oms = OrderManagementSystem(
            runtime / "oms_intents.jsonl",
            active_path=runtime / "oms_active.json",
            min_place_interval_sec=self.config.min_place_interval_sec,
            max_places_per_hour=self.config.max_places_per_hour,
        )
        self.gate_cfg = MarketGateConfig(
            require_session=self.config.require_session,
            require_tradable=self.config.require_tradable,
            max_quote_age_ms=self.config.max_quote_age_ms,
            symbol_allowlist=self.config.symbol_allowlist or None,
        )
        self.session_watcher = SessionWatcher(
            fetch_session=lambda: self.trader.get_session(
                board_id=self.config.session_board_id,
                product_group=self.config.session_product_group,
                raise_on_error=False,
            ),
            fetch_working_dates=lambda: self.trader.get_working_dates(raise_on_error=False),
            config=SessionWatchConfig(
                enabled=bool(self.config.wait_for_session),
                product_group=self.config.session_product_group,
                board_id=self.config.session_board_id,
                include_night_session=bool(self.config.include_night_session),
                poll_open_sec=float(self.config.session_poll_open_sec),
                poll_closed_sec=float(self.config.session_poll_closed_sec),
                poll_weekend_sec=float(self.config.session_poll_weekend_sec),
                poll_lunch_sec=float(self.config.session_poll_lunch_sec),
            ),
        )
        self._session_status: SessionStatus = self.session_watcher.last
        self._market_open = True
        self.ohlc_store = OhlcBufferStore(
            default_lookback_days=int(self.config.lookback_days),
            persist_dir=(runtime / "ohlc") if bool(getattr(self.config, "ohlc_persist", True)) else None,
        )
        self._pipeline: Optional[ExecutionPipeline] = None
        self._lock: Optional[InstanceLock] = None
        self._stop_flag = False
        self._bar_times: Dict[str, Optional[int]] = {}
        self._bar_close_event = asyncio.Event() if hasattr(asyncio, "Event") else None
        self._pending_eval = False
        self.reconcile_breaker = CircuitBreaker(
            threshold=int(self.config.reconcile_fail_threshold),
            cooldown_sec=float(self.config.reconcile_pause_sec),
        )
        self._trading_paused = False
        self._runtime_lock = threading.RLock()
        self._session_ready = True
        self._last_restore: Dict[str, Any] = {}
        self._pending_switch: Optional[Dict[str, Any]] = None
        self._strategy_name = str(self.config.strategy.name)
        self._telegram_offset = 0
        self.affordability = AffordabilityTracker(
            min_interval_sec=float(self.config.affordability_check_sec)
        )
        self.report: Dict[str, Any] = {
            "started_at": _now(),
            "config": self.config.to_dict(),
            "strategy": getattr(self.strategy, "name", type(self.strategy).__name__),
            "portfolio_risk": self.portfolio_cfg.to_dict(),
            "unknown_risk_keys": list(self._unknown_risk_keys),
            "loops": [],
            "session_wait": {"enabled": bool(self.config.wait_for_session)},
            "ohlc_ws_buffer": bool(self.config.ohlc_ws_buffer),
        }

    @staticmethod
    def _normalize_config(
        config: Optional[Union[EngineConfig, Dict[str, Any], str, Path]],
    ) -> EngineConfig:
        if config is None:
            return load_config()
        if isinstance(config, EngineConfig):
            return config
        if isinstance(config, (str, Path)):
            return load_config(config)
        if isinstance(config, dict):
            return EngineConfig.from_dict(config)
        raise TypeError(f"Unsupported config type: {type(config)}")

    def strategy_for(self, spec: SymbolSpec) -> Strategy:
        key = spec.strategy or "__default__"
        if key in self._strategies and key != "__default__":
            return self._strategies[key]
        if spec.strategy:
            params = {**self.config.strategy.params, **(spec.strategy_params or {})}
            strat = create_strategy(spec.strategy, params)
            self._strategies[key] = strat
            return strat
        return self._strategies["__default__"]

    def run(self) -> Dict[str, Any]:
        self._setup_sync()
        try:
            for i in range(max(1, self.config.max_loops)):
                if self._stop_flag or self._remote_kill_active():
                    break
                loop_report = self._run_once(i)
                self.report["loops"].append(loop_report)
                self.metrics.mark_loop()
                self._write_health(loop_idx=i)
                if i + 1 < self.config.max_loops:
                    time.sleep(self.config.poll_seconds)
            self.report["finished_at"] = _now()
            self.report["metrics"] = self.metrics.snapshot()
            self._write_results()
            self._print_summary()
        finally:
            self._shutdown_sync()
        return self.report

    async def run_forever(self) -> Dict[str, Any]:
        self._setup_sync()
        self._install_signal_handlers()
        self.events.emit(
            "run_forever_start",
            mode=self.config.mode,
            symbols=[s.symbol for s in self.config.enabled_symbols()],
        )
        self.alerts.emit("bot_started", level="info", mode=self.config.mode)
        tasks: List[asyncio.Task] = []
        self._pipeline = ExecutionPipeline(
            self._execute_intent_async,
            workers=self.config.execution_workers,
            on_result=self._on_exec_result,
        )
        try:
            await self._pipeline.start()
            # Initial session probe before spinning eval (soft; never blocks forever).
            try:
                self._apply_session_status(
                    await asyncio.to_thread(self.session_watcher.poll, force_api=True)
                )
            except Exception as exc:
                self.events.emit("session_watch_init_error", error=str(exc))
            if self.config.enable_websocket and self.config.mode in {"live", "smoke", "paper"}:
                if self._market_open or not self.config.wait_for_session:
                    await self._ws_start()
                tasks.append(asyncio.create_task(self._ws_watchdog_loop(), name="ws_watchdog"))
            tasks.append(asyncio.create_task(self._session_watch_loop(), name="session_watch"))
            tasks.append(asyncio.create_task(self._eval_loop(), name="eval_loop"))
            tasks.append(asyncio.create_task(self._reconcile_loop(), name="reconcile_loop"))
            tasks.append(asyncio.create_task(self._heartbeat_loop(), name="heartbeat_loop"))
            tasks.append(asyncio.create_task(self._token_refresh_loop(), name="token_loop"))
            if self.alerts.commands_enabled and self.alerts.telegram_token and self.alerts.telegram_chat:
                tasks.append(asyncio.create_task(self._telegram_command_loop(), name="telegram_cmd"))
            await self._wait_stop(tasks)
        finally:
            self._stop_flag = True
            if self._pipeline:
                try:
                    await self._pipeline.drain(timeout=5.0)
                except Exception as exc:
                    self.events.emit("pipeline_drain_error", error=str(exc))
                    try:
                        await self._pipeline.stop()
                    except Exception:
                        pass
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._ws_stop()
            self.report["finished_at"] = _now()
            self.report["metrics"] = self.metrics.snapshot()
            try:
                self._write_results()
            except Exception:
                pass
            self.alerts.emit("bot_stopped", level="critical", **self.metrics.snapshot())
            self.events.emit("run_forever_stop")
            self._shutdown_sync()
        return self.report

    def request_stop(self) -> None:
        self._stop_flag = True
        self.events.emit("stop_requested")

    def restore_session(self) -> Dict[str, Any]:
        """Load local state, resume OMS vs exchange, freeze eval until the book is mapped."""
        out: Dict[str, Any] = {}
        try:
            rec = self.reconcile_exchange(startup=True)
            out["reconcile"] = {
                k: rec.get(k)
                for k in (
                    "startup",
                    "error",
                    "n_positions",
                    "n_orders",
                    "oms_resume",
                    "cancelled_orphans",
                    "trading_paused",
                )
                if k in rec or k == "error"
            }
            rec_error = bool(rec.get("error"))
            circuit_open = bool(self.reconcile_breaker.trading_paused)
            self._session_ready = (not rec_error) and (not circuit_open)
            out["session_ready"] = self._session_ready
            out["circuit_open"] = circuit_open
            if rec_error:
                out["error"] = rec.get("error")
        except Exception as exc:
            self._session_ready = False
            out["error"] = str(exc)
            out["session_ready"] = False
        if getattr(self.config, "ohlc_persist", True):
            try:
                loaded = self.ohlc_store.load_all(self.config.enabled_symbols())
                out["ohlc_loaded"] = loaded
                if loaded:
                    self.events.emit("ohlc_persist_loaded", n=loaded)
            except Exception as exc:
                out["ohlc_load_error"] = str(exc)
        self._last_restore = dict(out)
        self.events.emit(
            "restore_session",
            session_ready=self._session_ready,
            error=out.get("error"),
            circuit_open=out.get("circuit_open"),
        )
        return out

    def switch_strategy(self, name: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        from dnse_auto_bot.engine.strategy_switch import switch_strategy as _switch

        result = _switch(self, name, params)
        self._write_health()
        return result.to_dict()

    def handle_telegram_command(self, text: str, chat_id: Any = None) -> str:
        expected = str(self.alerts.telegram_chat or "")
        if expected and chat_id is not None and str(chat_id) != expected:
            return ""
        parts = str(text or "").strip().split()
        if not parts:
            return ""
        cmd = parts[0].lower().lstrip("/")
        if cmd == "status":
            snap = {
                "mode": self.config.mode,
                "strategy": getattr(self, "_strategy_name", None)
                or getattr(self.strategy, "name", type(self.strategy).__name__),
                "session_ready": bool(getattr(self, "_session_ready", True)),
                "entries_paused": self.portfolio.entries_paused,
                "trading_paused": bool(self._trading_paused or self.reconcile_breaker.trading_paused),
                "oms_open": (self.oms.stats() or {}).get("open"),
            }
            return json.dumps(snap, ensure_ascii=False, default=str)
        if cmd == "kill":
            (self.runtime / "KILL").write_text("1", encoding="utf-8")
            self._apply_remote_kill()
            self.request_stop()
            return "kill_ok"
        if cmd == "pause":
            self.portfolio.pause("telegram")
            self._persist_risk_state()
            return "paused"
        if cmd == "switch":
            if len(parts) < 2:
                return "usage: /switch name"
            name = parts[1]
            out = self.switch_strategy(name)
            return json.dumps(out, ensure_ascii=False)
        return "unknown_command"

    def _remote_kill_active(self) -> bool:
        if os.getenv("BOT_KILL", "").strip().lower() in {"1", "true", "yes"}:
            return True
        return (self.runtime / "KILL").exists()

    def _apply_remote_kill(self) -> bool:
        if not self._remote_kill_active():
            return False
        reason = "remote_kill"
        self.portfolio.pause(reason)
        self.events.emit("remote_kill")
        self.alerts.emit("remote_kill", level="critical")
        if self.config.flatten_on_kill:
            self._flatten_all(reason=reason)
        return True

    def _setup_sync(self) -> None:
        if self.config.use_instance_lock:
            self._lock = InstanceLock(self.runtime / "bot.lock")
            self._lock.acquire()
        self.strategy.on_start()
        for s in self._strategies.values():
            try:
                s.on_start()
            except Exception:
                pass
        instruments = self.trader.list_instruments(enrich_quotes=False)
        self.report["instruments"] = [
            {"symbol_type": r.get("symbolType"), "contract": r.get("symbol"), "name": r.get("name")}
            for r in instruments
        ]
        resolved_map = {}
        for spec in self.config.enabled_symbols():
            resolved = self.trader.resolve(spec.symbol)
            resolved_map[spec.symbol] = resolved.to_dict()
        self.report["resolved"] = resolved_map

        st = self.state_store.state
        self.portfolio.entries_paused = st.entries_paused
        self.portfolio.pause_reason = st.pause_reason
        self.portfolio.day_key = st.day_key or self.portfolio.day_key
        self.portfolio.day_start_secure = st.day_start_secure
        self.portfolio.peak_secure = st.peak_secure

        if self.config.mode in {"live", "smoke"} and self.config.obtain_token:
            # Only path: send_email_otp → IMAP OTP → trading token
            self.tokens.ensure()
            self.report["token_ok"] = True
            self.report["token_flow"] = "email_otp"

        bal = self.trader.get_balances()
        self.portfolio.reset_day_if_needed(bal["remain_secure"])
        self.paper.cash_secure = float(bal.get("remain_secure") or 0)
        restore = self.restore_session()
        self._persist_risk_state()
        self.events.emit(
            "setup_ok",
            remain_secure=bal["remain_secure"],
            session_ready=self._session_ready,
            config_hash=self.config.config_hash(),
            restore=restore.get("session_ready"),
        )
        self._apply_remote_kill()

    def _shutdown_sync(self) -> None:
        try:
            self.strategy.on_stop()
        except Exception as exc:
            self.events.emit("strategy_on_stop_error", error=str(exc))
        self._persist_risk_state()
        self.state_store.save()
        try:
            self.ohlc_store.save_all(force=True)
        except Exception as exc:
            self.events.emit("ohlc_persist_save_error", error=str(exc))
        self.metrics.write_prometheus(self.runtime / "metrics.prom")
        self.events.close()
        if self._lock:
            self._lock.release()

    def _install_signal_handlers(self) -> None:
        def _handler(signum, frame):
            self.request_stop()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handler)
            except Exception:
                pass

    def _persist_risk_state(self) -> None:
        st = self.state_store.state
        st.entries_paused = self.portfolio.entries_paused
        st.pause_reason = self.portfolio.pause_reason
        st.day_key = self.portfolio.day_key
        st.day_start_secure = self.portfolio.day_start_secure
        st.peak_secure = self.portfolio.peak_secure
        st.position_risk = self.position_risk.dump()
        self.state_store.save()

    def _write_health(self, loop_idx: Optional[int] = None) -> None:
        ws = self.trader.client.ws
        self.health.write(
            {
                "mode": self.config.mode,
                "symbols": [s.symbol for s in self.config.enabled_symbols()],
                "symbol": self.config.symbol,
                "strategy": getattr(self, "_strategy_name", None)
                or getattr(self.strategy, "name", type(self.strategy).__name__),
                "risk_profile": self.portfolio_cfg.profile.value,
                "entries_paused": self.portfolio.entries_paused,
                "pause_reason": self.portfolio.pause_reason,
                "loop_idx": loop_idx,
                "reconnect_count": self.state_store.state.reconnect_count,
                "ws_connected": bool(ws and getattr(ws, "is_connected", False)),
                "ws_healthy": bool(ws and getattr(ws, "is_healthy", False)),
                "last_bar_time": self.state_store.state.last_bar_time,
                "bar_times": self._bar_times,
                "metrics": self.metrics.snapshot(),
                "token": self.tokens.snapshot(),
                "oms": self.oms.stats(),
                "position_risk": self.position_risk.dump(),
                "paper": self.paper.snapshot() if self.config.mode == "paper" else {},
                "remote_kill": self._remote_kill_active(),
                "exec": self._pipeline.stats() if self._pipeline else {},
                "market_open": self._market_open,
                "session": self._session_status.to_dict() if self._session_status else {},
                "trading_paused": self._trading_paused or self.reconcile_breaker.trading_paused,
                "circuit": self.reconcile_breaker.snapshot(),
                "affordability": self.affordability.snapshot(),
                "session_ready": bool(getattr(self, "_session_ready", True)),
                "config_hash": self.config.config_hash(),
                "restore": getattr(self, "_last_restore", {}) or {},
                "heartbeat_seconds": float(self.config.heartbeat_seconds),
                "ohlc": self.ohlc_store.snapshot(),
            }
        )

    def _write_results(self) -> None:
        path = Path(self.config.results_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.report, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        self.events.emit("results_written", path=str(path))

    def _print_summary(self) -> None:
        print("\n========== DERIVATIVE AUTO BOT SUMMARY ==========")
        print(f"Strategy : {self.report.get('strategy')}")
        print(f"Risk     : {self.portfolio_cfg.profile.value}")
        print(f"Symbols  : {[s.symbol for s in self.config.enabled_symbols()]}")
        print(f"Mode     : {self.config.mode}")
        print(f"Loops    : {len(self.report.get('loops') or [])}")
        m = self.metrics.snapshot()
        print(
            f"Metrics  : signals={m.get('signals')} places={m.get('places')} "
            f"rejects={m.get('rejects')} gates={m.get('gate_blocks')} errors={m.get('errors')}"
        )
        print(f"OMS      : {self.oms.stats()}")
        if self.config.mode == "paper":
            print(f"Paper    : {self.paper.snapshot()}")
        print(f"Results  : {self.config.results_path}")
        print("=================================================\n")



def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


__all__ = ["DerivativeAutoBot", "BotConfig", "EngineConfig", "load_config"]
