from __future__ import annotations

import asyncio
import contextlib
import datetime
import logging
import random
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession
from telethon.errors import ChatWriteForbiddenError, FloodWaitError

from mie.db.engine import get_session
from mie.db.models import Draft
from mie.db.repositories import DraftRepository, MessageRepository
from mie.outbox import events
from mie.outbox.emit import emit
from mie.publisher import RateLimiter
from mie.settings import Settings

if TYPE_CHECKING:
    from mie.listener.client import ListenerClient

logger = logging.getLogger(__name__)

_DRAINER_INTERVAL = 60  # seconds


async def _emit_failed(session: AsyncSession, draft: Draft, error: str) -> None:
    """Enqueue ``draft.failed``, best effort: an outbox error must not abort the drain loop."""
    try:
        async with session.begin_nested():
            await emit(
                session,
                events.DRAFT_FAILED,
                events.draft_failed(draft, error=error),
                event_id=events.draft_failed_event_id(draft.id, error),
            )
    except Exception:
        logger.exception("Failed to enqueue draft.failed for draft %d", draft.id)


async def _emit_published(
    session: AsyncSession, draft: Draft, text: str, chat_id: int, sent: object
) -> None:
    """Enqueue ``draft.published`` without ever rolling back the published state.

    The reply is already in the chat: losing ``set_published`` would make the drainer post it
    again, so an outbox failure is confined to a savepoint and only logged.
    """
    sent_id = getattr(sent, "id", None)
    url = events.message_url(chat_id, sent_id) if isinstance(sent_id, int) else None
    published_at = datetime.datetime.now(datetime.UTC)
    try:
        async with session.begin_nested():
            await emit(
                session,
                events.DRAFT_PUBLISHED,
                events.draft_published(
                    draft,
                    published_text=text,
                    published_at=published_at,
                    reply_message_url=url,
                ),
                occurred_at=published_at,
            )
    except Exception:
        logger.exception("Failed to enqueue draft.published for draft %d", draft.id)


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
            await _emit_failed(session, draft, "source message not found")
            return False

        # Determine text to send
        text = draft.edited_text or draft.generated_text

        # Resolve chat_id
        chat_id = listener.get_chat_id(message.group_id)
        if chat_id is None:
            logger.warning("No chat_id for group %d", message.group_id)
            await _emit_failed(session, draft, f"no chat_id for group {message.group_id}")
            return False

        # Random delay before publishing
        delay = random.randint(
            settings.default_publish_delay_min, settings.default_publish_delay_max
        )
        await asyncio.sleep(delay)

        try:
            sent = await listener.client.send_message(
                entity=chat_id,
                message=text,
                reply_to=message.telegram_message_id,
            )
        except FloodWaitError as e:
            logger.warning("FloodWait %ds for draft %d, staying queued", e.seconds, draft_id)
            listener.flood_wait_until = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
                seconds=e.seconds
            )
            return False
        except ChatWriteForbiddenError:
            await listener.alert_owner(f"Cannot write to group {message.group_id} (forbidden).")
            await _emit_failed(
                session,
                draft,
                f"ChatWriteForbiddenError: cannot write to group {message.group_id}",
            )
            return False

        await draft_repo.set_published(draft_id, text)
        await _emit_published(session, draft, text, chat_id, sent)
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
