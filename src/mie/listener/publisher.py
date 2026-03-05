from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from typing import TYPE_CHECKING

from telethon.errors import ChatWriteForbiddenError, FloodWaitError

from mie.db.engine import get_session
from mie.db.repositories import DraftRepository, MessageRepository
from mie.publisher import RateLimiter
from mie.settings import Settings

if TYPE_CHECKING:
    from mie.listener.client import ListenerClient

logger = logging.getLogger(__name__)

_DRAINER_INTERVAL = 60  # seconds


async def send_draft(
    *,
    listener: ListenerClient,
    draft_id: int,
    settings: Settings,
) -> bool:
    """Publish a single draft to Telegram. Returns True on success."""
    async with get_session() as session:
        draft_repo = DraftRepository(session)
        msg_repo = MessageRepository(session)

        draft = await draft_repo.get(draft_id)
        if draft is None:
            logger.warning("Draft %d not found", draft_id)
            return False

        message = await msg_repo.get(draft.message_id)
        if message is None:
            logger.warning("Message %d not found for draft %d", draft.message_id, draft_id)
            return False

        # Determine text to send
        text = draft.edited_text or draft.generated_text

        # Resolve chat_id
        chat_id = listener.get_chat_id(message.group_id)
        if chat_id is None:
            logger.warning("No chat_id for group %d", message.group_id)
            return False

        # Random delay before publishing
        delay = random.randint(
            settings.default_publish_delay_min, settings.default_publish_delay_max
        )
        await asyncio.sleep(delay)

        try:
            await listener.client.send_message(
                entity=chat_id,
                message=text,
                reply_to=message.telegram_message_id,
            )
        except FloodWaitError as e:
            logger.warning("FloodWait %ds for draft %d, staying queued", e.seconds, draft_id)
            return False
        except ChatWriteForbiddenError:
            await listener.alert_owner(f"Cannot write to group {message.group_id} (forbidden).")
            return False

        await draft_repo.set_published(draft_id, text)
        logger.info("Published draft %d to group %d", draft_id, message.group_id)
        return True


class QueueDrainer:
    """Periodically drains queued drafts for publishing."""

    def __init__(
        self,
        listener: ListenerClient,
        settings: Settings,
        rate_limiter: RateLimiter,
    ) -> None:
        self._listener = listener
        self._settings = settings
        self._rate_limiter = rate_limiter
        self._task: asyncio.Task[None] | None = None

    async def _drain_once(self) -> None:
        async with get_session() as session:
            draft_repo = DraftRepository(session)
            queued = await draft_repo.get_queued()

        for draft in queued:
            # Re-check status to prevent double-publish
            async with get_session() as session:
                fresh = await DraftRepository(session).get(draft.id)
                if fresh is None or fresh.status != "queued":
                    continue
                message = await MessageRepository(session).get(fresh.message_id)
                if message is None:
                    logger.warning("Message %d not found for draft %d", fresh.message_id, draft.id)
                    continue

            allowed, reason = await self._rate_limiter.can_publish(message.group_id)
            if not allowed:
                logger.debug("Rate limited draft %d: %s", draft.id, reason)
                continue

            await send_draft(
                listener=self._listener,
                draft_id=draft.id,
                settings=self._settings,
            )

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(_DRAINER_INTERVAL)
                await self._drain_once()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Queue drainer error")

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
