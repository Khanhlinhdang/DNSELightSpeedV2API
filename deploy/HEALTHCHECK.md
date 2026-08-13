# Healthcheck

Watch `health.json` freshness. Stale means the heartbeat loop is dead (process hung, lock held, or host down).

TTL: `3 * heartbeat_seconds` (default heartbeat 30s → 90s).

```bash
python -m dnse_auto_bot.ops.watch_health
python -m dnse_auto_bot.ops.watch_health /path/to/runtime/health.json
```

Exit codes:

| Code | Meaning |
|------|---------|
| 0 | `ts` is fresh |
| 2 | missing, unreadable, or older than TTL |

Optional Telegram critical `stale_health` when `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set.

Docker: the image `HEALTHCHECK` runs the same module against the runtime volume.

Cron example:

```cron
* * * * * python -m dnse_auto_bot.ops.watch_health >> /var/log/dnse-health.log 2>&1
```
