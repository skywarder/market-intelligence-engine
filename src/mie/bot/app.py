from __future__ import annotations

import logging

import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import BotCommand

from mie.bot.handlers import register_handlers
from mie.bot.middleware import OwnerAuthMiddleware
from mie.db.engine import get_engine
from mie.settings import Settings

logger = logging.getLogger(__name__)


def create_bot(settings: Settings) -> Bot:
    return Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode="HTML"),
    )


def create_dispatcher(settings: Settings) -> Dispatcher:
    dp = Dispatcher()

    # Auth middleware — silently drops non-owner events
    auth = OwnerAuthMiddleware(settings.owner_telegram_id)
    dp.message.middleware(auth)
    dp.callback_query.middleware(auth)

    # Register all handler routers
    register_handlers(dp)

    @dp.startup()
    async def on_startup(bot: Bot) -> None:
        dp["settings"] = settings
        dp["redis"] = aioredis.from_url(  # type: ignore[no-untyped-call]
            settings.redis_url, decode_responses=True
        )
        await bot.set_my_commands([
            BotCommand(command="status",       description="Состояние системы и статистика"),
            BotCommand(command="queue",        description="Очередь черновиков"),
            BotCommand(command="listgroups",   description="Список отслеживаемых групп"),
            BotCommand(command="addgroup",     description="Добавить группу: @username, chat_id или t.me/..."),
            BotCommand(command="removegroup",  description="Удалить группу: @username, chat_id или t.me/..."),
            BotCommand(command="keywords",     description="Ключевые слова (add/remove/list)"),
            BotCommand(command="blacklist",    description="Чёрный список (add/remove)"),
            BotCommand(command="config",       description="Текущая конфигурация"),
            BotCommand(command="setlimit",     description="Лимит в день: <группа> <N>"),
            BotCommand(command="setthreshold", description="Настроить порог: <param> <value>"),
            BotCommand(command="rag",          description="Включить/выключить RAG: on|off [group_id]"),
            BotCommand(command="autoanalyze",  description="Авто-анализ: on|off"),
            BotCommand(command="analyze",      description="Анализ канала: @username, chat_id или t.me/..."),
        ])
        logger.info("Bot started")

    @dp.shutdown()
    async def on_shutdown() -> None:
        redis_conn: aioredis.Redis = dp["redis"]
        await redis_conn.aclose()
        engine = get_engine()
        await engine.dispose()
        logger.info("Bot stopped")

    return dp
