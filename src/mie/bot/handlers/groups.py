from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from mie.db.engine import get_session
from mie.db.repositories.channel_stats import ChannelStatsRepository
from mie.db.repositories.groups import GroupRepository

logger = logging.getLogger(__name__)

router = Router(name="groups")


@router.message(Command("addgroup"))
async def cmd_addgroup(message: Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer("Usage: /addgroup &lt;chat_id&gt;")
        return

    try:
        chat_id = int(command.args.strip())
    except ValueError:
        await message.answer("Invalid chat_id — must be an integer.")
        return

    async with get_session() as session:
        repo = GroupRepository(session)
        existing = await repo.get_by_chat_id(chat_id)
        if existing is not None:
            if existing.is_active:
                await message.answer(f"Group {chat_id} already exists (id={existing.id}).")
                return
            # Reactivate deactivated group
            await repo.update(existing.id, is_active=True)
            await message.answer(f"Group {chat_id} reactivated (id={existing.id}).")
            return
        group = await repo.create(telegram_chat_id=chat_id)

    await message.answer(f"Group {chat_id} added (id={group.id}).")


@router.message(Command("removegroup"))
async def cmd_removegroup(message: Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer("Usage: /removegroup &lt;chat_id&gt;")
        return

    try:
        chat_id = int(command.args.strip())
    except ValueError:
        await message.answer("Invalid chat_id — must be an integer.")
        return

    async with get_session() as session:
        repo = GroupRepository(session)
        group = await repo.get_by_chat_id(chat_id)
        if group is None or not group.is_active:
            await message.answer(f"Active group with chat_id {chat_id} not found.")
            return
        await repo.deactivate(group.id)

    await message.answer(f"Group {chat_id} deactivated.")


@router.message(Command("listgroups"))
async def cmd_listgroups(message: Message) -> None:
    async with get_session() as session:
        group_repo = GroupRepository(session)
        stats_repo = ChannelStatsRepository(session)
        groups = await group_repo.get_active()
        all_stats = await stats_repo.get_all_latest()

    if not groups:
        await message.answer("No active groups.")
        return

    stats_map = {s.group_id: s for s in all_stats}
    lines: list[str] = []
    for i, g in enumerate(groups, 1):
        stat = stats_map.get(g.id)
        score = f", score={stat.engagement_score:.1f}" if stat and stat.engagement_score else ""
        lines.append(f"{i}. id={g.id} | {g.title or 'N/A'} (chat_id={g.telegram_chat_id}{score})")

    await message.answer("\n".join(lines))
