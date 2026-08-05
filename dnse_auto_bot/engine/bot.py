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
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from dnse_auto_bot.engine.alerts import AlertBus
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


class DerivativeAutoBot:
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
        if portfolio_risk is not None:
            self.portfolio_cfg = portfolio_risk
        else:
            self.portfolio_cfg = PortfolioRiskConfig.from_profile(
                self.config.risk_profile, **overrides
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
        self.tokens = TokenManager(self.trader, obtain_on_start=self.config.obtain_token)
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
        self.ohlc_store = OhlcBufferStore(default_lookback_days=int(self.config.lookback_days))
        self._pipeline: Optional[ExecutionPipeline] = None
        self._lock: Optional[InstanceLock] = None
        self._stop_flag = False
        self._bar_times: Dict[str, Optional[int]] = {}
        self._bar_close_event = asyncio.Event() if hasattr(asyncio, "Event") else None
        self._pending_eval = False
        self.report: Dict[str, Any] = {
            "started_at": _now(),
            "config": self.config.to_dict(),
            "strategy": getattr(self.strategy, "name", type(self.strategy).__name__),
            "portfolio_risk": self.portfolio_cfg.to_dict(),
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

    def _register_ohlc_aliases(self, symbol: str, resolution: str) -> None:
        try:
            resolved = self.trader.resolve(symbol)
        except Exception:
            self.ohlc_store.register_alias(symbol, symbol, resolution)
            return
        self.ohlc_store.register_alias(symbol, symbol, resolution)
        self.ohlc_store.register_alias(resolved.trading, symbol, resolution)
        self.ohlc_store.register_alias(resolved.contract, symbol, resolution)
        self.ohlc_store.register_alias(resolved.ohlc_symbol, symbol, resolution)

    def _seed_ohlc_series(self, symbol: str, resolution: str, *, force: bool = False) -> Dict[str, Any]:
        """REST seed into buffer. Always returns OHLC dict."""
        self._register_ohlc_aliases(symbol, resolution)
        ser = self.ohlc_store.get_or_create(
            symbol,
            resolution,
            lookback_days=int(self.config.lookback_days),
        )
        if ser.is_ready and not force and not ser.stale:
            return ser.to_dict()
        ohlc = self.trader.get_ohlc(
            symbol,
            resolution=resolution,
            lookback_days=int(self.config.lookback_days),
        )
        ser.seed_from_rest(ohlc)
        return ser.to_dict()

    def _reconcile_ohlc_series(self, symbol: str, resolution: str) -> None:
        ser = self.ohlc_store.get(symbol, resolution)
        if ser is None:
            return
        try:
            last_t = ser.last_bar_time
            from_ts = int(last_t - 3600) if last_t else None
            ohlc = self.trader.get_ohlc(
                symbol,
                resolution=resolution,
                lookback_days=int(self.config.lookback_days),
                from_ts=from_ts,
            )
            ser.merge_rest_tail(ohlc)
        except Exception as exc:
            self.events.emit("ohlc_reconcile_error", symbol=symbol, error=str(exc))

    def _get_ohlc_for_eval(self, symbol: str, resolution: str) -> Dict[str, Any]:
        """
        OHLC for strategy eval.

        - ohlc_ws_buffer off → REST every call (legacy).
        - on + ready → buffer; periodic soft REST reconcile.
        - on + not ready/stale → REST seed then buffer.
        """
        if not self.config.ohlc_ws_buffer:
            return self.trader.get_ohlc(
                symbol,
                resolution=resolution,
                lookback_days=int(self.config.lookback_days),
            )
        self._register_ohlc_aliases(symbol, resolution)
        ser = self.ohlc_store.get_or_create(
            symbol,
            resolution,
            lookback_days=int(self.config.lookback_days),
        )
        if not ser.is_ready or ser.stale:
            try:
                return self._seed_ohlc_series(symbol, resolution, force=True)
            except Exception as exc:
                self.events.emit("ohlc_seed_error", symbol=symbol, error=str(exc))
                # Fallback raw REST without marking ready
                return self.trader.get_ohlc(
                    symbol,
                    resolution=resolution,
                    lookback_days=int(self.config.lookback_days),
                )
        if ser.needs_reconcile(interval_sec=float(self.config.ohlc_rest_reconcile_sec)):
            self._reconcile_ohlc_series(symbol, resolution)
        return ser.to_dict()

    def _on_ws_ohlc(self, payload=None, **kwargs) -> None:
        if not self.config.ohlc_ws_buffer:
            return
        try:
            self.ohlc_store.apply_ws_ohlc(payload if payload is not None else kwargs, closed=False)
        except Exception as exc:
            self.events.emit("ohlc_ws_upsert_error", error=str(exc))

    def _on_ws_ohlc_closed(self, payload=None, **kwargs) -> None:
        try:
            if self.config.ohlc_ws_buffer:
                self.ohlc_store.apply_ws_ohlc(
                    payload if payload is not None else kwargs, closed=True
                )
        except Exception as exc:
            self.events.emit("ohlc_ws_closed_error", error=str(exc))
        self._pending_eval = True
        if self._bar_close_event is not None:
            self._bar_close_event.set()
        self.events.emit("bar_close", payload=payload or kwargs)

    # ------------------------------------------------------------------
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
            await self._wait_stop(tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._pipeline:
                await self._pipeline.stop()
            await self._ws_stop()
            self.report["finished_at"] = _now()
            self.report["metrics"] = self.metrics.snapshot()
            try:
                self._write_results()
            except Exception:
                pass
            self.alerts.emit("bot_stopped", level="info", **self.metrics.snapshot())
            self.events.emit("run_forever_stop")
            self._shutdown_sync()
        return self.report

    def request_stop(self) -> None:
        self._stop_flag = True
        self.events.emit("stop_requested")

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

    def _flatten_all(self, reason: str = "") -> None:
        if self.config.mode == "paper":
            for sym in list(self.paper.positions.keys()):
                px = self.trader.get_last_price(sym) or 0.0
                self.paper.close(sym, price=float(px or 0), reason=reason)
                self.position_risk.clear(sym, exit_price=float(px or 0))
        else:
            try:
                self.trader.flatten()
            except Exception as exc:
                self.events.emit("flatten_error", error=str(exc))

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
        self.reconcile_exchange(startup=True)
        self._persist_risk_state()
        self.events.emit("setup_ok", remain_secure=bal["remain_secure"])
        self._apply_remote_kill()

    def _shutdown_sync(self) -> None:
        try:
            self.strategy.on_stop()
        except Exception as exc:
            self.events.emit("strategy_on_stop_error", error=str(exc))
        self._persist_risk_state()
        self.state_store.save()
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

    async def _wait_stop(self, tasks: List[asyncio.Task]) -> None:
        """Keep forever loops alive: restart crashed tasks instead of killing the bot."""
        factories = {
            "session_watch": self._session_watch_loop,
            "eval_loop": self._eval_loop,
            "reconcile_loop": self._reconcile_loop,
            "heartbeat_loop": self._heartbeat_loop,
            "token_loop": self._token_refresh_loop,
            "ws_watchdog": self._ws_watchdog_loop,
        }
        running = {t.get_name(): t for t in tasks}
        while not self._stop_flag:
            await asyncio.sleep(1.0)
            for name, task in list(running.items()):
                if not task.done():
                    continue
                exc = None
                try:
                    exc = task.exception() if not task.cancelled() else None
                except asyncio.CancelledError:
                    exc = None
                if self._stop_flag:
                    break
                self.events.emit(
                    "task_crashed",
                    task=name,
                    error=str(exc) if exc else "finished",
                )
                self.metrics.mark_error(f"task_crashed:{name}")
                self.alerts.emit(
                    "task_crashed",
                    level="error",
                    task=name,
                    error=str(exc) if exc else "finished",
                )
                factory = factories.get(name)
                if factory is None:
                    self.request_stop()
                    break
                # Soft restart after short pause — months of uptime require this.
                await asyncio.sleep(2.0)
                if self._stop_flag:
                    break
                newt = asyncio.create_task(factory(), name=name)
                running[name] = newt
                tasks.append(newt)
                self.events.emit("task_restarted", task=name)

    def _apply_session_status(self, status: SessionStatus) -> None:
        prev_open = self._market_open
        self._session_status = status
        self._market_open = bool(status.is_open) if self.config.wait_for_session else True
        self.report["session_wait"] = {
            "enabled": bool(self.config.wait_for_session),
            **status.to_dict(),
            "market_open": self._market_open,
        }
        if not self.config.wait_for_session:
            self.session_watcher.consume_transition()
            return
        transition = self.session_watcher.consume_transition()
        became_closed = (transition == "closed") or (prev_open and not self._market_open)
        became_open = (transition == "opened") or ((not prev_open) and self._market_open)
        if became_closed and not self._market_open:
            self.events.emit("session_wait_start", **status.to_dict())
            self.alerts.emit(
                "session_wait_start",
                level="info",
                phase=status.phase,
                reason=status.reason,
            )
        elif became_open and self._market_open:
            self.events.emit("session_resumed", **status.to_dict())
            self.alerts.emit(
                "session_resumed",
                level="info",
                phase=status.phase,
                reason=status.reason,
            )

    async def _session_watch_loop(self) -> None:
        while not self._stop_flag:
            sleep_for = float(self.config.session_poll_closed_sec)
            try:
                status = await asyncio.to_thread(self.session_watcher.poll)
                was_open = self._market_open
                self._apply_session_status(status)
                sleep_for = float(status.next_poll_seconds or sleep_for)
                if (
                    self._market_open
                    and not was_open
                    and self.config.enable_websocket
                    and self.config.mode in {"live", "smoke", "paper"}
                ):
                    try:
                        await self._ws_start()
                    except Exception as exc:
                        self.events.emit("session_resume_ws_error", error=str(exc))
                if (
                    self.config.wait_for_session
                    and not self._market_open
                    and status.phase in {"weekend", "holiday", "closed"}
                ):
                    ws = self.trader.client.ws
                    if ws and getattr(ws, "is_connected", False):
                        try:
                            await self._ws_stop()
                            self.events.emit("ws_paused_outside_session", phase=status.phase)
                        except Exception:
                            pass
            except Exception as exc:
                self.events.emit("session_watch_error", error=str(exc))
                logger.exception("session_watch_loop error")
                sleep_for = max(sleep_for, 120.0)

            # Slice sleep so clock can open within ~30–60s of session start,
            # without hammering the trading-session API (skip_api=True).
            deadline = time.monotonic() + max(5.0, sleep_for)
            while not self._stop_flag and time.monotonic() < deadline:
                slice_s = 30.0 if self._market_open else 60.0
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(slice_s, remaining))
                if self._stop_flag:
                    break
                if self.config.wait_for_session and not self._market_open:
                    try:
                        light = await asyncio.to_thread(
                            self.session_watcher.poll, force_api=False, skip_api=True
                        )
                        was_open = self._market_open
                        self._apply_session_status(light)
                        if self._market_open and not was_open:
                            break
                    except Exception:
                        pass

    def _session_sleep_seconds(self) -> float:
        st = self._session_status
        if st and st.next_poll_seconds:
            return max(5.0, float(st.next_poll_seconds))
        return max(30.0, float(self.config.session_poll_closed_sec))

    def reconcile_exchange(self, *, startup: bool = False) -> Dict[str, Any]:
        out: Dict[str, Any] = {"startup": startup}
        try:
            positions = self.trader.get_positions(raise_on_error=False)
            orders = self.trader.get_orders(raise_on_error=False)
            out["n_positions"] = len(positions)
            out["n_orders"] = len(orders)
            out["oms"] = self.oms.stats()
            # Sync brackets for live positions missing local bracket
            for p in positions:
                sym = str(p.get("symbol") or "")
                try:
                    trading = self.trader.trading_of(sym) if sym else ""
                except Exception:
                    trading = sym
                key = trading or sym
                side = str(p.get("side") or p.get("positionSide") or "LONG").upper()
                qty = abs(int(float(p.get("quantity") or p.get("openQuantity") or 0)))
                px = float(p.get("averagePrice") or p.get("costPrice") or p.get("price") or 0)
                if qty > 0 and px > 0 and key and key not in self.position_risk.brackets:
                    side_u = "LONG" if ("LONG" in side or float(p.get("quantity") or 0) > 0) else "SHORT"
                    self.position_risk.brackets[key] = PositionBracket(
                        symbol=key,
                        side=side_u,
                        quantity=qty,
                        entry_price=px,
                        max_loss_points=self.portfolio_cfg.max_loss_per_trade_points,
                        max_hold_seconds=self.portfolio_cfg.max_hold_seconds,
                        trailing_stop_points=self.portfolio_cfg.trailing_stop_points,
                    )
            # Retry exchange TP/SL until GET verify succeeds
            if self.config.use_exchange_tp_sl and self.config.mode in {"live", "smoke"}:
                retries = []
                for p in positions:
                    pid = p.get("id")
                    if pid is None:
                        continue
                    sym = str(p.get("symbol") or "")
                    try:
                        trading = self.trader.trading_of(sym) if sym else ""
                    except Exception:
                        trading = sym
                    key = trading or sym
                    br = self.position_risk.brackets.get(key)
                    if not br or br.exchange_tp_sl:
                        continue
                    if br.stop_loss is None and br.take_profit is None:
                        continue
                    try:
                        if self.config.obtain_token:
                            self.tokens.ensure()
                        side_code = "NB" if br.side == "LONG" else "NS"
                        avg = float(
                            p.get("averagePrice")
                            or p.get("costPrice")
                            or p.get("price")
                            or br.entry_price
                            or 0
                        )
                        set_out = self.trader.set_tp_sl_position(
                            pid,
                            stop_loss=br.stop_loss,
                            take_profit=br.take_profit,
                            entry_price=avg if avg > 0 else br.entry_price,
                            side=side_code,
                            trailing_enabled=False,
                            verify=True,
                        )
                        if set_out.get("verified"):
                            self.position_risk.mark_exchange_tp_sl(key, True)
                            retries.append({"symbol": key, "position_id": pid, "ok": True})
                        else:
                            retries.append({"symbol": key, "position_id": pid, "ok": False, "out": set_out})
                    except Exception as exc:
                        retries.append({"symbol": key, "position_id": pid, "ok": False, "error": str(exc)})
                if retries:
                    out["exchange_tp_sl_retries"] = retries
                    self._persist_risk_state()
            if startup and self.config.reconcile_cancel_orphans and self.config.mode in {"live", "smoke"}:
                cancelled = []
                for o in orders:
                    st = str(o.get("orderStatus") or "")
                    if st in {"Pending", "New", "PartiallyFilled", "PendingNew"}:
                        oid = o.get("id") or o.get("orderId")
                        if oid:
                            try:
                                self.trader.cancel(oid)
                                cancelled.append(oid)
                            except Exception:
                                pass
                out["cancelled_orphans"] = cancelled
            self.events.emit("reconcile", **out)
        except Exception as exc:
            out["error"] = str(exc)
            self.events.emit("reconcile_error", error=str(exc))
        return out

    def _run_once(self, loop_idx: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {"loop": loop_idx, "ts": _now(), "symbols": {}}
        self.events.emit("loop_start", loop=loop_idx)
        if self._apply_remote_kill():
            out["remote_kill"] = True
            return out
        for spec in self.config.enabled_symbols():
            out["symbols"][spec.symbol] = self._evaluate_symbol(spec)
        primary = self.config.symbol
        if primary in out["symbols"]:
            primary_out = out["symbols"][primary]
            for k in ("signal", "execution", "snapshot", "ohlc_bars", "kill", "gate"):
                if k in primary_out:
                    out[k] = primary_out[k]
        self.events.emit("loop_end", loop=loop_idx)
        return out

    def _evaluate_symbol(self, spec: SymbolSpec) -> Dict[str, Any]:
        cfg = self.config
        symbol = spec.symbol
        out: Dict[str, Any] = {"symbol": symbol, "resolution": spec.resolution}
        snap = self.trader.snapshot(symbol)
        remain = int((snap.get("balances") or {}).get("remain_secure") or 0)
        positions = snap.get("positions") or []
        resolved = self.trader.resolve(symbol)
        sym_positions = [
            p
            for p in positions
            if str(p.get("symbol") or "").upper()
            in {resolved.contract.upper(), resolved.trading.upper(), symbol.upper()}
            or len(positions) == 1
        ]

        # Market gates
        tradable = True
        try:
            tradable = bool(self.trader.is_tradable(symbol))
        except Exception:
            tradable = True
        gate = evaluate_market_gates(
            symbol=symbol,
            session=snap.get("session"),
            is_tradable=tradable,
            quote=snap.get("quote"),
            cfg=self.gate_cfg,
        )
        out["gate"] = {"ok": gate.ok, "reason": gate.reason}
        if not gate.ok:
            self.metrics.mark_gate_block()
            self.events.emit("gate_block", symbol=symbol, reason=gate.reason)
            out["signal"] = TradeSignal.hold(gate.reason).to_dict()
            out["execution"] = {"skipped": True, "reason": gate.reason}
            return out

        marks = {symbol: float(snap["last_price"])} if snap.get("last_price") is not None else {}
        unreal_pts = self.position_risk.unrealized_points(marks)
        unreal_vnd = unreal_pts * self.position_risk.cfg.point_value_vnd
        kill = self.portfolio.check_kill(
            remain_secure=remain,
            open_positions=len(positions),
            unrealized_pnl_vnd=unreal_vnd,
            realized_pnl_vnd=self.position_risk.realized_pnl_vnd,
        )
        out["kill"] = {"ok": kill.ok, "reason": kill.reason}
        if not kill.ok:
            self.events.emit("kill_block", symbol=symbol, reason=kill.reason)
            self.alerts.emit("kill_block", level="warning", symbol=symbol, reason=kill.reason)
            self._persist_risk_state()
            if self.config.flatten_on_kill:
                self._flatten_all(reason=kill.reason)
                out["execution"] = {"flattened": True, "reason": kill.reason}
                return out

        # Position risk exit before new entries
        last_px = snap.get("last_price")
        risk_sig = self.position_risk.check(symbol, last_price=last_px)
        if risk_sig is not None:
            intent = OrderIntent(
                symbol=symbol,
                signal=risk_sig,
                price=last_px,
                quantity=self.portfolio.size_quantity(None),
                bar_time=None,
                resolution=spec.resolution,
                mode=cfg.mode,
                meta={"snap": snap, "kill_ok": kill.ok, "from_position_risk": True},
            )
            out["signal"] = risk_sig.to_dict()
            out["execution"] = self._dispatch_intent(intent)
            return out

        ohlc = self._get_ohlc_for_eval(symbol, spec.resolution)
        times = list(ohlc.get("t") or [])
        bar_time = int(times[-1]) if times else None
        closed_only = self.portfolio_cfg.closed_bar_only
        last_bar = self._bar_times.get(symbol)
        if last_bar is None and self.state_store.state.last_bar_time and len(cfg.enabled_symbols()) == 1:
            last_bar = self.state_store.state.last_bar_time
        if closed_only and bar_time is not None:
            if last_bar == bar_time and cfg.mode != "smoke":
                out["signal"] = TradeSignal.hold("waiting_new_bar", bar_time=bar_time).to_dict()
                out["execution"] = {"skipped": True, "reason": "closed_bar_gate"}
                return out

        n_bars = len(ohlc.get("c") or [])
        min_bars = max(cfg.min_strategy_bars, 0)
        strat = self.strategy_for(spec)
        ctx = StrategyContext(
            symbol=symbol,
            contract=resolved.contract,
            trading=resolved.trading,
            resolution=spec.resolution,
            ohlc=ohlc,
            last_price=snap.get("last_price"),
            quote=snap.get("quote"),
            trade=snap.get("trade"),
            positions=sym_positions or positions,
            orders=snap.get("orders") or [],
            balances=snap.get("balances"),
            session=snap.get("session"),
            bar_index=n_bars - 1,
            bar_time=bar_time,
        )
        if min_bars and n_bars < min_bars:
            signal = TradeSignal.hold("warmup")
        else:
            signal = strat.evaluate(ctx)
        if not isinstance(signal, TradeSignal):
            raise TypeError("Strategy.evaluate must return TradeSignal")
        self.metrics.mark_signal()
        out["ohlc_bars"] = n_bars
        out["ohlc_source"] = ohlc.get("source") or "rest"
        out["signal"] = signal.to_dict()
        out["snapshot"] = {
            "last_price": snap.get("last_price"),
            "quote": {k: (snap.get("quote") or {}).get(k) for k in ("bid", "ask")},
            "ppse": {
                "qmax_buy": (snap.get("ppse") or {}).get("qmax_buy"),
                "qmax_sell": (snap.get("ppse") or {}).get("qmax_sell"),
                "remain_secure": remain,
            },
            "n_positions": len(sym_positions or positions),
        }
        self.events.emit(
            "signal",
            symbol=symbol,
            action=signal.action,
            side=signal.side,
            reason=signal.reason,
            bar_time=bar_time,
        )

        qty = self.portfolio.size_quantity(signal.quantity)
        if spec.max_qty is not None:
            qty = min(qty, int(spec.max_qty))
        # Allocator weight → scale qty at least 1 when weight>0 and entry
        if signal.is_entry and spec.weight <= 0:
            out["execution"] = {"skipped": True, "reason": "allocator_weight_zero"}
            return out

        intent = OrderIntent(
            symbol=symbol,
            signal=signal,
            price=signal.price,
            quantity=qty,
            bar_time=bar_time,
            resolution=spec.resolution,
            mode=cfg.mode,
            meta={
                "snap": snap,
                "kill_ok": kill.ok,
                "max_loss_points": spec.max_loss_points,
            },
        )
        out["execution"] = self._dispatch_intent(intent)

        if bar_time is not None:
            self._bar_times[symbol] = bar_time
            if len(cfg.enabled_symbols()) == 1:
                self.state_store.state.last_bar_time = bar_time
                self.state_store.save()
        return out

    def _dispatch_intent(self, intent: OrderIntent) -> Dict[str, Any]:
        if self._pipeline is not None:
            try:
                self._pipeline.submit_nowait(intent)
                return {"queued": True}
            except Exception as exc:
                return {"skipped": True, "reason": f"queue_error:{exc}"}
        return self._execute_intent_sync(intent)

    def _execute_intent_sync(self, intent: OrderIntent) -> Dict[str, Any]:
        if intent.mode == "paper":
            return self._execute_paper(intent)
        if intent.mode == "smoke":
            return self._execute_smoke(intent)
        if not intent.meta.get("kill_ok", True):
            return {"skipped": True, "reason": "kill_switch"}
        return self._execute_live(intent)

    async def _execute_intent_async(self, intent: OrderIntent) -> Dict[str, Any]:
        return await asyncio.to_thread(self._execute_intent_sync, intent)

    def _on_exec_result(self, intent: OrderIntent, result: Dict[str, Any]) -> None:
        self.events.emit(
            "exec_result",
            symbol=intent.symbol,
            action=intent.signal.action,
            result={k: result.get(k) for k in ("skipped", "reason", "error", "mode", "oms_status")},
        )
        if result.get("error"):
            self.metrics.mark_error(str(result["error"]))
            self.alerts.emit("exec_error", level="error", symbol=intent.symbol, error=result["error"])

    def _signal_key(self, symbol: str, resolution: str, signal: TradeSignal, bar_time: Optional[int]) -> str:
        return f"{symbol}|{resolution}|{bar_time}|{signal.action}|{signal.side}"

    def _day_budget_ok(self, price: float, qty: int) -> Optional[str]:
        st = self.state_store.state
        day = time.strftime("%Y-%m-%d")
        if st.day_places_key != day:
            st.day_places_key = day
            st.places_today = 0
            st.notional_today = 0.0
        if self.config.max_places_per_hour > 0 and self.oms.max_places_per_hour:
            # oms also enforces hourly; daily place soft count:
            pass
        notional = float(price) * int(qty) * float(self.config.point_value_vnd)
        if self.config.max_notional_per_day > 0 and st.notional_today + notional > self.config.max_notional_per_day:
            return "max_notional_per_day"
        return None

    def _record_place_budget(self, price: float, qty: int) -> None:
        st = self.state_store.state
        day = time.strftime("%Y-%m-%d")
        if st.day_places_key != day:
            st.day_places_key = day
            st.places_today = 0
            st.notional_today = 0.0
        st.places_today += 1
        st.notional_today += float(price) * int(qty) * float(self.config.point_value_vnd)
        self.state_store.save()

    def _execute_paper(self, intent: OrderIntent) -> Dict[str, Any]:
        snap = intent.meta.get("snap") or {}
        price = intent.price or snap.get("last_price")
        quote = snap.get("quote") or {}
        if price is None:
            price = quote.get("ask") or quote.get("bid")
        if price is None:
            return {"mode": "paper", "skipped": True, "reason": "no_price"}
        self.paper.session_ok = True
        qty = intent.quantity or self.portfolio_cfg.default_quantity
        result = self.paper.execute(
            symbol=intent.symbol,
            signal=intent.signal,
            price=float(price),
            quantity=int(qty),
        )
        if not result.get("skipped"):
            self.journal.write(
                event="paper_fill",
                mode="paper",
                symbol=intent.symbol,
                side=intent.signal.side or "",
                action=intent.signal.action,
                qty=qty,
                price=price,
                reason=intent.signal.reason,
            )
            self.metrics.mark_place(rejected=False)
            if intent.signal.is_entry and intent.signal.side:
                self.position_risk.register_from_signal(
                    symbol=intent.symbol,
                    side=intent.signal.side,
                    quantity=int(qty),
                    entry_price=float(price),
                    signal=intent.signal,
                )
            if intent.signal.is_exit:
                self.position_risk.clear(intent.symbol, exit_price=float(price))
                self.metrics.mark_close()
            self._persist_risk_state()
        result["paper_snapshot"] = self.paper.snapshot()
        return result

    def _execute_live(self, intent: OrderIntent) -> Dict[str, Any]:
        signal = intent.signal
        symbol = intent.symbol
        snap = intent.meta.get("snap") or self.trader.snapshot(symbol)
        bar_time = intent.bar_time
        result: Dict[str, Any] = {"mode": "live", "action": signal.action, "side": signal.side}
        pos = self.trader.get_position(symbol)

        if signal.is_exit or (
            self.portfolio_cfg.flatten_on_opposite_signal
            and pos
            and signal.is_entry
            and self._is_opposite(signal, pos)
        ):
            if pos and pos.get("id") is not None:
                try:
                    closed = self.trader.close_position(pos["id"])
                    result["close"] = closed
                    self.metrics.mark_close()
                    last_px = snap.get("last_price")
                    self.position_risk.clear(symbol, exit_price=float(last_px) if last_px else None)
                    self.journal.write(
                        event="close",
                        mode="live",
                        symbol=symbol,
                        contract=self.trader.contract_of(symbol),
                        side=signal.side or "",
                        action=signal.action,
                        order_id=pos.get("id"),
                        reason=signal.reason,
                    )
                    self.alerts.emit("position_closed", level="info", symbol=symbol, reason=signal.reason)
                    self._persist_risk_state()
                except DNSEAPIError as exc:
                    if self.tokens.handle_api_error(exc):
                        self.tokens.refresh()
                        self.metrics.token_refreshes += 1
                        closed = self.trader.close_position(pos["id"])
                        result["close"] = closed
                        self.metrics.mark_close()
                    else:
                        result["close_error"] = str(exc)
                        self.metrics.mark_error(str(exc))
                return result
            result["skipped"] = True
            result["reason"] = "no_position_to_close"
            return result

        if not signal.is_entry or not signal.side:
            result["skipped"] = True
            result["reason"] = f"no_entry ({signal.action})"
            return result

        key = self._signal_key(symbol, intent.resolution, signal, bar_time)
        if bar_time is not None and self.state_store.was_executed(key):
            result["skipped"] = True
            result["reason"] = "duplicate_signal_key"
            return result

        qty = intent.quantity or self.portfolio.size_quantity(signal.quantity)
        quote = snap.get("quote") or {}
        pre = self.portfolio.check_pretrade(
            quantity=qty,
            last_price=snap.get("last_price"),
            signal_price=signal.price,
            bid=quote.get("bid"),
            ask=quote.get("ask"),
            has_symbol_position=bool(pos),
        )
        result["pretrade"] = {"ok": pre.ok, "reason": pre.reason, "quantity": qty}
        if not pre.ok:
            return {**result, "skipped": True, "reason": pre.reason}

        price = signal.price
        if price is None:
            price = (
                self.trader.passive_order_price(signal.side, symbol)
                if self.config.use_passive_price
                else self.trader.market_order_price(
                    signal.side, symbol, aggressive_ticks=self.config.aggressive_ticks
                )
            )
        result["price"] = price
        budget_block = self._day_budget_ok(float(price), int(qty))
        if budget_block:
            return {**result, "skipped": True, "reason": budget_block}

        afford = self.trader.can_afford(signal.side, qty, symbol, price)
        result["afford"] = afford
        if self.portfolio_cfg.require_affordable and not afford["ok"]:
            return {**result, "skipped": True, "reason": "insufficient_margin"}

        self.tokens.ensure()
        oms_intent = self.oms.create(
            symbol=symbol,
            side=signal.side,
            quantity=int(qty),
            price=float(price),
            mode="live",
            reason=signal.reason,
            chase_ticks=self.config.chase_ticks,
            timeout_sec=self.config.order_timeout_sec,
            meta={"order_type": signal.order_type or "LO"},
        )
        t0 = time.time()

        def _place(side, px, quantity, symbol=None, order_type="LO"):
            return self.trader.place(side, px, quantity, symbol=symbol, order_type=order_type)

        def _wait(oid, timeout=15.0):
            return self.trader.wait_order(oid, timeout=timeout)

        def _cancel(oid):
            return self.trader.cancel(oid)

        def _modify(oid, price=None, quantity=None):
            return self.trader.modify(oid, price=price, quantity=quantity)

        try:
            oms_result = self.oms.execute_live(
                oms_intent,
                place=_place,
                wait=_wait,
                cancel=_cancel,
                modify=_modify if self.config.chase_ticks else None,
            )
        except DNSEAPIError as exc:
            if self.tokens.handle_api_error(exc):
                self.tokens.refresh()
                self.metrics.token_refreshes += 1
                oms_result = self.oms.execute_live(
                    oms_intent, place=_place, wait=_wait, cancel=_cancel, modify=_modify
                )
            else:
                oms_result = {"error": str(exc), "intent": oms_intent.to_dict()}

        latency = (time.time() - t0) * 1000
        status = oms_result.get("oms_status") or oms_intent.status
        rejected = status in {"Rejected", "Timeout", "Cancelled"}
        self.metrics.mark_place(latency, rejected=rejected)
        if status == "Timeout":
            self.metrics.oms_timeouts += 1
        result.update(oms_result)
        self._record_place_budget(float(price), int(qty))
        self.journal.write(
            event="place",
            mode="live",
            symbol=symbol,
            contract=self.trader.contract_of(symbol),
            side=signal.side,
            action=signal.action,
            qty=qty,
            price=price,
            order_id=oms_intent.order_id,
            order_status=status,
            error=oms_intent.error,
            reason=signal.reason,
        )
        if status == "Filled" or (oms_intent.order_id and status == "Ack"):
            # Register bracket on successful submit/fill
            self.position_risk.register_from_signal(
                symbol=symbol,
                side=signal.side,
                quantity=int(qty),
                entry_price=float(price),
                signal=signal,
            )
            exchange_info = self._maybe_set_exchange_tp_sl(
                symbol=symbol,
                signal=signal,
                entry_price=float(price),
                side=str(signal.side or ""),
            )
            if exchange_info:
                result["exchange_tp_sl"] = exchange_info
            if bar_time is not None:
                self.state_store.remember_execution(key)
            self._persist_risk_state()
        if rejected:
            self.alerts.emit("order_rejected", level="warning", symbol=symbol, status=status)
        result["balances_after"] = self.trader.get_balances()
        return result

    def _maybe_set_exchange_tp_sl(
        self,
        *,
        symbol: str,
        signal: TradeSignal,
        entry_price: float,
        side: str,
    ) -> Optional[Dict[str, Any]]:
        """Push SL/TP to DNSE pnl-configs when enabled (live/smoke)."""
        if not self.config.use_exchange_tp_sl:
            return None
        if self.config.mode not in {"live", "smoke"}:
            return None
        if signal.stop_loss is None and signal.take_profit is None:
            return None
        try:
            pos = self.trader.get_position(symbol)
        except Exception as exc:
            self.events.emit("exchange_tp_sl_error", error=f"get_position: {exc}")
            return {"ok": False, "error": f"get_position: {exc}"}
        if not pos or pos.get("id") is None:
            # Fill may lag; keep local SL/TP until reconcile can retry.
            return {"ok": False, "error": "position_not_ready"}
        pid = pos["id"]
        try:
            if self.config.obtain_token:
                self.tokens.ensure()
            # Always anchor deltas to exchange breakeven (averagePrice), not signal price.
            avg = float(
                pos.get("averagePrice")
                or pos.get("costPrice")
                or pos.get("price")
                or entry_price
                or 0
            )
            out = self.trader.set_tp_sl_position(
                pid,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                entry_price=avg if avg > 0 else entry_price,
                side=side,
                trailing_enabled=False,
                verify=True,
            )
            if not out.get("verified"):
                self.events.emit("exchange_tp_sl_error", error="verify_failed", response=out)
                return {"ok": False, "error": "verify_failed", "response": out, "position_id": pid}
            self.position_risk.mark_exchange_tp_sl(symbol, True)
            self.events.emit(
                "exchange_tp_sl_set",
                symbol=symbol,
                position_id=pid,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                verified=True,
                config=out.get("config"),
            )
            self.alerts.emit(
                "exchange_tp_sl_set",
                level="info",
                symbol=symbol,
                position_id=pid,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                verified=True,
            )
            return {"ok": True, "position_id": pid, "response": out, "verified": True}
        except DNSEAPIError as exc:
            if self.tokens.handle_api_error(exc):
                try:
                    self.tokens.refresh()
                    self.metrics.token_refreshes += 1
                    out = self.trader.set_tp_sl_position(
                        pid,
                        stop_loss=signal.stop_loss,
                        take_profit=signal.take_profit,
                        entry_price=avg if avg > 0 else entry_price,
                        side=side,
                        trailing_enabled=False,
                        verify=True,
                    )
                    if not out.get("verified"):
                        return {"ok": False, "error": "verify_failed", "response": out, "retried": True}
                    self.position_risk.mark_exchange_tp_sl(symbol, True)
                    return {"ok": True, "position_id": pid, "response": out, "retried": True, "verified": True}
                except Exception as exc2:
                    self.events.emit("exchange_tp_sl_error", error=str(exc2))
                    return {"ok": False, "error": str(exc2)}
            self.events.emit("exchange_tp_sl_error", error=str(exc))
            self.alerts.emit("exchange_tp_sl_error", level="warning", error=str(exc))
            return {"ok": False, "error": str(exc)}

    def _execute_smoke(self, intent: OrderIntent) -> Dict[str, Any]:
        signal = intent.signal
        symbol = intent.symbol
        side = signal.side or "NB"
        price = self.trader.passive_order_price(side, symbol)
        result: Dict[str, Any] = {"mode": "smoke", "side": side, "price": price}
        prev = self.trader.risk.require_affordable
        self.trader.risk.require_affordable = False
        self.trader.risk.allow_qmax_warning = True
        try:
            if self.config.obtain_token:
                self.tokens.ensure()
            oms_intent = self.oms.create(
                symbol=symbol,
                side=side,
                quantity=self.portfolio_cfg.default_quantity,
                price=float(price),
                mode="smoke",
                reason=signal.reason,
                timeout_sec=min(8.0, self.config.order_timeout_sec),
            )
            oms_result = self.oms.execute_live(
                oms_intent,
                place=lambda s, p, q, symbol=None, order_type="LO": self.trader.place(
                    s, p, q, symbol=symbol, order_type=order_type
                ),
                wait=lambda oid, timeout=8.0: self.trader.wait_order(oid, timeout=timeout),
                cancel=lambda oid: self.trader.cancel(oid),
            )
            result.update(oms_result)
            self.metrics.mark_place(rejected=oms_intent.status == "Rejected")
            self.journal.write(
                event="smoke",
                mode="smoke",
                symbol=symbol,
                contract=self.trader.contract_of(symbol),
                side=side,
                action=signal.action,
                price=price,
                order_id=oms_intent.order_id,
                order_status=oms_intent.status,
                error=oms_intent.error,
                reason=signal.reason,
            )
        except (DNSEAPIError, OrderValidationError, ValueError) as exc:
            result["error"] = str(exc)
            self.metrics.mark_error(str(exc))
        finally:
            self.trader.risk.require_affordable = prev
        result["flatten"] = self.trader.flatten(symbol)
        return result

    @staticmethod
    def _is_opposite(signal: TradeSignal, pos: Dict[str, Any]) -> bool:
        side_pos = str(pos.get("side") or pos.get("positionSide") or "").upper()
        qty = float(pos.get("quantity") or pos.get("openQuantity") or 0)
        if signal.action == ACTION_SELL and ("LONG" in side_pos or qty > 0):
            return True
        if signal.action == ACTION_BUY and ("SHORT" in side_pos or qty < 0):
            return True
        return False

    async def _eval_loop(self) -> None:
        loop_idx = 0
        while not self._stop_flag:
            try:
                if self.config.wait_for_session and not self._market_open:
                    self.events.emit(
                        "eval_waiting_session",
                        phase=getattr(self._session_status, "phase", None),
                        reason=getattr(self._session_status, "reason", None),
                    )
                    await asyncio.sleep(self._session_sleep_seconds())
                    continue
                # Event-driven: wake early on bar close
                if self.config.event_driven_bars and self._bar_close_event is not None:
                    try:
                        await asyncio.wait_for(
                            self._bar_close_event.wait(),
                            timeout=self.config.poll_seconds,
                        )
                        self._bar_close_event.clear()
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(0)  # yield
                out = await asyncio.to_thread(self._run_once, loop_idx)
                self.report["loops"].append(out)
                self.metrics.mark_loop()
                if len(self.report["loops"]) > 500:
                    self.report["loops"] = self.report["loops"][-200:]
                loop_idx += 1
            except Exception as exc:
                self.events.emit("eval_error", error=str(exc))
                self.metrics.mark_error(str(exc))
                logger.exception("eval_loop error")
            if self.config.wait_for_session and not self._market_open:
                await asyncio.sleep(self._session_sleep_seconds())
            elif not (self.config.event_driven_bars and self._pending_eval):
                await asyncio.sleep(self.config.poll_seconds)
            self._pending_eval = False

    async def _reconcile_loop(self) -> None:
        while not self._stop_flag:
            try:
                if self.config.wait_for_session and not self._market_open:
                    # Light touch only — avoid rate limits outside hours.
                    try:
                        await asyncio.to_thread(
                            self.trader.get_positions, raise_on_error=False
                        )
                    except Exception:
                        pass
                    await asyncio.sleep(self._session_sleep_seconds())
                    continue
                self.reconcile_exchange(startup=False)
                bal = await asyncio.to_thread(self.trader.get_balances)
                self.portfolio.reset_day_if_needed(bal["remain_secure"])
                self._persist_risk_state()
                self.metrics.open_exposure = float(
                    abs(self.position_risk.unrealized_points(
                        {s: self.trader.get_last_price(s) or 0 for s in self.position_risk.brackets}
                    ))
                )
            except Exception as exc:
                self.events.emit("reconcile_error", error=str(exc))
            sleep_for = self.config.reconcile_seconds
            if self.config.wait_for_session and not self._market_open:
                sleep_for = max(sleep_for, self._session_sleep_seconds())
            await asyncio.sleep(sleep_for)

    async def _heartbeat_loop(self) -> None:
        while not self._stop_flag:
            self._apply_remote_kill()
            self._write_health()
            self.metrics.write_prometheus(self.runtime / "metrics.prom")
            await asyncio.sleep(self.config.heartbeat_seconds)

    async def _token_refresh_loop(self) -> None:
        while not self._stop_flag:
            try:
                if self.config.mode in {"live", "smoke"} and self.config.obtain_token:
                    if not self.tokens.is_fresh():
                        self.tokens.refresh()
                        self.metrics.token_refreshes += 1
                        self.alerts.emit("token_refreshed", level="info")
            except Exception as exc:
                self.alerts.emit("token_refresh_error", level="error", error=str(exc))
            await asyncio.sleep(300.0)

    async def _ws_start(self) -> None:
        await self.trader.ws_connect()
        ws = self.trader.client.ws
        if ws is not None:
            ws.max_retries = int(self.config.ws_max_retries)
            ws.client_pong_interval = 90.0
            ws.max_session_seconds = 7 * 3600
            ws.on("reconnecting", lambda p: self.events.emit("ws_reconnecting", **(p or {})))
            ws.on("reconnected", lambda p: self._on_ws_reconnected(p))
            ws.on("error", lambda e: self.events.emit("ws_error", error=str(e)))
        symbols = [s.symbol for s in self.config.enabled_symbols()]
        await self.trader.subscribe_quotes(symbols)
        await self.trader.subscribe_trades(symbols)
        by_res: Dict[str, List[str]] = {}
        for spec in self.config.enabled_symbols():
            by_res.setdefault(spec.resolution, []).append(spec.symbol)
            if self.config.ohlc_ws_buffer:
                try:
                    self._seed_ohlc_series(spec.symbol, spec.resolution, force=True)
                except Exception as exc:
                    self.events.emit(
                        "ohlc_seed_error",
                        symbol=spec.symbol,
                        error=str(exc),
                    )
        for res, syms in by_res.items():
            on_ohlc = self._on_ws_ohlc if self.config.ohlc_ws_buffer else None
            await self.trader.subscribe_ohlc(syms, resolution=res, on_ohlc=on_ohlc)

        need_closed = self.config.event_driven_bars or self.config.ohlc_ws_buffer
        if need_closed and ws is not None:
            # DNSEClientV2 / dnse.websocket use on_ohlc= for closed channel
            for res, syms in by_res.items():
                try:
                    await self.trader.client.subscribe_ohlc_closed(
                        self.trader._ws_symbols(syms, kind="ohlc"),
                        resolution=res,
                        on_ohlc=self._on_ws_ohlc_closed,
                    )
                except Exception as exc:
                    self.events.emit(
                        "ohlc_closed_subscribe_failed",
                        resolution=res,
                        error=str(exc),
                    )

        if self.config.mode in {"live", "smoke"}:
            await self.trader.subscribe_orders()
            await self.trader.subscribe_positions()
            await self.trader.subscribe_order_event()
            await self.trader.subscribe_position_event()
        self.events.emit("ws_started", healthy=bool(ws and ws.is_healthy), symbols=symbols)

    def _on_ws_reconnected(self, payload: Any) -> None:
        self.state_store.state.reconnect_count += 1
        self.metrics.mark_reconnect()
        self.state_store.save()
        self.alerts.emit("ws_reconnected", level="warning", count=self.state_store.state.reconnect_count)
        if self.config.ohlc_ws_buffer:
            self.ohlc_store.mark_all_stale()
            for spec in self.config.enabled_symbols():
                try:
                    self._seed_ohlc_series(spec.symbol, spec.resolution, force=True)
                except Exception as exc:
                    self.events.emit(
                        "ohlc_reconnect_seed_error",
                        symbol=spec.symbol,
                        error=str(exc),
                    )
        self._pending_eval = True
        if self._bar_close_event is not None:
            self._bar_close_event.set()
        self.events.emit("ws_reconnected", payload=payload)

    async def _ws_stop(self) -> None:
        try:
            await self.trader.ws_disconnect()
        except Exception as exc:
            self.events.emit("ws_stop_error", error=str(exc))

    async def _ws_watchdog_loop(self) -> None:
        while not self._stop_flag:
            try:
                if self.config.wait_for_session and not self._market_open:
                    await asyncio.sleep(max(30.0, self._session_sleep_seconds()))
                    continue
                ws = self.trader.client.ws
                healthy = bool(ws and getattr(ws, "is_healthy", False))
                self.events.emit("ws_watchdog", healthy=healthy)
                if ws and not healthy and self.config.mode != "paper":
                    try:
                        await self.trader.ws_disconnect()
                        await self._ws_start()
                    except Exception as exc:
                        self.events.emit("ws_watchdog_error", error=str(exc))
                elif (ws is None or not getattr(ws, "is_connected", False)) and self.config.mode != "paper":
                    try:
                        await self._ws_start()
                    except Exception as exc:
                        self.events.emit("ws_watchdog_error", error=str(exc))
            except Exception as exc:
                self.events.emit("ws_watchdog_error", error=str(exc))
            await asyncio.sleep(60.0)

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
                "strategy": getattr(self.strategy, "name", type(self.strategy).__name__),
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
