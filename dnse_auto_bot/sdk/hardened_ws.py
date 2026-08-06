#!/usr/bin/env python3
"""
Hardened TradingClient — local production upgrades on top of official dnse_sdk.

Never modify ``dnse_sdk/dnse``. All keepalive / reconnect behavior lives here.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from dnse_sdk.dnse import TradingClient as _OfficialTradingClient
from dnse_sdk.dnse.websocket.exceptions import ConnectionClosed

logger = logging.getLogger(__name__)


class HardenedTradingClient(_OfficialTradingClient):
    """
    Official ``TradingClient`` + ATK/runtime hardening:

    - ``max_retries <= 0`` → unlimited reconnect
    - proactive application PONG keepalive
    - soft session rotate before DNSE 8h hard limit
    - ``is_connected`` + traffic-based ``is_healthy``
    - uppercase symbols on resubscribe
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = "wss://ws-openapi.dnse.com.vn",
        encoding: str = "json",
        auto_reconnect: bool = True,
        max_retries: int = 10,
        heartbeat_interval: float = 25.0,
        timeout: float = 60.0,
    ):
        super().__init__(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            encoding=encoding,
            auto_reconnect=auto_reconnect,
            max_retries=max_retries,
            heartbeat_interval=heartbeat_interval,
            timeout=timeout,
        )
        self._conn_max_retries = (
            max_retries if max_retries and max_retries > 0 else 10_000_000
        )
        self._last_message_at: float = 0.0
        self._session_started_at: float = 0.0
        self.max_session_seconds: float = 7 * 3600
        self.client_pong_interval: float = 90.0

    async def connect(self) -> None:
        saved = self.max_retries
        try:
            if saved is None or int(saved) <= 0:
                self.max_retries = int(self._conn_max_retries)
            await super().connect()
        finally:
            self.max_retries = saved

        now = time.time()
        self._last_message_at = now
        self._session_started_at = now
        self._last_pong_time = now

        if self.client_pong_interval > 0 and (
            self._heartbeat_task is None or self._heartbeat_task.done()
        ):
            if self.heartbeat_interval <= 0:
                self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    def _retries_exhausted(self, attempt: int) -> bool:
        if self.max_retries is None or int(self.max_retries) <= 0:
            return False
        return int(attempt) > int(self.max_retries)

    async def _message_handler(self) -> None:
        reconnect_attempt = 0
        max_reconnect_delay = 60

        while self._is_running:
            try:
                async for message in self._connection:
                    data = self._decoder.decode(message)
                    data["_receivedAt"] = time.time()
                    self._last_message_at = data["_receivedAt"]

                    symbol = data.get("Symbol") or data.get("symbol") or ""
                    worker_idx = hash(symbol) % self._num_workers
                    await self._dispatch_queues[worker_idx].put(data)

                    reconnect_attempt = 0
            except ConnectionClosed as e:
                logger.warning("Connection closed: %s", e)

                if self.auto_reconnect and (e.recoverable or self.max_retries <= 0):
                    reconnect_attempt += 1
                    if self._retries_exhausted(reconnect_attempt):
                        logger.error(
                            "Max reconnection attempts (%s) exceeded", self.max_retries
                        )
                        self._emit("max_reconnect_exceeded", reconnect_attempt)
                        break
                    logger.info(
                        "Attempting to reconnect (attempt %s%s)...",
                        reconnect_attempt,
                        "" if self.max_retries <= 0 else f"/{self.max_retries}",
                    )
                    self._emit(
                        "reconnecting",
                        {
                            "attempt": reconnect_attempt,
                            "max_retries": self.max_retries,
                            "delay": 0,
                            "error": str(e),
                        },
                    )
                    try:
                        await self._handle_reconnection()
                        reconnect_attempt = 0
                    except Exception as reconnect_error:
                        logger.error("Reconnection failed: %s", reconnect_error)
                        self._emit("error", reconnect_error)
                        if self.max_retries <= 0:
                            await asyncio.sleep(
                                min(2 ** min(reconnect_attempt, 6), max_reconnect_delay)
                            )
                            continue
                        break
                else:
                    self._emit("error", e)
                    break
            except Exception as e:
                logger.error("Message handler error: %s", e)
                self._emit("error", e)

                if not self.auto_reconnect:
                    break

                if self._is_connection_error(e):
                    reconnect_attempt += 1
                    if self._retries_exhausted(reconnect_attempt):
                        logger.error(
                            "Max reconnection attempts (%s) exceeded", self.max_retries
                        )
                        self._emit("max_reconnect_exceeded", reconnect_attempt)
                        break

                    delay = min(2 ** min(reconnect_attempt - 1, 6), max_reconnect_delay)
                    logger.info(
                        "Connection error. Reconnecting in %ss (attempt %s%s)...",
                        delay,
                        reconnect_attempt,
                        "" if self.max_retries <= 0 else f"/{self.max_retries}",
                    )
                    self._emit(
                        "reconnecting",
                        {
                            "attempt": reconnect_attempt,
                            "max_retries": self.max_retries,
                            "delay": delay,
                            "error": str(e),
                        },
                    )
                    await asyncio.sleep(delay)
                    try:
                        await self._handle_reconnection()
                        reconnect_attempt = 0
                    except Exception as reconnect_error:
                        logger.error("Reconnection failed: %s", reconnect_error)
                        continue
                else:
                    logger.error("Non-recoverable error: %s", e)
                    break

    async def _heartbeat_loop(self) -> None:
        interval = float(self.client_pong_interval or self.heartbeat_interval or 90.0)
        while self._is_running and self._connection and self._connection.is_connected:
            try:
                pong_msg = self._encoder.encode({"action": "pong"})
                await self._connection.send(pong_msg)
                self._last_pong_time = time.time()
                logger.debug("Sent proactive keepalive pong")

                if self.heartbeat_interval > 0:
                    ping_msg = self._encoder.encode({"action": "ping"})
                    await self._connection.send(ping_msg)
                    logger.debug("Sent heartbeat ping")

                if self._session_started_at and self.max_session_seconds > 0:
                    age = time.time() - self._session_started_at
                    if age >= self.max_session_seconds:
                        logger.warning(
                            "WS session age %.0fs >= %.0fs — rotating before DNSE 8h limit",
                            age,
                            self.max_session_seconds,
                        )
                        self._emit(
                            "session_rotate",
                            {"age": age, "limit": self.max_session_seconds},
                        )
                        try:
                            await self._handle_reconnection()
                        except Exception as exc:
                            logger.error("Session rotate failed: %s", exc)
                            self._emit("error", exc)

                await asyncio.sleep(interval)
            except Exception as e:
                logger.error("Heartbeat error: %s", e)
                await asyncio.sleep(min(interval, 5.0))

    async def _handle_reconnection(self) -> None:
        logger.info("Starting reconnection process...")
        previous_subscriptions = self._subscriptions.copy()
        self._is_authenticated = False

        if self._connection is not None and (
            self.max_retries is None or int(self.max_retries) <= 0
        ):
            self._connection.max_retries = int(self._conn_max_retries)

        await self._connection.connect()
        welcome = await asyncio.wait_for(
            self._connection.receive(), timeout=self.timeout
        )
        welcome_data = self._decoder.decode(welcome)
        self._session_id = welcome_data.get("session_id") or welcome_data.get("sid")
        logger.info("Reconnected! New Session ID: %s", self._session_id)

        await self._authenticate()

        for channel, sub_data in previous_subscriptions.items():
            symbols = [str(s).upper() for s in (sub_data.get("symbols") or [])]
            kwargs = sub_data.get("kwargs", {})
            await self._subscribe_channel(channel, symbols, **kwargs)
            logger.info("Re-subscribed to %s: %s", channel, symbols)

        now = time.time()
        self._last_pong_time = now
        self._last_message_at = now
        self._session_started_at = now
        self._emit("reconnected", {"session_id": self._session_id})
        logger.info("Reconnection complete")

    @property
    def is_connected(self) -> bool:
        return bool(
            self._connection
            and self._connection.is_connected
            and self._is_authenticated
        )

    @property
    def is_healthy(self) -> bool:
        if not self.is_connected:
            return False
        last = max(float(self._last_message_at or 0), float(self._last_pong_time or 0))
        if last > 0:
            stale_limit = max(float(self.client_pong_interval or 90) * 3, 180.0)
            if time.time() - last > stale_limit:
                logger.warning(
                    "WS unhealthy: no traffic for %.1fs (limit %.1fs)",
                    time.time() - last,
                    stale_limit,
                )
                return False
        return True


__all__ = ["HardenedTradingClient"]
