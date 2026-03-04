from __future__ import annotations

import asyncio
import json
import logging
import uuid

import redis.asyncio as aioredis

from mie.settings import Settings

logger = logging.getLogger(__name__)

CHANNEL_BACKFILL = "mie:backfill"
CHANNEL_BACKFILL_DONE = "mie:backfill_done"


class BackfillRequester:
    """Publishes a backfill request to Redis and waits for the done signal."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def request_and_wait(self, group_id: int, timeout: float = 900) -> int:
        """Request backfill for a group and wait for completion.

        Returns the number of messages downloaded.
        Raises TimeoutError if the listener doesn't respond within *timeout* seconds.
        """
        task_id = uuid.uuid4().hex
        redis: aioredis.Redis = aioredis.from_url(self._settings.redis_url)  # type: ignore[no-untyped-call]
        try:
            pubsub = redis.pubsub()
            # Subscribe BEFORE publishing to avoid race condition
            await pubsub.subscribe(CHANNEL_BACKFILL_DONE)

            payload = json.dumps({"group_id": group_id, "task_id": task_id})
            await redis.publish(CHANNEL_BACKFILL, payload)
            logger.info("Backfill requested for group %d (task %s)", group_id, task_id)

            return await asyncio.wait_for(
                self._wait_for_completion(pubsub, task_id),
                timeout=timeout,
            )
        finally:
            await pubsub.unsubscribe(CHANNEL_BACKFILL_DONE)
            await pubsub.close()
            await redis.close()

    async def _wait_for_completion(self, pubsub: aioredis.client.PubSub, task_id: str) -> int:
        async for raw_message in pubsub.listen():
            if raw_message["type"] != "message":
                continue
            data = raw_message["data"]
            if isinstance(data, bytes):
                data = data.decode()
            try:
                payload = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                continue
            if payload.get("task_id") == task_id:
                count: int = payload.get("count", 0)
                logger.info("Backfill done (task %s): %d messages", task_id, count)
                return count
        return 0  # pragma: no cover
