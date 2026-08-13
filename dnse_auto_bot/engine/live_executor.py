#!/usr/bin/env python3
"""Live / paper / smoke execution mixin."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, Optional

from dnse_auto_bot.engine.affordability import refresh_affordability_from_trader
from dnse_auto_bot.engine.execution import OrderIntent
from dnse_auto_bot.engine.risk_gateway import evaluate_entry_for_bot
from dnse_auto_bot.risk import RiskDecision
from dnse_auto_bot.sdk.trading import DNSEAPIError, OrderValidationError
from dnse_auto_bot.strategy import ACTION_BUY, ACTION_SELL, TradeSignal

logger = logging.getLogger(__name__)


class LiveExecutorMixin:

    def _sync_trading_pause(self) -> None:
        """Align sticky pause with circuit hard-open (cooldown elapsed → allow probe)."""
        self._trading_paused = bool(self.reconcile_breaker.trading_paused)

    def _dispatch_intent(self, intent: OrderIntent) -> Dict[str, Any]:
        self._sync_trading_pause()
        if not getattr(self, "_session_ready", True):
            return {"skipped": True, "reason": "session_not_ready"}
        if self.reconcile_breaker.trading_paused:
            return {"skipped": True, "reason": "circuit_open"}
        if self._stop_flag:
            return {"skipped": True, "reason": "stopping"}
        if self._pipeline is not None:
            if self._pipeline.try_submit(intent):
                return {"queued": True}
            if hasattr(self.metrics, "exec_queue_fallback"):
                self.metrics.exec_queue_fallback += 1
            result = self._execute_intent_sync(intent)
            self._on_exec_result(intent, result)
            return {**result, "queue_fallback": True}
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
            correlation_id=intent.correlation_id,
            result={k: result.get(k) for k in ("skipped", "reason", "error", "mode", "oms_status")},
        )
        if result.get("error"):
            self.metrics.mark_error(str(result["error"]))
            self.alerts.emit(
                "exec_error",
                level="error",
                symbol=intent.symbol,
                error=result["error"],
                correlation_id=intent.correlation_id,
            )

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
        kill_dec = None
        if not intent.meta.get("kill_ok", True):
            kill_dec = RiskDecision(False, "kill_block")
        if not pre.ok:
            gw = evaluate_entry_for_bot(
                self,
                kill=kill_dec,
                pretrade=pre,
                skip_afford=True,
                want_qty=int(qty),
            )
            result["gateway"] = gw.to_dict()
            return {**result, "skipped": True, "reason": gw.reason}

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
        budget_block = self._day_budget_ok(float(price), int(qty)) if price is not None else None

        aff = refresh_affordability_from_trader(
            self.trader,
            symbol=symbol,
            side=signal.side,
            want_qty=int(qty),
            price=float(price) if price is not None else None,
            require_affordable=bool(self.portfolio_cfg.require_affordable),
            dynamic_size_to_qmax=bool(self.config.dynamic_size_to_qmax),
            min_remain_secure=int(getattr(self.portfolio_cfg, "min_remain_secure", 0) or 0),
        )
        self.affordability.remember(aff)
        result["affordability"] = aff.to_dict()
        result["afford"] = {
            "ok": aff.affordable,
            "qmax": aff.qmax,
            "quantity": aff.want_qty,
            "remain_secure": aff.remain_secure,
            "reason": aff.reason,
            "effective_qty": aff.effective_qty,
        }
        oms_block = self.oms.peek_rate_block() if hasattr(self.oms, "peek_rate_block") else None
        gw = evaluate_entry_for_bot(
            self,
            kill=kill_dec,
            pretrade=pre,
            afford=aff,
            skip_afford=False,
            oms_rate_block=oms_block,
            day_budget_block=budget_block,
            want_qty=int(qty),
        )
        result["gateway"] = gw.to_dict()
        if not gw.ok:
            return {**result, "skipped": True, "reason": gw.reason}
        if gw.quantity > 0:
            qty = int(gw.quantity)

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
            meta={
                "order_type": signal.order_type or "LO",
                "affordability": aff.to_dict(),
                "correlation_id": intent.correlation_id,
            },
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

        with self._runtime_lock:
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
                correlation_id=intent.correlation_id,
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
                self.alerts.emit(
                    "order_rejected",
                    level="warning",
                    symbol=symbol,
                    status=status,
                    correlation_id=intent.correlation_id,
                )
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
    def _is_opposite(self, signal: TradeSignal, pos: Dict[str, Any]) -> bool:
        side_pos = str(pos.get("side") or pos.get("positionSide") or "").upper()
        qty = float(pos.get("quantity") or pos.get("openQuantity") or 0)
        if signal.action == ACTION_SELL and ("LONG" in side_pos or qty > 0):
            return True
        if signal.action == ACTION_BUY and ("SHORT" in side_pos or qty < 0):
            return True
        return False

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

