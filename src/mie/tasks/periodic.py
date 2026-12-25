from __future__ import annotations

import asyncio
import logging

from celery.schedules import crontab

from mie.tasks import celery_app, run_async

logger = logging.getLogger(__name__)

celery_app.conf.beat_schedule = {
    "weekly-reanalysis": {
        "task": "mie.tasks.analysis.reanalyze_all_channels",
        "schedule": crontab(day_of_week=1, hour=3, minute=0),
    },
    "daily-dlq-report": {
        "task": "mie.tasks.periodic.report_dlq_size",
        "schedule": crontab(hour=9, minute=0),
    },
    "daily-stats-summary": {
        "task": "mie.tasks.periodic.daily_stats_summary",
        "schedule": crontab(hour=21, minute=0),
    },
    "deliver-outbound-events": {
        "task": "mie.tasks.outbox.deliver_outbound_events",
        "schedule": 15.0,
        # Do not let runs pile up while the solo worker is busy
        "options": {"expires": 15},
    },
}


@celery_app.task  # type: ignore[misc]
def report_dlq_size() -> None:
    run_async(_report_dlq_size())


async def _report_dlq_size() -> None:
    import redis.asyncio as aioredis
    from aiogram import Bot

    from mie.settings import get_settings
    from mie.tasks import DLQ_KEY

    settings = get_settings()
    r = aioredis.from_url(settings.redis_url)
    try:
        size = await r.llen(DLQ_KEY)
    finally:
        await r.close()

    dead = await _count_dead_events() if settings.leadgen_events_url else 0

    lines = []
    if size > 0:
        lines.append(f"DLQ has {size} failed task(s). Run /status for details.")
    if dead > 0:
        lines.append(f"{dead} LeadGen event(s) are dead (outbound_events).")

    if lines:
        bot = Bot(token=settings.bot_token)
        try:
            await bot.send_message(settings.owner_telegram_id, "\n".join(lines))
        finally:
            await bot.session.close()


async def _count_dead_events() -> int:
    from mie.db.engine import get_session
    from mie.db.repositories.outbound_events import OutboundEventRepository

    try:
        async with get_session() as session:
            return await OutboundEventRepository(session).count_dead()
    except Exception:
        logger.exception("Failed to count dead outbound events")
        return 0


@celery_app.task  # type: ignore[misc]
def daily_stats_summary() -> None:
    run_async(_daily_stats_summary())


async def _daily_stats_summary() -> None:
    import datetime

    from aiogram import Bot
    from sqlalchemy import Date, cast, func, select

    from mie.db.engine import get_session
    from mie.db.models import Draft
    from mie.db.models import Message as DBMessage
    from mie.db.repositories.groups import GroupRepository
    from mie.settings import get_settings

    today = datetime.date.today()

    async with get_session() as session:
        groups = await GroupRepository(session).get_active()

        msg_count = (
            await session.execute(
                select(func.count())
                .select_from(DBMessage)
                .where(cast(DBMessage.created_at, Date) == today)
            )
        ).scalar_one()

        draft_count = (
            await session.execute(
                select(func.count())
                .select_from(Draft)
                .where(cast(Draft.created_at, Date) == today)
            )
        ).scalar_one()

        pub_count = (
            await session.execute(
                select(func.count())
                .select_from(Draft)
                .where(
                    Draft.status == "published",
                    cast(Draft.published_at, Date) == today,
                )
            )
        ).scalar_one()

        filtered_count = (
            await session.execute(
                select(func.count())
                .select_from(DBMessage)
                .where(
                    DBMessage.status == "filtered",
                    cast(DBMessage.created_at, Date) == today,
                )
            )
        ).scalar_one()

    text = (
        f"Daily summary ({today}):\n"
        f"Active groups: {len(groups)}\n"
        f"Messages processed: {msg_count}\n"
        f"Drafts generated: {draft_count}\n"
        f"Published: {pub_count}\n"
        f"Filtered: {filtered_count}"
    )

    settings = get_settings()
    bot = Bot(token=settings.bot_token)
    try:
        await bot.send_message(settings.owner_telegram_id, text)
    finally:
        await bot.session.close()
