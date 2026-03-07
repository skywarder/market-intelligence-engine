from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import TYPE_CHECKING

import redis.asyncio as aioredis
from telethon.errors import FloodWaitError

from mie.db.engine import get_session
from mie.db.repositories import DraftRepository, MessageRepository
from mie.listener.publisher import send_draft
from mie.publisher import RateLimiter
from mie.settings import Settings

if TYPE_CHECKING:
    from mie.listener.client import ListenerClient

logger = logging.getLogger(__name__)

CHANNEL_PUBLISH = "mie:publish"
CHANNEL_BACKFILL = "mie:backfill"
CHANNEL_BACKFILL_DONE = "mie:backfill_done"

_BACKFILL_LIMIT = 10_000
_BACKFILL_DAYS = 30


class PubSubSubscriber:
    """Subscribes to Redis pub/sub channels for publish and backfill commands."""

    def __init__(
        self,
        listener: ListenerClient,
        settings: Settings,
        rate_limiter: RateLimiter,
    ) -> None:
        self._listener = listener
        self._settings = settings
        self._rate_limiter = rate_limiter
        self._redis: aioredis.Redis = aioredis.from_url(settings.redis_url)  # type: ignore[no-untyped-call]
        self._task: asyncio.Task[None] | None = None

    async def _handle_publish(self, data: str) -> None:
        """Handle a publish request: look up draft and send it."""
        try:
            draft_id = int(data)
        except (ValueError, TypeError):
            logger.warning("Invalid draft_id in publish message: %s", data)
            return

        # Check rate limiter
        async with get_session() as session:
            draft_repo = DraftRepository(session)
            msg_repo = MessageRepository(session)
            draft = await draft_repo.get(draft_id)
            if draft is None:
                logger.warning("Draft %d not found for publish", draft_id)
                return
            message = await msg_repo.get(draft.message_id)
            if message is None:
                logger.warning("Message not found for draft %d", draft_id)
                return

        allowed, reason = await self._rate_limiter.can_publish(message.group_id)
        if not allowed:
            logger.info("Rate limited draft %d: %s", draft_id, reason)
            return

        await send_draft(
            listener=self._listener,
            draft_id=draft_id,
            settings=self._settings,
        )

    async def _handle_backfill(self, data: str) -> None:
        """Handle a backfill request: download history for a group."""
        try:
            payload = json.loads(data)
            group_id: int = payload["group_id"]
            task_id: str = payload["task_id"]
        except (json.JSONDecodeError, KeyError, TypeError):
            logger.warning("Invalid backfill message: %s", data)
            return

        chat_id = self._listener.get_chat_id(group_id)
        if chat_id is None:
            logger.warning("No chat_id for group %d in backfill", group_id)
            await self._redis.publish(
                CHANNEL_BACKFILL_DONE,
                json.dumps({"group_id": group_id, "task_id": task_id, "count": 0}),
            )
            return

        import datetime

        min_date = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=_BACKFILL_DAYS)
        count = 0

        try:
            async for msg in self._listener.client.iter_messages(
                chat_id, limit=_BACKFILL_LIMIT, offset_date=None
            ):
                if msg.date and msg.date < min_date:
                    break

                text = getattr(msg, "text", None) or None
                sender_id: int | None = getattr(msg, "sender_id", None)
                reply_to = getattr(msg, "reply_to", None)
                reply_to_msg_id: int | None = (
                    getattr(reply_to, "reply_to_msg_id", None) if reply_to else None
                )

                try:
                    async with get_session() as session:
                        repo = MessageRepository(session)
                        await repo.create(
                            group_id=group_id,
                            telegram_message_id=msg.id,
                            user_id=sender_id,
                            text=text,
                            reply_to_message_id=reply_to_msg_id,
                            has_media=bool(getattr(msg, "media", None)),
                            created_at=msg.date,
                        )
                        # Set status to backfill to avoid triggering pipeline
                        await repo.update_status(
                            (await repo.get_by_telegram_id(group_id, msg.id)).id,  # type: ignore[union-attr]
                            "backfill",
                        )
                    count += 1
                    if count % 500 == 0:
                        logger.info("Backfill group %d: %d messages", group_id, count)
                except Exception:
                    # Duplicates or other DB errors — skip
                    pass

        except FloodWaitError as e:
            logger.warning("FloodWait %ds during backfill of group %d", e.seconds, group_id)
            await asyncio.sleep(e.seconds)

        logger.info("Backfill complete for group %d: %d messages", group_id, count)
        await self._redis.publish(
            CHANNEL_BACKFILL_DONE,
            json.dumps({"group_id": group_id, "task_id": task_id, "count": count}),
        )

    async def _listen(self) -> None:
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(CHANNEL_PUBLISH, CHANNEL_BACKFILL)
        try:
            async for raw_message in pubsub.listen():
                if raw_message["type"] != "message":
                    continue
                channel = raw_message["channel"]
                if isinstance(channel, bytes):
                    channel = channel.decode()
                data = raw_message["data"]
                if isinstance(data, bytes):
                    data = data.decode()

                if channel == CHANNEL_PUBLISH:
                    await self._handle_publish(data)
                elif channel == CHANNEL_BACKFILL:
                    await self._handle_backfill(data)
        except asyncio.CancelledError:
            await pubsub.unsubscribe()
            await pubsub.close()
            raise

    async def start(self) -> None:
        self._task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self._redis.close()
