from __future__ import annotations

from aiogram import Dispatcher

from mie.bot.handlers.approval import router as approval_router
from mie.bot.handlers.config import router as config_router
from mie.bot.handlers.groups import router as groups_router
from mie.bot.handlers.keywords import router as keywords_router
from mie.bot.handlers.queue import router as queue_router
from mie.bot.handlers.status import router as status_router


def register_handlers(dp: Dispatcher) -> None:
    dp.include_router(approval_router)
    dp.include_router(groups_router)
    dp.include_router(keywords_router)
    dp.include_router(config_router)
    dp.include_router(queue_router)
    dp.include_router(status_router)
