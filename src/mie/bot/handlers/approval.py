from __future__ import annotations

import datetime
import logging

import redis.asyncio as aioredis
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from mie.bot.keyboards import parse_approval_callback
from mie.db.engine import get_session
from mie.db.repositories.drafts import DraftRepository
from mie.outbox import events
from mie.outbox.emit import emit

logger = logging.getLogger(__name__)

router = Router(name="approval")

CHANNEL_PUBLISH = "mie:publish"

_EDIT_TIMEOUT_SECONDS = 30 * 60  # 30 minutes


class EditState(StatesGroup):
    waiting_for_text = State()


# ============================================================
# Publish
# ============================================================


@router.callback_query(F.data.startswith("publish:"))
async def on_publish(callback: CallbackQuery, redis: aioredis.Redis) -> None:
    assert callback.data is not None
    assert callback.message is not None

    try:
        _, draft_id = parse_approval_callback(callback.data)
    except ValueError:
        await callback.answer("Invalid callback data", show_alert=True)
        return

    async with get_session() as session:
        repo = DraftRepository(session)
        draft = await repo.get(draft_id)
        if draft is None or draft.status != "pending":
            await callback.answer("Draft not available", show_alert=True)
            return
        await repo.set_approval(draft_id, "publish", "queued")
        decided_at = datetime.datetime.now(datetime.UTC)
        await emit(
            session,
            events.DRAFT_DECIDED,
            events.draft_decided(draft, approval_action="publish", decided_at=decided_at),
            occurred_at=decided_at,
        )

    await redis.publish(CHANNEL_PUBLISH, str(draft_id))

    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            (callback.message.text or "") + "\n\n--- Queued for publishing ---"
        )
    await callback.answer()
    logger.info("Draft %d approved for publishing", draft_id)


# ============================================================
# Ignore
# ============================================================


@router.callback_query(F.data.startswith("ignore:"))
async def on_ignore(callback: CallbackQuery) -> None:
    assert callback.data is not None
    assert callback.message is not None

    try:
        _, draft_id = parse_approval_callback(callback.data)
    except ValueError:
        await callback.answer("Invalid callback data", show_alert=True)
        return

    async with get_session() as session:
        repo = DraftRepository(session)
        draft = await repo.get(draft_id)
        if draft is None or draft.status != "pending":
            await callback.answer("Draft not available", show_alert=True)
            return
        await repo.set_approval(draft_id, "ignore", "ignored")
        decided_at = datetime.datetime.now(datetime.UTC)
        await emit(
            session,
            events.DRAFT_DECIDED,
            events.draft_decided(draft, approval_action="ignore", decided_at=decided_at),
            occurred_at=decided_at,
        )

    if isinstance(callback.message, Message):
        await callback.message.edit_text((callback.message.text or "") + "\n\n--- Ignored ---")
    await callback.answer()
    logger.info("Draft %d ignored", draft_id)


# ============================================================
# Edit
# ============================================================


@router.callback_query(F.data.startswith("edit:"))
async def on_edit(callback: CallbackQuery, state: FSMContext) -> None:
    assert callback.data is not None
    assert callback.message is not None

    try:
        _, draft_id = parse_approval_callback(callback.data)
    except ValueError:
        await callback.answer("Invalid callback data", show_alert=True)
        return

    async with get_session() as session:
        repo = DraftRepository(session)
        draft = await repo.get(draft_id)
        if draft is None or draft.status != "pending":
            await callback.answer("Draft not available", show_alert=True)
            return
        await repo.set_approval(draft_id, "edit", "editing")

    # Dispatch Celery ETA task for edit timeout (idempotent — checks status before reverting)
    from mie.tasks.publishing import edit_timeout as edit_timeout_task

    edit_timeout_task.apply_async(args=[draft_id], countdown=_EDIT_TIMEOUT_SECONDS)

    await state.set_state(EditState.waiting_for_text)
    await state.update_data(draft_id=draft_id)

    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            (callback.message.text or "") + "\n\n--- Send corrected text within 30 min ---"
        )
    await callback.answer()
    logger.info("Draft %d: waiting for edited text", draft_id)


@router.message(EditState.waiting_for_text, F.text)
async def on_edit_text(message: Message, state: FSMContext, redis: aioredis.Redis) -> None:
    data = await state.get_data()
    draft_id: int = data["draft_id"]

    async with get_session() as session:
        repo = DraftRepository(session)
        draft = await repo.get(draft_id)
        if draft is None or draft.status != "editing":
            await message.answer("Draft is no longer available for editing.")
            await state.clear()
            return
        await repo.set_approval(draft_id, "edit", "queued", edited_text=message.text)
        decided_at = datetime.datetime.now(datetime.UTC)
        await emit(
            session,
            events.DRAFT_DECIDED,
            events.draft_decided(
                draft, approval_action="edit", decided_at=decided_at, edited_text=message.text
            ),
            occurred_at=decided_at,
        )

    await redis.publish(CHANNEL_PUBLISH, str(draft_id))

    # No need to cancel Celery ETA — the edit_timeout task is idempotent
    # (it checks draft.status == "editing" before reverting)
    await state.clear()

    await message.answer(f"Draft {draft_id} updated and queued for publishing.")
    logger.info("Draft %d edited and queued", draft_id)
