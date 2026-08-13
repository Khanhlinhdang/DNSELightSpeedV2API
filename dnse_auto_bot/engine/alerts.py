#!/usr/bin/env python3
"""Alert bus — log + optional Telegram / Discord with dedupe cooldown.

Network posts run on a daemon worker thread so ``emit`` never blocks the
eval / reconcile loops.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class AlertBus:
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = config or {}
        tg = cfg.get("telegram") or {}
        self.telegram_token = tg.get("bot_token") or cfg.get("telegram_bot_token")
        self.telegram_chat = tg.get("chat_id") or cfg.get("telegram_chat_id")
        self.discord_webhook = cfg.get("discord_webhook") or cfg.get("discord_webhook_url")
        self.enabled = bool(cfg.get("enabled", True))
        self.min_level = str(cfg.get("min_level") or "info").lower()
        self.cooldown_seconds = float(cfg.get("cooldown_seconds") or 60)
        self.max_queue = int(cfg.get("max_queue") or 64)
        self.quiet_hours = str(cfg.get("quiet_hours") or tg.get("quiet_hours") or "").strip()
        self.commands_enabled = bool(cfg.get("commands", True))
        self._update_offset = 0
        self._level_rank = {"debug": 0, "info": 1, "warning": 2, "error": 3, "critical": 4}
        self._last_sent: Dict[str, float] = {}
        self._queue: queue.Queue = queue.Queue(maxsize=max(8, self.max_queue))
        self._dropped = 0
        self._worker = threading.Thread(target=self._worker_loop, name="alert_bus", daemon=True)
        self._worker.start()

    def in_quiet_hours(self, now: Optional[datetime] = None) -> bool:
        spec = self.quiet_hours
        if not spec or "-" not in spec:
            return False
        try:
            start_s, end_s = spec.split("-", 1)

            def _parse(part: str) -> int:
                hh, mm = part.strip().split(":")
                return int(hh) * 60 + int(mm)

            start = _parse(start_s)
            end = _parse(end_s)
        except Exception:
            return False
        now = now or datetime.now()
        cur = now.hour * 60 + now.minute
        if start <= end:
            return start <= cur < end
        return cur >= start or cur < end

    def _quiet_blocks(self, level: str) -> bool:
        if not self.in_quiet_hours():
            return False
        return self._level_rank.get(level, 1) <= self._level_rank["info"]

    def _allowed(self, level: str) -> bool:
        return self._level_rank.get(level, 1) >= self._level_rank.get(self.min_level, 1)

    def _dedupe_key(self, event: str, level: str, payload: Dict[str, Any]) -> str:
        return f"{level}|{event}|{payload.get('symbol','')}|{payload.get('reason','')}|{payload.get('error','')}"

    def emit(self, event: str, *, level: str = "info", **payload: Any) -> None:
        level = level.lower()
        msg = f"[{level.upper()}] {event} " + json.dumps(payload, ensure_ascii=False, default=str)
        if level in {"error", "critical"}:
            logger.error("%s %s", event, payload)
        elif level == "warning":
            logger.warning("%s %s", event, payload)
        else:
            logger.info("%s %s", event, payload)
        if not self.enabled or not self._allowed(level):
            return
        if self._quiet_blocks(level):
            return
        key = self._dedupe_key(event, level, payload)
        now = time.time()
        last = self._last_sent.get(key, 0.0)
        if now - last < self.cooldown_seconds:
            return
        self._last_sent[key] = now
        if not (self.telegram_token and self.telegram_chat) and not self.discord_webhook:
            return
        item = (msg, bool(self.telegram_token and self.telegram_chat), bool(self.discord_webhook))
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self._dropped += 1
            # Coalesce: drop oldest then enqueue latest.
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                pass

    def daily_summary(self, metrics: Dict[str, Any], **extra: Any) -> None:
        self.emit("daily_summary", level="info", **metrics, **extra)

    def _worker_loop(self) -> None:
        while True:
            try:
                msg, do_tg, do_dc = self._queue.get()
            except Exception:
                continue
            try:
                if do_tg:
                    self._post_telegram(msg[:3500])
                if do_dc:
                    self._post_discord(msg[:1900])
            except Exception as exc:
                logger.warning("alert worker error: %s", exc)

    def poll_updates(self, *, timeout: int = 0) -> List[Dict[str, Any]]:
        """Fetch inbound Telegram commands. Only messages from configured chat_id are returned."""
        if not (self.telegram_token and self.telegram_chat and self.commands_enabled):
            return []
        url = (
            f"https://api.telegram.org/bot{self.telegram_token}/getUpdates"
            f"?timeout={int(timeout)}&offset={int(self._update_offset)}"
        )
        try:
            with urllib.request.urlopen(url, timeout=max(8, int(timeout) + 5)) as resp:
                payload = json.loads(resp.read().decode("utf-8") or "{}")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            logger.warning("telegram getUpdates failed: %s", exc)
            return []
        out: List[Dict[str, Any]] = []
        for upd in payload.get("result") or []:
            uid = int(upd.get("update_id") or 0)
            if uid >= self._update_offset:
                self._update_offset = uid + 1
            msg = upd.get("message") or upd.get("edited_message") or {}
            chat = msg.get("chat") or {}
            chat_id = chat.get("id")
            if str(chat_id) != str(self.telegram_chat):
                continue
            text = str(msg.get("text") or "").strip()
            if text:
                out.append({"chat_id": chat_id, "text": text, "update_id": uid})
        return out

    def _post_telegram(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{self.telegram_token}/sendMessage"
        body = json.dumps({"chat_id": self.telegram_chat, "text": text}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
        except (urllib.error.URLError, TimeoutError) as exc:
            logger.warning("telegram alert failed: %s", exc)

    def _post_discord(self, text: str) -> None:
        body = json.dumps({"content": text}).encode("utf-8")
        req = urllib.request.Request(
            self.discord_webhook,
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
        except (urllib.error.URLError, TimeoutError) as exc:
            logger.warning("discord alert failed: %s", exc)

    def stats(self) -> Dict[str, Any]:
        return {"queued": self._queue.qsize(), "dropped": self._dropped}
