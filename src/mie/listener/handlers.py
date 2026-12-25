from __future__ import annotations

import asyncio
import datetime
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError
from telethon import events

from mie.db.engine import get_session
from mie.db.repositories import MessageRepository

if TYPE_CHECKING:
    from mie.listener.client import ListenerClient

logger = logging.getLogger(__name__)

# Cap concurrent DB sessions from message handlers to avoid pool exhaustion during bursts.
# Leaves headroom in the pool for group refresh and pubsub operations.
_DB_SEMAPHORE = asyncio.Semaphore(15)


def extract_text(message: Any) -> str | None:
    """Extract text from a Telethon message, returning None for unsupported media."""
    if getattr(message, "voice", None):
        return None
    if getattr(message, "sticker", None):
        return None
    if getattr(message, "gif", None):
        return None
    if getattr(message, "video_note", None):
        return None

    text = getattr(message, "text", None)
    if text:
        return str(text)
    return None


async def on_new_message(event: Any, listener: ListenerClient) -> None:
    """Handle an incoming Telethon NewMessage event."""
    chat_id = event.chat_id
    if chat_id not in listener.active_chat_ids:
        return

    group_id = listener.get_group_id(chat_id)
    if group_id is None:
        return

    text = extract_text(event.message)
    if text is None:
        return

    # Extract sender info
    sender = await event.get_sender()
    user_id: int | None = None
    username: str | None = None
    if sender is not None:
        user_id = getattr(sender, "id", None)
        username = getattr(sender, "username", None)

    # Extract reply_to
    reply_to = getattr(event.message, "reply_to", None)
    reply_to_message_id: int | None = None
    if reply_to is not None:
        reply_to_message_id = getattr(reply_to, "reply_to_msg_id", None)

    has_media = bool(getattr(event.message, "media", None))

    try:
        async with _DB_SEMAPHORE, get_session() as session:
            repo = MessageRepository(session)
            msg = await repo.create(
                group_id=group_id,
                telegram_message_id=event.message.id,
                user_id=user_id,
                username=username,
                text=text,
                reply_to_message_id=reply_to_message_id,
                has_media=has_media,
            )
            msg_id = msg.id
    except IntegrityError:
        logger.debug("Duplicate message %d in group %d", event.message.id, group_id)
        return

    listener.last_message_at = datetime.datetime.now(datetime.UTC)

    # Dispatch Celery task (lazy import — tasks module may not exist yet)
    try:
        import importlib

        tasks = importlib.import_module("mie.tasks")
        tasks.process_message.delay(msg_id)
    except (ImportError, AttributeError):
        logger.debug("Tasks module not available, skipping dispatch for message %d", msg_id)


def register_handlers(listener: ListenerClient) -> None:
    """Register Telethon event handlers on the listener's client."""

    @listener.client.on(events.NewMessage)  # type: ignore[untyped-decorator]
    async def _handler(event: Any) -> None:
        await on_new_message(event, listener)
