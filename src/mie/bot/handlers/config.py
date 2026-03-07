from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from mie.bot.handlers.groups import resolve_group
from mie.db.engine import get_session
from mie.db.repositories.config import ConfigRepository
from mie.db.repositories.groups import GroupRepository
from mie.settings import get_settings

logger = logging.getLogger(__name__)

router = Router(name="config")

_THRESHOLD_KEYS = {
    "relevance": ("relevance_threshold", float),
    "max_replies": ("max_thread_replies", int),
    "max_age": ("max_message_age_hours", int),
    "min_length": ("min_message_length", int),
    "quiet_start": ("quiet_hours_start", int),
    "quiet_end": ("quiet_hours_end", int),
    "timezone": ("timezone", str),
    "daily_limit": ("daily_publish_limit", int),
    "interval": ("min_publish_interval_minutes", int),
    "delay_min": ("publish_delay_min", int),
    "delay_max": ("publish_delay_max", int),
}


_USAGE_SETLIMIT = (
    "Usage: /setlimit &lt;group&gt; &lt;N&gt;\n"
    "Examples:\n"
    "  /setlimit @groupname 10\n"
    "  /setlimit https://t.me/groupname 5\n"
    "  /setlimit -100123456 10"
)


@router.message(Command("setlimit"))
async def cmd_setlimit(message: Message, command: CommandObject) -> None:
    args = (command.args or "").strip().rsplit(maxsplit=1)
    if len(args) != 2:
        await message.answer(_USAGE_SETLIMIT)
        return

    raw_group, raw_limit = args

    try:
        limit = int(raw_limit)
    except ValueError:
        await message.answer("Limit must be an integer.")
        return

    if limit < 0:
        await message.answer("Limit must be non-negative.")
        return

    result = await resolve_group(message, raw_group)
    if result is None:
        return
    group, title = result

    async with get_session() as session:
        repo = GroupRepository(session)
        await repo.update(group.id, daily_publish_limit=limit)

    await message.answer(f"Group «{title}» daily limit set to {limit}.")


@router.message(Command("setthreshold"))
async def cmd_setthreshold(message: Message, command: CommandObject) -> None:
    args = (command.args or "").strip().split()
    if len(args) != 2:
        params = ", ".join(_THRESHOLD_KEYS)
        await message.answer(f"Usage: /setthreshold &lt;param&gt; &lt;value&gt;\nParams: {params}")
        return

    param, raw_value = args
    if param not in _THRESHOLD_KEYS:
        params = ", ".join(_THRESHOLD_KEYS)
        await message.answer(f"Unknown param '{param}'. Available: {params}")
        return

    config_key, value_type = _THRESHOLD_KEYS[param]
    try:
        value = value_type(raw_value)
    except ValueError:
        await message.answer(f"Invalid value — expected {value_type.__name__}.")
        return

    async with get_session() as session:
        repo = ConfigRepository(session)
        await repo.set(config_key, value)

    await message.answer(f"Config '{config_key}' set to {value}.")


@router.message(Command("rag"))
async def cmd_rag(message: Message, command: CommandObject) -> None:
    args = (command.args or "").strip().split()
    if not args or args[0] not in ("on", "off"):
        await message.answer("Usage: /rag on|off [group_id]")
        return

    enabled = args[0] == "on"

    if len(args) >= 2:
        try:
            group_id = int(args[1])
        except ValueError:
            await message.answer("Invalid group_id — must be an integer.")
            return
        async with get_session() as session:
            repo = GroupRepository(session)
            group = await repo.get(group_id)
            if group is None:
                await message.answer(f"Group {group_id} not found.")
                return
            await repo.update(group_id, rag_enabled=enabled)
        await message.answer(f"RAG {'enabled' if enabled else 'disabled'} for group {group_id}.")
    else:
        async with get_session() as session:
            config_repo = ConfigRepository(session)
            await config_repo.set("rag_enabled", enabled)
        await message.answer(f"RAG globally {'enabled' if enabled else 'disabled'}.")


@router.message(Command("autoanalyze"))
async def cmd_autoanalyze(message: Message, command: CommandObject) -> None:
    args = (command.args or "").strip()
    if args not in ("on", "off"):
        await message.answer("Usage: /autoanalyze on|off")
        return

    enabled = args == "on"
    async with get_session() as session:
        repo = ConfigRepository(session)
        await repo.set("auto_analyze_on_add", enabled)

    await message.answer(f"Auto-analyze {'enabled' if enabled else 'disabled'}.")


@router.message(Command("config"))
async def cmd_config(message: Message) -> None:
    settings = get_settings()
    _DEFAULTS: dict[str, object] = {
        "relevance_threshold": settings.default_relevance_threshold,
        "max_thread_replies": settings.default_max_thread_replies,
        "max_message_age_hours": settings.default_max_message_age_hours,
        "min_message_length": settings.default_min_message_length,
        "quiet_hours_start": settings.default_quiet_hours_start,
        "quiet_hours_end": settings.default_quiet_hours_end,
        "timezone": "Europe/Moscow",
        "daily_publish_limit": settings.default_daily_publish_limit,
        "min_publish_interval_minutes": settings.default_min_publish_interval_minutes,
        "publish_delay_min": settings.default_publish_delay_min,
        "publish_delay_max": settings.default_publish_delay_max,
    }

    async with get_session() as session:
        repo = ConfigRepository(session)
        lines = ["<b>Current configuration:</b>"]
        for param, (config_key, _) in _THRESHOLD_KEYS.items():
            value = await repo.get(config_key, _DEFAULTS.get(config_key))
            lines.append(f"  {param}: {value}")

    await message.answer("\n".join(lines))
