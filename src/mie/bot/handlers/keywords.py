from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.exc import IntegrityError

from mie.db.engine import get_session
from mie.db.repositories.blacklist import BlacklistRepository
from mie.db.repositories.keywords import KeywordRepository

logger = logging.getLogger(__name__)

router = Router(name="keywords")


@router.message(Command("keywords"))
async def cmd_keywords(message: Message, command: CommandObject) -> None:
    args = (command.args or "").strip()

    if args.startswith("add "):
        word = args[4:].strip()
        if not word:
            await message.answer("Usage: /keywords add &lt;word&gt;")
            return
        try:
            async with get_session() as session:
                repo = KeywordRepository(session)
                await repo.add(word)
        except IntegrityError:
            await message.answer(f"Keyword '{word}' already exists.")
            return
        await message.answer(f"Keyword '{word}' added.")
        return

    if args.startswith("remove "):
        word = args[7:].strip()
        if not word:
            await message.answer("Usage: /keywords remove &lt;word&gt;")
            return
        async with get_session() as session:
            repo = KeywordRepository(session)
            await repo.remove(word)
        await message.answer(f"Keyword '{word}' removed.")
        return

    # Default: list keywords
    async with get_session() as session:
        repo = KeywordRepository(session)
        words = await repo.get_active()

    if not words:
        await message.answer("No active keywords.")
        return
    await message.answer(", ".join(words))


@router.message(Command("blacklist"))
async def cmd_blacklist(message: Message, command: CommandObject) -> None:
    args = (command.args or "").strip()

    if args.startswith("add "):
        parts = args[4:].strip().split(maxsplit=1)
        if not parts:
            await message.answer("Usage: /blacklist add &lt;user_id&gt; [reason]")
            return
        try:
            user_id = int(parts[0])
        except ValueError:
            await message.answer("Invalid user_id — must be an integer.")
            return
        reason = parts[1] if len(parts) > 1 else None
        try:
            async with get_session() as session:
                repo = BlacklistRepository(session)
                await repo.add(user_id, reason)
        except IntegrityError:
            await message.answer(f"User {user_id} is already blacklisted.")
            return
        await message.answer(f"User {user_id} blacklisted.")
        return

    if args.startswith("remove "):
        raw = args[7:].strip()
        try:
            user_id = int(raw)
        except ValueError:
            await message.answer("Invalid user_id — must be an integer.")
            return
        async with get_session() as session:
            repo = BlacklistRepository(session)
            await repo.remove(user_id)
        await message.answer(f"User {user_id} removed from blacklist.")
        return

    await message.answer(
        "Usage:\n/blacklist add &lt;user_id&gt; [reason]\n/blacklist remove &lt;user_id&gt;"
    )
