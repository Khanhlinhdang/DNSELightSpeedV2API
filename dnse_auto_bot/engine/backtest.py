#!/usr/bin/env python3
"""Backtest runner — replay OHLC through Strategy + optional PositionRiskEngine.

Parity notes (intentional gaps vs live forever):
  - Uses PaperBroker path (same as paper mode), not DNSE OMS / exchange TP-SL.
  - Does not simulate OTP, websocket, or nested pnl-configs.
  - Optional ``min_place_interval_sec`` / ``max_places_per_hour`` approximate OMS
    rate limits for research only.
  - Opt-in ``require_affordable`` / ``ppse_by_symbol`` / ``session_open_fn`` approximate
    live affordability and session gates (still PaperBroker fills).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from dnse_auto_bot.engine.affordability import evaluate_affordability
from dnse_auto_bot.engine.paper_broker import PaperBroker
from dnse_auto_bot.engine.position_risk import PositionRiskConfig, PositionRiskEngine
from dnse_auto_bot.strategy import Strategy, StrategyContext, TradeSignal


@dataclass
class BacktestResult:
    symbol: str
    bars: int
    signals: int
    fills: int
    realized_pnl_points: float
    fees_points: float
    winrate: float
    profit_factor: float
    max_drawdown: float
    exposure_bars: int
    trades: List[Dict[str, Any]] = field(default_factory=list)
    equity_curve: List[float] = field(default_factory=list)
    reason_counts: Dict[str, int] = field(default_factory=dict)
    entry_signals: List[Dict[str, Any]] = field(default_factory=list)
    rate_limit_skips: int = 0
    afford_skips: int = 0
    session_skips: int = 0
    extras: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PortfolioBacktestResult:
    results: Dict[str, BacktestResult]
    combined_realized_pnl_points: float
    combined_fills: int
    rate_limit_skips: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "results": {k: v.to_dict() for k, v in self.results.items()},
            "combined_realized_pnl_points": self.combined_realized_pnl_points,
            "combined_fills": self.combined_fills,
            "rate_limit_skips": self.rate_limit_skips,
        }


def _metrics(equity: List[float], trade_pnls: List[float]) -> Dict[str, float]:
    if not equity:
        return {"max_drawdown": 0.0, "winrate": 0.0, "profit_factor": 0.0}
    peak = equity[0]
    max_dd = 0.0
    for e in equity:
        peak = max(peak, e)
        if peak:
            max_dd = max(max_dd, (peak - e) / abs(peak) if peak else 0.0)
    wins = [p for p in trade_pnls if p > 0]
    losses = [p for p in trade_pnls if p <= 0]
    winrate = (len(wins) / len(trade_pnls)) if trade_pnls else 0.0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    return {"max_drawdown": max_dd, "winrate": winrate, "profit_factor": pf if pf != float("inf") else 999.0}


class _PlaceGate:
    """Lightweight OMS-like rate gate for backtests."""

    def __init__(self, min_place_interval_sec: float = 0.0, max_places_per_hour: int = 0):
        self.min_place_interval_sec = float(min_place_interval_sec or 0.0)
        self.max_places_per_hour = int(max_places_per_hour or 0)
        self._last_ts: float = -1e18
        self._place_ts: List[float] = []
        self.skips = 0

    def allow(self, bar_time: float) -> bool:
        if self.min_place_interval_sec > 0 and (bar_time - self._last_ts) < self.min_place_interval_sec:
            self.skips += 1
            return False
        if self.max_places_per_hour > 0:
            cutoff = bar_time - 3600.0
            self._place_ts = [t for t in self._place_ts if t >= cutoff]
            if len(self._place_ts) >= self.max_places_per_hour:
                self.skips += 1
                return False
        self._last_ts = bar_time
        self._place_ts.append(bar_time)
        return True


def run_backtest(
    strategy: Strategy,
    *,
    symbol: str,
    contract: str,
    ohlc: Dict[str, List[Any]],
    quantity: int = 1,
    resolution: str = "5",
    closed_bar_only: bool = True,
    slippage_ticks: float = 0.0,
    fee_points: float = 0.0,
    position_risk: Optional[PositionRiskEngine] = None,
    min_bars: int = 0,
    min_place_interval_sec: float = 0.0,
    max_places_per_hour: int = 0,
    broker: Optional[PaperBroker] = None,
    place_gate: Optional[_PlaceGate] = None,
    require_affordable: bool = False,
    ppse_by_symbol: Optional[Mapping[str, Any]] = None,
    dynamic_size_to_qmax: bool = False,
    respect_session: bool = False,
    session_open_fn: Optional[Callable[[float], bool]] = None,
) -> BacktestResult:
    closes = [float(x) for x in (ohlc.get("c") or [])]
    times = list(ohlc.get("t") or [])
    broker = broker or PaperBroker(slippage_ticks=slippage_ticks, fee_points=fee_points)
    risk = position_risk or PositionRiskEngine(PositionRiskConfig())
    gate = place_gate or _PlaceGate(min_place_interval_sec, max_places_per_hour)
    signals = 0
    last_action_bar: Optional[int] = None
    equity: List[float] = []
    trade_pnls: List[float] = []
    exposure_bars = 0
    reason_counts: Counter = Counter()
    entry_signals: List[Dict[str, Any]] = []
    afford_skips = 0
    session_skips = 0
    ppse_map = dict(ppse_by_symbol or {})

    for i in range(len(closes)):
        if closed_bar_only and i == 0:
            continue
        bar_t = float(times[i]) if i < len(times) else float(i)
        if respect_session and session_open_fn is not None and not session_open_fn(bar_t):
            session_skips += 1
            reason_counts["session_closed"] += 1
            equity.append(broker.realized_pnl)
            if broker.positions:
                exposure_bars += 1
            continue
        if symbol in risk.brackets:
            exit_sig = risk.check(symbol, last_price=closes[i], now=bar_t)
            if exit_sig:
                before = broker.realized_pnl
                broker.execute(symbol=symbol, signal=exit_sig, price=closes[i], quantity=quantity)
                risk.clear(symbol, exit_price=closes[i])
                trade_pnls.append(broker.realized_pnl - before)
                signals += 1
                reason_counts[str(exit_sig.reason or "risk_exit")] += 1

        ctx = StrategyContext(
            symbol=symbol,
            contract=contract,
            trading=symbol,
            resolution=resolution,
            ohlc={
                "t": times[: i + 1],
                "o": list(ohlc.get("o") or [])[: i + 1],
                "h": list(ohlc.get("h") or [])[: i + 1],
                "l": list(ohlc.get("l") or [])[: i + 1],
                "c": closes[: i + 1],
                "v": list(ohlc.get("v") or [])[: i + 1],
            },
            last_price=closes[i],
            bar_index=i,
            bar_time=int(times[i]) if i < len(times) else None,
            positions=[
                {
                    "symbol": contract,
                    "side": p.side,
                    "quantity": p.quantity if p.side == "LONG" else -p.quantity,
                }
                for p in broker.positions.values()
            ],
        )
        if min_bars and i + 1 < min_bars:
            equity.append(broker.realized_pnl)
            if broker.positions:
                exposure_bars += 1
            continue

        signal = strategy.evaluate(ctx)
        if isinstance(signal, TradeSignal):
            reason_counts[str(signal.reason or signal.action)] += 1
            if signal.is_entry:
                entry_signals.append(
                    {
                        "bar_index": i,
                        "bar_time": int(times[i]) if i < len(times) else None,
                        "action": signal.action,
                        "side": signal.side,
                        "price": signal.price or closes[i],
                        "stop_loss": signal.stop_loss,
                        "take_profit": signal.take_profit,
                        "reason": signal.reason,
                    }
                )
        if isinstance(signal, TradeSignal) and not signal.is_flat and last_action_bar != i:
            qty = int(quantity)
            if signal.is_entry and require_affordable:
                side = signal.side or "NB"
                ppse = ppse_map.get(symbol) or ppse_map.get("*") or {}
                aff = evaluate_affordability(
                    symbol=symbol,
                    side=side,
                    want_qty=qty,
                    ppse=ppse,
                    require_affordable=True,
                    dynamic_size_to_qmax=dynamic_size_to_qmax,
                )
                if not aff.affordable:
                    afford_skips += 1
                    reason_counts["underfunded"] += 1
                    equity.append(broker.realized_pnl)
                    if broker.positions:
                        exposure_bars += 1
                    continue
                if aff.effective_qty > 0:
                    qty = int(aff.effective_qty)
            if signal.is_entry and not gate.allow(bar_t):
                reason_counts["rate_limited"] += 1
            else:
                before = broker.realized_pnl
                result = broker.execute(
                    symbol=symbol,
                    signal=signal,
                    price=closes[i],
                    quantity=qty,
                )
                if not result.get("skipped"):
                    signals += 1
                    last_action_bar = i
                    if signal.is_entry and signal.side:
                        risk.register_from_signal(
                            symbol=symbol,
                            side=signal.side,
                            quantity=qty,
                            entry_price=closes[i],
                            signal=signal,
                        )
                    if signal.is_exit:
                        risk.clear(symbol, exit_price=closes[i])
                        trade_pnls.append(broker.realized_pnl - before)
        if broker.positions:
            exposure_bars += 1
        mtm = broker.realized_pnl
        for p in broker.positions.values():
            sign = 1 if p.side == "LONG" else -1
            mtm += (closes[i] - p.avg_price) * sign * p.quantity
        equity.append(mtm)

    m = _metrics(equity, trade_pnls)
    return BacktestResult(
        symbol=symbol,
        bars=len(closes),
        signals=signals,
        fills=len(broker.fills),
        realized_pnl_points=broker.realized_pnl,
        fees_points=broker.fees_paid,
        winrate=m["winrate"],
        profit_factor=m["profit_factor"],
        max_drawdown=m["max_drawdown"],
        exposure_bars=exposure_bars,
        trades=[asdict(f) for f in broker.fills],
        equity_curve=equity[-500:],
        reason_counts=dict(reason_counts.most_common()),
        entry_signals=entry_signals,
        rate_limit_skips=gate.skips,
        afford_skips=afford_skips,
        session_skips=session_skips,
    )


def run_backtest_portfolio(
    legs: Sequence[Mapping[str, Any]],
    *,
    quantity: int = 1,
    closed_bar_only: bool = True,
    slippage_ticks: float = 0.0,
    fee_points: float = 0.0,
    min_place_interval_sec: float = 0.0,
    max_places_per_hour: int = 0,
) -> PortfolioBacktestResult:
    """
    Multi-symbol backtest sharing one PaperBroker and place gate.

    Each leg: ``{symbol, contract, ohlc, strategy, resolution?, min_bars?}``.
    """
    shared_broker = PaperBroker(slippage_ticks=slippage_ticks, fee_points=fee_points)
    gate = _PlaceGate(min_place_interval_sec, max_places_per_hour)
    results: Dict[str, BacktestResult] = {}
    for leg in legs:
        symbol = str(leg["symbol"])
        contract = str(leg.get("contract") or symbol)
        strategy = leg["strategy"]
        ohlc = leg["ohlc"]
        res = run_backtest(
            strategy,
            symbol=symbol,
            contract=contract,
            ohlc=ohlc,
            quantity=int(leg.get("quantity") or quantity),
            resolution=str(leg.get("resolution") or "5"),
            closed_bar_only=closed_bar_only,
            slippage_ticks=slippage_ticks,
            fee_points=fee_points,
            min_bars=int(leg.get("min_bars") or 0),
            broker=shared_broker,
            place_gate=gate,
            position_risk=PositionRiskEngine(PositionRiskConfig()),
        )
        results[symbol] = res
    return PortfolioBacktestResult(
        results=results,
        combined_realized_pnl_points=float(shared_broker.realized_pnl),
        combined_fills=len(shared_broker.fills),
        rate_limit_skips=gate.skips,
    )
