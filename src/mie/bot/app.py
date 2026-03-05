from __future__ import annotations

import logging

import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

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
    async def on_startup() -> None:
        dp["settings"] = settings
        dp["redis"] = aioredis.from_url(  # type: ignore[no-untyped-call]
            settings.redis_url, decode_responses=True
        )
        logger.info("Bot started")

    @dp.shutdown()
    async def on_shutdown() -> None:
        redis_conn: aioredis.Redis = dp["redis"]
        await redis_conn.aclose()
        engine = get_engine()
        await engine.dispose()
        logger.info("Bot stopped")

    return dp
