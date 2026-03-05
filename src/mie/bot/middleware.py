from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject


class OwnerAuthMiddleware(BaseMiddleware):
    """Silently drops all events not originating from the bot owner."""

    def __init__(self, owner_telegram_id: int) -> None:
        self.owner_id = owner_telegram_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = None
        if isinstance(event, (Message, CallbackQuery)):
            user = event.from_user

        if user is None or user.id != self.owner_id:
            return None

        return await handler(event, data)
