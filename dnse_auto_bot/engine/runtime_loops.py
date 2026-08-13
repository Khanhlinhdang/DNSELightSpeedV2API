#!/usr/bin/env python3
"""Async runtime loops mixin — session, reconcile, WS, token, heartbeat."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from dnse_auto_bot.engine.execution import ExecutionPipeline
from dnse_auto_bot.engine.position_risk import PositionBracket
from dnse_auto_bot.engine.session_watch import SessionStatus

logger = logging.getLogger(__name__)


class RuntimeLoopsMixin:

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
    async def _wait_stop(self, tasks: List[asyncio.Task]) -> None:
        """Keep forever loops alive: restart crashed tasks instead of killing the bot."""
        factories = {
            "session_watch": self._session_watch_loop,
            "eval_loop": self._eval_loop,
            "reconcile_loop": self._reconcile_loop,
            "heartbeat_loop": self._heartbeat_loop,
            "token_loop": self._token_refresh_loop,
            "ws_watchdog": self._ws_watchdog_loop,
            "telegram_cmd": self._telegram_command_loop,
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
        if self.config.wait_for_session:
            self.paper.session_ok = bool(self._market_open)
        else:
            self.paper.session_ok = True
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
        # Half-open: cooldown elapsed → clear sticky pause so this probe can run / place.
        if hasattr(self, "_sync_trading_pause"):
            self._sync_trading_pause()
        else:
            self._trading_paused = bool(self.reconcile_breaker.trading_paused)
        try:
            positions = self.trader.get_positions(raise_on_error=False)
            orders = self.trader.get_orders(raise_on_error=False)
            out["n_positions"] = len(positions)
            out["n_orders"] = len(orders)
            out["oms"] = self.oms.stats()
            with self._runtime_lock:
                out.update(self._reconcile_mutate(positions, orders, startup=startup))
            self.events.emit("reconcile", **out)
            newly_open = False
            if out.get("error"):
                newly_open = self.reconcile_breaker.record_failure(str(out["error"]))
            else:
                self.reconcile_breaker.record_success()
                self._trading_paused = False
            if newly_open or self.reconcile_breaker.trading_paused:
                self._trading_paused = True
                if newly_open:
                    self.alerts.emit(
                        "reconcile_circuit_open",
                        level="critical",
                        **self.reconcile_breaker.snapshot(),
                    )
                    self.events.emit("circuit_open", **self.reconcile_breaker.snapshot())
        except Exception as exc:
            out["error"] = str(exc)
            self.events.emit("reconcile_error", error=str(exc))
            newly_open = self.reconcile_breaker.record_failure(str(exc))
            self._trading_paused = True
            if newly_open:
                self.alerts.emit(
                    "reconcile_circuit_open",
                    level="critical",
                    **self.reconcile_breaker.snapshot(),
                )
                self.events.emit("circuit_open", **self.reconcile_breaker.snapshot())
        out["circuit"] = self.reconcile_breaker.snapshot()
        out["trading_paused"] = self._trading_paused
        if not out.get("error") and not self.reconcile_breaker.trading_paused:
            self._session_ready = True
        return out

    def _reconcile_mutate(
        self,
        positions: Any,
        orders: Any,
        *,
        startup: bool = False,
    ) -> Dict[str, Any]:
        """Bracket / OMS / orphan mutations under ``_runtime_lock``."""
        out: Dict[str, Any] = {}
        try:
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
            if startup and self.config.mode in {"live", "smoke"}:
                if self.config.oms_resume_on_startup:
                    resume = self.oms.resume_with_exchange_orders(
                        orders,
                        cancel_orphans=bool(self.config.reconcile_cancel_orphans),
                        cancel_fn=self.trader.cancel if self.config.reconcile_cancel_orphans else None,
                    )
                    out["oms_resume"] = resume
                    out["cancelled_orphans"] = list(resume.get("cancelled_orphans") or [])
                elif self.config.reconcile_cancel_orphans:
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
        except Exception as exc:
            out["error"] = str(exc)
        return out

    async def _eval_loop(self) -> None:
        loop_idx = 0
        while not self._stop_flag:
            try:
                if not getattr(self, "_session_ready", True):
                    self.events.emit("eval_waiting_session", reason="session_not_ready")
                    await asyncio.sleep(min(5.0, float(self.config.poll_seconds) or 5.0))
                    continue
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
            try:
                from dnse_auto_bot.engine.strategy_switch import maybe_apply_queued, process_switch_file

                process_switch_file(self)
                maybe_apply_queued(self)
            except Exception as exc:
                self.events.emit("switch_heartbeat_error", error=str(exc))
            self._write_health()
            self.metrics.write_prometheus(self.runtime / "metrics.prom")
            try:
                self.ohlc_store.save_all(force=False)
            except Exception as exc:
                self.events.emit("ohlc_persist_save_error", error=str(exc))
            await asyncio.sleep(self.config.heartbeat_seconds)

    async def _telegram_command_loop(self) -> None:
        while not self._stop_flag:
            try:
                if self.alerts.commands_enabled and self.alerts.telegram_token and self.alerts.telegram_chat:
                    updates = self.alerts.poll_updates()
                    for upd in updates:
                        chat_id = upd.get("chat_id")
                        text = upd.get("text") or ""
                        reply = self.handle_telegram_command(text, chat_id)
                        if reply:
                            self.alerts.emit("telegram_cmd", level="info", reply=reply[:500])
                            try:
                                self.alerts._post_telegram(reply[:3500])
                            except Exception:
                                pass
            except Exception as exc:
                self.events.emit("telegram_cmd_error", error=str(exc))
            await asyncio.sleep(5.0)

    async def _token_refresh_loop(self) -> None:
        while not self._stop_flag:
            try:
                if self.config.mode in {"live", "smoke"} and self.config.obtain_token:
                    if not self.tokens.is_fresh():
                        if self.tokens.in_backoff():
                            self.events.emit(
                                "token_refresh_backoff",
                                remaining=self.tokens.backoff_remaining(),
                                **self.tokens.snapshot(),
                            )
                        else:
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

