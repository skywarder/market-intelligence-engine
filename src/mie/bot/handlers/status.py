from __future__ import annotations

import datetime
import logging

import redis.asyncio as aioredis
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy import Date, cast, func, select

from mie.bot.handlers.groups import resolve_group
from mie.db.engine import get_session
from mie.db.models import Draft
from mie.db.models import Message as DBMessage
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository
from mie.settings import get_settings
from mie.tasks import analyze_channel as analyze_channel_task

logger = logging.getLogger(__name__)

router = Router(name="status")


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    today = datetime.date.today()
    settings = get_settings()

    # Listener heartbeat (independent of DB session)
    try:
        r = aioredis.from_url(settings.redis_url)
        val = await r.get("mie:listener_heartbeat")
        await r.aclose()
        listener_status = "connected" if val else "disconnected"
    except Exception:
        listener_status = "unknown"

    async with get_session() as session:
        group_repo = GroupRepository(session)
        draft_repo = DraftRepository(session)
        groups = await group_repo.get_active()
        pending = await draft_repo.get_pending()
        queued = await draft_repo.get_queued()

        # Today's message count
        msg_count_result = await session.execute(
            select(func.count())
            .select_from(DBMessage)
            .where(cast(DBMessage.created_at, Date) == today)
        )
        today_messages = msg_count_result.scalar_one()

        # Today's draft count
        draft_count_result = await session.execute(
            select(func.count()).select_from(Draft).where(cast(Draft.created_at, Date) == today)
        )
        today_drafts = draft_count_result.scalar_one()

        # Today's published count
        pub_count_result = await session.execute(
            select(func.count())
            .select_from(Draft)
            .where(
                Draft.status == "published",
                cast(Draft.published_at, Date) == today,
            )
        )
        today_published = pub_count_result.scalar_one()

        # Today's filtered count
        filtered_result = await session.execute(
            select(func.count())
            .select_from(DBMessage)
            .where(
                DBMessage.status == "filtered",
                cast(DBMessage.created_at, Date) == today,
            )
        )
        today_filtered = filtered_result.scalar_one()

    lines = [
        f"Listener: {listener_status}",
        f"Active groups: {len(groups)}",
        f"Pending drafts: {len(pending)}",
        f"Queued drafts: {len(queued)}",
        f"Today messages: {today_messages}",
        f"Today drafts: {today_drafts}",
        f"Today published: {today_published}",
        f"Today filtered: {today_filtered}",
    ]
    await message.answer("\n".join(lines))


_USAGE_ANALYZE = (
    "Usage: /analyze <group>\n"
    "Examples:\n"
    "  /analyze @groupname\n"
    "  /analyze https://t.me/groupname\n"
    "  /analyze -100123456"
)


@router.message(Command("analyze"))
async def cmd_analyze(message: Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer(_USAGE_ANALYZE)
        return

    result = await resolve_group(message, command.args.strip())
    if result is None:
        return
    group, title = result

    analyze_channel_task.delay(group.id)
    await message.answer(
        f"Analysis started for <b>{title}</b>.\n"
        "You'll receive a report when it completes."
    )
