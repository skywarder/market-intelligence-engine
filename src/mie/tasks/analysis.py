from __future__ import annotations

import asyncio
import logging

from mie.tasks import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, max_retries=1, time_limit=1200)  # type: ignore[misc]
def analyze_channel(self: object, group_id: int, skip_backfill: bool = False) -> None:
    try:
        asyncio.run(_analyze_channel(group_id, skip_backfill))
    except Exception as exc:
        retry = getattr(self, "retry", None)
        if retry is not None:
            raise retry(exc=exc) from exc
        raise


async def _analyze_channel(group_id: int, skip_backfill: bool) -> None:
    from mie.analyzer.orchestrator import analyze_channel as orchestrator_analyze

    await orchestrator_analyze(group_id, skip_backfill=skip_backfill)


@celery_app.task  # type: ignore[misc]
def reanalyze_all_channels() -> None:
    asyncio.run(_reanalyze_all())


async def _reanalyze_all() -> None:
    from mie.db.engine import get_session
    from mie.db.repositories.groups import GroupRepository

    async with get_session() as session:
        groups = await GroupRepository(session).get_active()

    for i, group in enumerate(groups):
        analyze_channel.apply_async(args=[group.id], countdown=i * 120)

    logger.info("Dispatched re-analysis for %d groups", len(groups))
