from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from mie.db.engine import get_session
from mie.db.models import Group
from mie.db.repositories.channel_stats import ChannelStatsRepository
from mie.db.repositories.config import ConfigRepository
from mie.db.repositories.groups import GroupRepository

logger = logging.getLogger(__name__)

router = Router(name="groups")

_INVITE_RE = re.compile(r"^(https?://)?(t\.me|telegram\.me)/(joinchat/|\+)")

_USAGE_ADDGROUP = (
    "Usage: /addgroup &lt;chat_id or username&gt;\n"
    "Examples:\n"
    "  /addgroup -100123456\n"
    "  /addgroup @groupname\n"
    "  /addgroup https://t.me/groupname"
)
_USAGE_REMOVEGROUP = (
    "Usage: /removegroup &lt;chat_id or username&gt;\n"
    "Examples:\n"
    "  /removegroup -100123456\n"
    "  /removegroup @groupname\n"
    "  /removegroup https://t.me/groupname"
)


def parse_group_input(raw: str) -> int | str:
    """Normalize group input to a numeric chat_id or @username.

    Accepts:
      - Numeric string: "-100123456" → int
      - @username: "@groupname" → "@groupname"
      - Bare username: "groupname" → "@groupname"
      - t.me link: "https://t.me/groupname" → "@groupname"

    Raises ValueError for invite links (t.me/+hash, t.me/joinchat/hash).
    """
    raw = raw.strip()

    # Reject invite links
    if _INVITE_RE.match(raw):
        raise ValueError(
            "Invite links are not supported. Use a public username or numeric chat_id."
        )

    # Numeric chat_id
    try:
        return int(raw)
    except ValueError:
        pass

    # t.me / telegram.me link → extract username
    if "t.me/" in raw or "telegram.me/" in raw:
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        # path is like "/groupname" or "/groupname/"
        path = parsed.path.strip("/")
        if not path:
            raise ValueError("Could not extract username from link.")
        return f"@{path}"

    # @username or bare username
    if raw.startswith("@"):
        return raw
    return f"@{raw}"


async def resolve_group(message: Message, raw: str) -> tuple[Group, str] | None:
    """Parse input, resolve via Bot API, look up in DB.

    Returns ``(group, title)`` on success.  On failure sends an error reply
    and returns ``None``.
    """
    try:
        chat_ref = parse_group_input(raw)
    except ValueError as e:
        await message.answer(str(e))
        return None

    try:
        chat = await message.bot.get_chat(chat_id=chat_ref)  # type: ignore[union-attr]
    except Exception:
        await message.answer(
            f"Cannot resolve group '{raw.strip()}'. "
            "Make sure the bot is a member of the group."
        )
        return None

    chat_id = chat.id
    title = chat.title or str(chat_id)

    async with get_session() as session:
        repo = GroupRepository(session)
        group = await repo.get_by_chat_id(chat_id)
        if group is None or not group.is_active:
            await message.answer(f"Active group with chat_id {chat_id} not found.")
            return None

    return group, title


@router.message(Command("addgroup"))
async def cmd_addgroup(message: Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer(_USAGE_ADDGROUP)
        return

    try:
        chat_ref = parse_group_input(command.args)
    except ValueError as e:
        await message.answer(str(e))
        return

    # Resolve via Bot API
    try:
        chat = await message.bot.get_chat(chat_id=chat_ref)  # type: ignore[union-attr]
    except Exception:
        await message.answer(
            f"Cannot resolve group '{command.args.strip()}'. "
            "Make sure the bot is a member of the group."
        )
        return

    chat_id = chat.id
    title = chat.title or str(chat_id)

    async with get_session() as session:
        repo = GroupRepository(session)
        existing = await repo.get_by_chat_id(chat_id)
        if existing is not None:
            if existing.is_active:
                await message.answer(
                    f"Group «{title}» already exists (id={existing.id})."
                )
                return
            # Reactivate deactivated group
            await repo.update(existing.id, is_active=True, title=title)
            group_id = existing.id
            reply = f"Group «{title}» reactivated (id={existing.id})."
        else:
            group = await repo.create(telegram_chat_id=chat_id, title=title)
            group_id = group.id
            reply = f"Group «{title}» added (id={group.id})."

        config_repo = ConfigRepository(session)
        auto_analyze = bool(await config_repo.get("auto_analyze_on_add", False))

    await message.answer(reply)

    if auto_analyze:
        from mie.tasks.analysis import analyze_channel as analyze_channel_task

        analyze_channel_task.delay(group_id)
        await message.answer("Analysis started. Results will be sent when complete.")


@router.message(Command("removegroup"))
async def cmd_removegroup(message: Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer(_USAGE_REMOVEGROUP)
        return

    result = await resolve_group(message, command.args)
    if result is None:
        return
    group, title = result

    async with get_session() as session:
        repo = GroupRepository(session)
        await repo.deactivate(group.id)

    await message.answer(f"Group «{title}» deactivated.")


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
