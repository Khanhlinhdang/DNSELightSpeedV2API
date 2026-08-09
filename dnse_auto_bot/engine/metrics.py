#!/usr/bin/env python3
"""Live metrics / counters + optional Prometheus textfile export."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class LiveMetrics:
    started_at: float = field(default_factory=time.time)
    loops: int = 0
    signals: int = 0
    places: int = 0
    rejects: int = 0
    closes: int = 0
    errors: int = 0
    reconnects: int = 0
    token_refreshes: int = 0
    gate_blocks: int = 0
    oms_timeouts: int = 0
    exec_queue_fallback: int = 0
    open_exposure: float = 0.0
    last_latency_ms: float = 0.0
    place_latencies_ms: List[float] = field(default_factory=list)
    last_event: str = ""

    def mark_loop(self) -> None:
        self.loops += 1

    def mark_signal(self) -> None:
        self.signals += 1

    def mark_place(self, latency_ms: float = 0.0, *, rejected: bool = False) -> None:
        self.places += 1
        if rejected:
            self.rejects += 1
        if latency_ms > 0:
            self.last_latency_ms = latency_ms
            self.place_latencies_ms.append(latency_ms)
            if len(self.place_latencies_ms) > 200:
                self.place_latencies_ms = self.place_latencies_ms[-200:]

    def mark_close(self) -> None:
        self.closes += 1

    def mark_error(self, event: str = "") -> None:
        self.errors += 1
        if event:
            self.last_event = event

    def mark_reconnect(self) -> None:
        self.reconnects += 1

    def mark_gate_block(self) -> None:
        self.gate_blocks += 1

    def snapshot(self) -> Dict[str, Any]:
        avg = (
            sum(self.place_latencies_ms) / len(self.place_latencies_ms)
            if self.place_latencies_ms
            else 0.0
        )
        return {
            **asdict(self),
            "uptime_seconds": time.time() - self.started_at,
            "avg_place_latency_ms": avg,
            "reject_rate": (self.rejects / self.places) if self.places else 0.0,
            "place_latencies_ms": self.place_latencies_ms[-20:],
        }

    def write_prometheus(self, path: Path) -> None:
        snap = self.snapshot()
        lines = [
            f"# HELP dnse_bot_loops Total evaluate loops",
            f"# TYPE dnse_bot_loops counter",
            f"dnse_bot_loops {snap['loops']}",
            f"# TYPE dnse_bot_signals counter",
            f"dnse_bot_signals {snap['signals']}",
            f"# TYPE dnse_bot_places counter",
            f"dnse_bot_places {snap['places']}",
            f"# TYPE dnse_bot_rejects counter",
            f"dnse_bot_rejects {snap['rejects']}",
            f"# TYPE dnse_bot_errors counter",
            f"dnse_bot_errors {snap['errors']}",
            f"# TYPE dnse_bot_gate_blocks counter",
            f"dnse_bot_gate_blocks {snap['gate_blocks']}",
            f"# TYPE dnse_bot_oms_timeouts counter",
            f"dnse_bot_oms_timeouts {snap['oms_timeouts']}",
            f"# TYPE dnse_bot_open_exposure gauge",
            f"dnse_bot_open_exposure {snap['open_exposure']}",
            f"# TYPE dnse_bot_uptime_seconds gauge",
            f"dnse_bot_uptime_seconds {snap['uptime_seconds']}",
        ]
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
