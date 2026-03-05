from __future__ import annotations

import asyncio
import logging

from mie.tasks import celery_app, run_async

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, max_retries=2, default_retry_delay=30)  # type: ignore[misc]
def publish_draft(self: object, draft_id: int) -> None:
    """Re-publish draft_id to Redis mie:publish channel."""
    try:
        asyncio.run(_publish_draft(draft_id))
    except Exception as exc:
        retry = getattr(self, "retry", None)
        if retry is not None:
            raise retry(exc=exc) from exc
        raise


async def _publish_draft(draft_id: int) -> None:
    import redis.asyncio as aioredis

    from mie.settings import get_settings

    settings = get_settings()
    r = aioredis.from_url(settings.redis_url)
    try:
        await r.publish("mie:publish", str(draft_id))
    finally:
        await r.close()


@celery_app.task  # type: ignore[misc]
def edit_timeout(draft_id: int) -> None:
    """Revert draft to pending if edit not completed within 30 min."""
    run_async(_edit_timeout(draft_id))


async def _edit_timeout(draft_id: int) -> None:
    from aiogram import Bot

    from mie.db.engine import get_session
    from mie.db.repositories.drafts import DraftRepository
    from mie.settings import get_settings

    async with get_session() as session:
        repo = DraftRepository(session)
        draft = await repo.get(draft_id)
        if draft is None or draft.status != "editing":
            return  # Already handled or no longer editing
        await repo.update_status(draft_id, "pending")

    # Notify owner
    settings = get_settings()
    bot = Bot(token=settings.bot_token)
    try:
        await bot.send_message(
            settings.owner_telegram_id,
            f"Edit timeout for draft {draft_id}. Draft reverted to pending.",
        )
    except Exception:
        logger.exception("Failed to notify owner about edit timeout for draft %d", draft_id)
    finally:
        await bot.session.close()
