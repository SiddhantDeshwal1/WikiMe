"""Best-effort, payload-free Redis wake publisher for dormant background workers."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import redis.asyncio as redis_async
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

WAKE_CHANNEL_OUTBOX = "wikime:wake:outbox"
WAKE_CHANNEL_KNOWLEDGE = "wikime:wake:knowledge"
_WAKE_PAYLOAD = "1"


async def publish_wake_signal(
    redis_url: str,
    channel: str,
    *,
    enabled: bool = True,
    redis_client: Any = None,
    timeout_seconds: float = 0.5,
) -> bool:
    """Publish a payload-free ``'1'`` wake signal to ``channel`` after DB commit.

    Never raises or stores durable payloads in Redis: if Redis is unconfigured or
    unreachable, logs a structured warning and returns ``False`` so committed
    PostgreSQL rows remain intact for scheduled recovery.
    """
    if not enabled:
        return False

    cleaned_url = (redis_url or "").strip()
    if redis_client is None and not cleaned_url:
        return False

    client = redis_client
    owns_client = False
    try:
        if client is None:
            client = redis_async.from_url(
                cleaned_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=timeout_seconds,
                socket_timeout=timeout_seconds,
            )
            owns_client = True

        await asyncio.wait_for(
            client.publish(channel, _WAKE_PAYLOAD),
            timeout=timeout_seconds,
        )
        return True
    except (RedisError, OSError, TimeoutError, ValueError, RuntimeError) as exc:
        logger.warning(
            "wake_signal_publish_failed %s",
            json.dumps(
                {
                    "event": "wake_signal_publish_failed",
                    "channel": channel,
                    "error_type": exc.__class__.__name__,
                },
                sort_keys=True,
            ),
        )
        return False
    finally:
        if owns_client and client is not None:
            try:
                if hasattr(client, "aclose"):
                    await client.aclose()
                elif hasattr(client, "close"):
                    await client.close()
            except (RedisError, OSError):
                logger.debug("Ignoring wake publisher Redis close error", exc_info=True)
