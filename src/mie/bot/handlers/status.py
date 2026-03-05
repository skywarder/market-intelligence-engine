from __future__ import annotations

import datetime
import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import Date, cast, func, select

from mie.db.engine import get_session
from mie.db.models import Draft
from mie.db.models import Message as DBMessage
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository

logger = logging.getLogger(__name__)

router = Router(name="status")


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    today = datetime.date.today()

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
        f"Active groups: {len(groups)}",
        f"Pending drafts: {len(pending)}",
        f"Queued drafts: {len(queued)}",
        f"Today messages: {today_messages}",
        f"Today drafts: {today_drafts}",
        f"Today published: {today_published}",
        f"Today filtered: {today_filtered}",
    ]
    await message.answer("\n".join(lines))
