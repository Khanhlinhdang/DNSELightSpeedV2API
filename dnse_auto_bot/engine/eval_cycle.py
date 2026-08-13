#!/usr/bin/env python3
"""Eval cycle mixin — OHLC helpers + symbol evaluation."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from dnse_auto_bot.engine.affordability import evaluate_affordability
from dnse_auto_bot.engine.config import SymbolSpec
from dnse_auto_bot.engine.execution import OrderIntent
from dnse_auto_bot.engine.market_gates import evaluate_market_gates
from dnse_auto_bot.engine.risk_gateway import evaluate_entry_for_bot
from dnse_auto_bot.strategy import ACTION_BUY, StrategyContext, TradeSignal

logger = logging.getLogger(__name__)


def _now() -> str:
    import time

    return time.strftime("%Y-%m-%d %H:%M:%S")


class EvalCycleMixin:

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
        self.ohlc_store.save_series(ser, force=True)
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

        - ohlc_ws_buffer off → REST every call (legacy); still persist last snapshot if enabled.
        - on + ready → buffer; periodic soft REST reconcile.
        - on + not ready/stale → REST seed then buffer; disk cache if REST fails.
        """
        if not self.config.ohlc_ws_buffer:
            ohlc = self.trader.get_ohlc(
                symbol,
                resolution=resolution,
                lookback_days=int(self.config.lookback_days),
            )
            if getattr(self.config, "ohlc_persist", True) and (ohlc.get("t") or []):
                ser = self.ohlc_store.get_or_create(
                    symbol,
                    resolution,
                    lookback_days=int(self.config.lookback_days),
                )
                ser.seed_from_rest(ohlc)
                self.ohlc_store.save_series(ser, force=False)
            return ohlc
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
                if ser.t:
                    self.events.emit(
                        "ohlc_persist_fallback",
                        symbol=symbol,
                        bars=len(ser.t),
                        error=str(exc),
                    )
                    out = ser.to_dict()
                    out["source"] = "ohlc_persist"
                    return out
                return self.trader.get_ohlc(
                    symbol,
                    resolution=resolution,
                    lookback_days=int(self.config.lookback_days),
                )
        if ser.needs_reconcile(interval_sec=float(self.config.ohlc_rest_reconcile_sec)):
            self._reconcile_ohlc_series(symbol, resolution)
        return ser.to_dict()

    def _run_once(self, loop_idx: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {"loop": loop_idx, "ts": _now(), "symbols": {}}
        self.events.emit("loop_start", loop=loop_idx)
        if self._apply_remote_kill():
            out["remote_kill"] = True
            return out
        if not getattr(self, "_session_ready", True):
            out["session_ready"] = False
            out["execution"] = {"skipped": True, "reason": "session_not_ready"}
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
        except Exception as exc:
            if self.config.effective_gate_fail_closed():
                tradable = False
                self.events.emit(
                    "tradable_check_failed",
                    symbol=symbol,
                    error=str(exc),
                    fail_closed=True,
                )
            else:
                tradable = True
                self.events.emit(
                    "tradable_check_failed",
                    symbol=symbol,
                    error=str(exc),
                    fail_closed=False,
                )
        gate = evaluate_market_gates(
            symbol=symbol,
            session=snap.get("session"),
            is_tradable=tradable,
            quote=snap.get("quote"),
            cfg=self.gate_cfg,
        )
        out["gate"] = {"ok": gate.ok, "reason": gate.reason}

        marks = {}
        if snap.get("last_price") is not None:
            px = float(snap["last_price"])
            marks[symbol] = px
            marks[resolved.trading] = px
            marks[resolved.contract] = px
        unreal_pts = self.position_risk.unrealized_points(marks)
        unreal_vnd = unreal_pts * self.position_risk.cfg.point_value_vnd
        kill = self.portfolio.check_kill(
            remain_secure=remain,
            open_positions=len(positions),
            unrealized_pnl_vnd=unreal_vnd,
            realized_pnl_vnd=self.position_risk.realized_pnl_vnd,
        )
        out["kill"] = {"ok": kill.ok, "reason": kill.reason}

        early = evaluate_entry_for_bot(self, gate=gate)
        if not early.ok:
            if early.stage == "gates":
                self.metrics.mark_gate_block()
                self.events.emit("gate_block", symbol=symbol, reason=early.reason)
            else:
                self.events.emit("eval_skip", symbol=symbol, reason=early.reason, stage=early.stage)
            out["signal"] = TradeSignal.hold(early.reason).to_dict()
            out["execution"] = {"skipped": True, "reason": early.reason, "gateway": early.to_dict()}
            return out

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
        risk_sig = self.position_risk.check(
            symbol,
            last_price=last_px,
            contract=resolved.contract,
            trading=resolved.trading,
        )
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
            try:
                signal = strat.evaluate(ctx)
            except Exception as exc:
                logger.warning("strategy evaluate failed for %s: %s", symbol, exc)
                self.events.emit(
                    "strategy_evaluate_error",
                    symbol=symbol,
                    error=str(exc),
                )
                self.metrics.mark_error(f"strategy_evaluate:{symbol}")
                signal = TradeSignal.hold(f"strategy_error:{type(exc).__name__}")
        if not isinstance(signal, TradeSignal):
            self.events.emit("strategy_bad_return", symbol=symbol, got=type(signal).__name__)
            self.metrics.mark_error(f"strategy_bad_return:{symbol}")
            signal = TradeSignal.hold("strategy_bad_return")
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

        if signal.is_entry:
            side = signal.side or ("NB" if signal.action == ACTION_BUY else "NS")
            quote = snap.get("quote") or {}
            pre = self.portfolio.check_pretrade(
                quantity=qty,
                last_price=snap.get("last_price"),
                signal_price=signal.price,
                bid=quote.get("bid"),
                ask=quote.get("ask"),
                has_symbol_position=bool(sym_positions or positions),
            )
            skip_afford = self.config.mode == "paper"
            aff = None
            if not skip_afford:
                aff = evaluate_affordability(
                    symbol=symbol,
                    side=side or "NB",
                    want_qty=qty,
                    ppse=snap.get("ppse"),
                    remain_secure=remain,
                    require_affordable=bool(self.portfolio_cfg.require_affordable),
                    dynamic_size_to_qmax=bool(self.config.dynamic_size_to_qmax),
                    min_remain_secure=int(getattr(self.portfolio_cfg, "min_remain_secure", 0) or 0),
                )
                self.affordability.remember(aff)
                out["affordability"] = aff.to_dict()
            px = signal.price or snap.get("last_price") or 0.0
            day_block = self._day_budget_ok(float(px or 0), int(qty)) if px else None
            oms_block = self.oms.peek_rate_block() if hasattr(self.oms, "peek_rate_block") else None
            gw = evaluate_entry_for_bot(
                self,
                gate=gate,
                kill=kill,
                pretrade=pre,
                afford=aff,
                skip_afford=skip_afford,
                oms_rate_block=oms_block,
                day_budget_block=day_block,
                want_qty=qty,
            )
            if not gw.ok:
                if gw.reason == "underfunded":
                    self.events.emit(
                        "underfunded",
                        symbol=symbol,
                        qmax=(aff.qmax if aff else 0),
                        want_qty=qty,
                        remain_secure=remain,
                    )
                    if self.config.arm_when_funded:
                        self.alerts.emit(
                            "underfunded",
                            level="warning",
                            symbol=symbol,
                            qmax=(aff.qmax if aff else 0),
                            want_qty=qty,
                        )
                        out["execution"] = {
                            "skipped": True,
                            "reason": "underfunded",
                            "arm_when_funded": True,
                            "affordability": aff.to_dict() if aff else {},
                            "gateway": gw.to_dict(),
                        }
                        return out
                    # arm_when_funded off: still dispatch; live path re-skips underfunded
                else:
                    self.events.emit("eval_skip", symbol=symbol, reason=gw.reason, stage=gw.stage)
                    out["execution"] = {
                        "skipped": True,
                        "reason": gw.reason,
                        "gateway": gw.to_dict(),
                    }
                    return out
            elif gw.quantity > 0:
                qty = int(gw.quantity)

        intent_meta: Dict[str, Any] = {
            "snap": snap,
            "kill_ok": kill.ok,
            "max_loss_points": spec.max_loss_points,
        }
        if out.get("affordability"):
            intent_meta["affordability"] = out["affordability"]

        intent = OrderIntent(
            symbol=symbol,
            signal=signal,
            price=signal.price,
            quantity=qty,
            bar_time=bar_time,
            resolution=spec.resolution,
            mode=cfg.mode,
            meta=intent_meta,
        )
        out["execution"] = self._dispatch_intent(intent)

        if bar_time is not None:
            self._bar_times[symbol] = bar_time
            if len(cfg.enabled_symbols()) == 1:
                self.state_store.state.last_bar_time = bar_time
                self.state_store.save()
        return out

