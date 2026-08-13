FROM python:3.11-slim

WORKDIR /app

COPY dnse_auto_bot /app/dnse_auto_bot
COPY dnse_sdk /app/dnse_sdk

ENV PYTHONPATH=/app
ENV BOT_CONFIG=/app/dnse_auto_bot/configs/default.json
ENV PYTHONUNBUFFERED=1

VOLUME ["/app/dnse_auto_bot/runtime"]

HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
  CMD python -m dnse_auto_bot.ops.watch_health /app/dnse_auto_bot/runtime/health.json

CMD ["python", "-m", "dnse_auto_bot", "forever"]
