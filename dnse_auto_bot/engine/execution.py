#!/usr/bin/env python3
"""Async execution pipeline: SignalIntent queue → workers → place/close."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional

from dnse_auto_bot.strategy import TradeSignal

logger = logging.getLogger(__name__)


@dataclass
class OrderIntent:
    """Normalized intent produced by strategy evaluation."""

    symbol: str
    signal: TradeSignal
    price: Optional[float] = None
    quantity: Optional[int] = None
    bar_time: Optional[int] = None
    resolution: str = "5"
    mode: str = "live"
    meta: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    @property
    def key(self) -> str:
        return (
            f"{self.symbol}|{self.resolution}|{self.bar_time}|"
            f"{self.signal.action}|{self.signal.side}"
        )


ExecuteFn = Callable[[OrderIntent], Awaitable[Dict[str, Any]]]


class ExecutionPipeline:
    """
    Decouple market-data/strategy loop from order placement.

    Strategy loop calls ``submit(intent)``; workers drain the queue.
    """

    def __init__(
        self,
        execute: ExecuteFn,
        *,
        workers: int = 1,
        maxsize: int = 256,
        on_result: Optional[Callable[[OrderIntent, Dict[str, Any]], None]] = None,
    ):
        self._execute = execute
        self._workers = max(1, int(workers))
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._on_result = on_result
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self.submitted = 0
        self.completed = 0
        self.errors = 0

    async def start(self) -> None:
        self._stop.clear()
        self._tasks = [
            asyncio.create_task(self._worker(i), name=f"exec_worker_{i}")
            for i in range(self._workers)
        ]

    async def stop(self) -> None:
        self._stop.set()
        for _ in self._tasks:
            await self._queue.put(None)  # type: ignore[arg-type]
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def submit(self, intent: OrderIntent) -> None:
        self.submitted += 1
        await self._queue.put(intent)

    def submit_nowait(self, intent: OrderIntent) -> None:
        self.submitted += 1
        self._queue.put_nowait(intent)

    async def _worker(self, idx: int) -> None:
        while not self._stop.is_set():
            item = await self._queue.get()
            try:
                if item is None:
                    return
                result = await self._execute(item)
                self.completed += 1
                if self._on_result:
                    self._on_result(item, result)
            except Exception as exc:
                self.errors += 1
                logger.exception("exec_worker[%s] failed: %s", idx, exc)
                if self._on_result:
                    self._on_result(item, {"error": str(exc)})  # type: ignore[arg-type]
            finally:
                self._queue.task_done()

    def stats(self) -> Dict[str, Any]:
        return {
            "submitted": self.submitted,
            "completed": self.completed,
            "errors": self.errors,
            "queued": self._queue.qsize(),
            "workers": self._workers,
        }
