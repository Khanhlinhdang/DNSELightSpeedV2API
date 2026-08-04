#!/usr/bin/env python3
"""Backtest runner — replay OHLC through Strategy + optional PositionRiskEngine."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from collections import Counter
from typing import Any, Dict, List, Optional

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

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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
) -> BacktestResult:
    closes = [float(x) for x in (ohlc.get("c") or [])]
    times = list(ohlc.get("t") or [])
    broker = PaperBroker(slippage_ticks=slippage_ticks, fee_points=fee_points)
    risk = position_risk or PositionRiskEngine(PositionRiskConfig())
    signals = 0
    last_action_bar: Optional[int] = None
    equity: List[float] = []
    trade_pnls: List[float] = []
    exposure_bars = 0
    prev_realized = 0.0
    reason_counts: Counter = Counter()
    entry_signals: List[Dict[str, Any]] = []

    for i in range(len(closes)):
        if closed_bar_only and i == 0:
            continue
        # Position risk first
        if symbol in risk.brackets:
            exit_sig = risk.check(symbol, last_price=closes[i], now=float(times[i]) if i < len(times) else None)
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
            before = broker.realized_pnl
            result = broker.execute(
                symbol=symbol,
                signal=signal,
                price=closes[i],
                quantity=quantity,
            )
            if not result.get("skipped"):
                signals += 1
                last_action_bar = i
                if signal.is_entry and signal.side:
                    risk.register_from_signal(
                        symbol=symbol,
                        side=signal.side,
                        quantity=quantity,
                        entry_price=closes[i],
                        signal=signal,
                    )
                if signal.is_exit:
                    risk.clear(symbol, exit_price=closes[i])
                    trade_pnls.append(broker.realized_pnl - before)
        if broker.positions:
            exposure_bars += 1
        # Mark-to-market equity
        mtm = broker.realized_pnl
        for p in broker.positions.values():
            sign = 1 if p.side == "LONG" else -1
            mtm += (closes[i] - p.avg_price) * sign * p.quantity
        equity.append(mtm)
        prev_realized = broker.realized_pnl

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
    )
