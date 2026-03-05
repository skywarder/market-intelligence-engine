from __future__ import annotations

import logging

import redis.asyncio as aioredis
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from mie.db.engine import get_session
from mie.db.repositories.drafts import DraftRepository

logger = logging.getLogger(__name__)

router = Router(name="queue")

CHANNEL_PUBLISH = "mie:publish"


class QueueClearState(StatesGroup):
    confirm = State()


@router.message(Command("queue"))
async def cmd_queue(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    redis: aioredis.Redis,
) -> None:
    args = (command.args or "").strip()

    if args == "flush":
        await _queue_flush(message, redis)
        return

    if args == "clear":
        await _queue_clear_start(message, state)
        return

    # Default: show queue status
    async with get_session() as session:
        repo = DraftRepository(session)
        queued = await repo.get_queued()
        pending = await repo.get_pending()

    lines = [f"Queued: {len(queued)}, Pending: {len(pending)}"]
    items = queued[:10]
    for d in items:
        text_preview = (d.edited_text or d.generated_text)[:60]
        lines.append(f"  #{d.id}: {text_preview}...")
    if len(queued) > 10:
        lines.append(f"  ... and {len(queued) - 10} more")

    await message.answer("\n".join(lines))


async def _queue_flush(message: Message, redis: aioredis.Redis) -> None:
    async with get_session() as session:
        repo = DraftRepository(session)
        queued = await repo.get_queued()

    if not queued:
        await message.answer("No queued drafts to flush.")
        return

    for draft in queued:
        await redis.publish(CHANNEL_PUBLISH, str(draft.id))

    await message.answer(f"Flushed {len(queued)} drafts to publish channel.")


async def _queue_clear_start(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        repo = DraftRepository(session)
        queued = await repo.get_queued()

    if not queued:
        await message.answer("No queued drafts to clear.")
        return

    await state.set_state(QueueClearState.confirm)
    await message.answer(f"This will ignore {len(queued)} queued drafts. Send 'yes' to confirm.")


@router.message(QueueClearState.confirm, F.text.lower() == "yes")
async def cmd_queue_clear_confirm(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        repo = DraftRepository(session)
        queued = await repo.get_queued()
        for draft in queued:
            await repo.update_status(draft.id, "ignored")

    await state.clear()
    await message.answer(f"Cleared {len(queued)} drafts.")


@router.message(QueueClearState.confirm)
async def cmd_queue_clear_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Queue clear cancelled.")
