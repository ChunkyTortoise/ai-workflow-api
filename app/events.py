"""Run event log in Redis, read by the SSE stream."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import redis.asyncio as aioredis


def log_key(run_id: str) -> str:
    return f"run:{run_id}:log"


# Event logs expire an hour after the last event so reconnecting clients can
# still fetch recent history without growing Redis unbounded.
LOG_TTL_SECONDS = 3600


async def publish_event(
    redis: aioredis.Redis,
    run_id: str,
    event: dict[str, Any],
) -> None:
    """Append an event to the run's log.

    The log lets a client that connects after a step (or after a fast run has
    already completed) still receive the full event history.
    """
    event.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
    event.setdefault("run_id", run_id)
    key = log_key(run_id)
    await redis.rpush(key, json.dumps(event))  # type: ignore[misc]
    await redis.expire(key, LOG_TTL_SECONDS)
