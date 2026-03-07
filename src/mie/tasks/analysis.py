from __future__ import annotations

import json
import logging
import os
import time

import redis as sync_redis

from mie.tasks import celery_app, run_async

logger = logging.getLogger(__name__)

_REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
_STATUS_TTL = 7200  # 2 hours


def _set_analyze_status(r: sync_redis.Redis, group_id: int, payload: dict) -> None:  # type: ignore[type-arg]
    try:
        r.set(f"mie:analyze:{group_id}", json.dumps(payload), ex=_STATUS_TTL)
    except Exception:
        logger.warning("Failed to write analyze status for group %d", group_id)


@celery_app.task(bind=True, max_retries=1, time_limit=7200)  # type: ignore[misc]
def analyze_channel(self: object, group_id: int, skip_backfill: bool = False) -> None:
    r = sync_redis.from_url(_REDIS_URL, decode_responses=True)
    started_at = time.time()
    _set_analyze_status(r, group_id, {"status": "running", "started_at": started_at})
    try:
        run_async(_analyze_channel(group_id, skip_backfill), timeout=7100)
        _set_analyze_status(r, group_id, {
            "status": "done",
            "started_at": started_at,
            "finished_at": time.time(),
        })
    except Exception as exc:
        _set_analyze_status(r, group_id, {
            "status": "failed",
            "started_at": started_at,
            "finished_at": time.time(),
            "error": str(exc) or type(exc).__name__,
        })
        retry = getattr(self, "retry", None)
        if retry is not None:
            raise retry(exc=exc) from exc
        raise
    finally:
        r.close()


async def _analyze_channel(group_id: int, skip_backfill: bool) -> None:
    from mie.analyzer.orchestrator import analyze_channel as orchestrator_analyze

    await orchestrator_analyze(group_id, skip_backfill=skip_backfill)


@celery_app.task  # type: ignore[misc]
def reanalyze_all_channels() -> None:
    run_async(_reanalyze_all())


async def _reanalyze_all() -> None:
    from mie.db.engine import get_session
    from mie.db.repositories.groups import GroupRepository

    async with get_session() as session:
        groups = await GroupRepository(session).get_active()

    for i, group in enumerate(groups):
        analyze_channel.apply_async(args=[group.id], countdown=i * 120)

    logger.info("Dispatched re-analysis for %d groups", len(groups))
