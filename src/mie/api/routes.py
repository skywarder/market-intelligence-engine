from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import Date, cast, func, select, text

from mie.db.engine import get_session
from mie.db.models import Draft
from mie.db.models import Message as DBMessage
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository
from mie.settings import get_settings

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/health")
async def health() -> JSONResponse:
    settings = get_settings()
    checks: dict[str, str] = {}

    # 1. Database
    try:
        async with get_session() as session:
            await session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "error"

    # 2. Redis
    try:
        r = aioredis.from_url(settings.redis_url, decode_responses=True)
        await r.ping()
        await r.close()
        checks["redis"] = "ok"
    except Exception:
        checks["redis"] = "error"

    # 3. Listener heartbeat
    try:
        r = aioredis.from_url(settings.redis_url, decode_responses=True)
        val = await r.get("mie:listener_heartbeat")
        await r.close()
        checks["listener"] = "ok" if val else "error"
    except Exception:
        checks["listener"] = "error"

    # 4. Celery worker (non-critical — inspect RPC is inherently flaky)
    try:
        from mie.tasks import celery_app

        result = await asyncio.to_thread(
            lambda: celery_app.control.inspect(timeout=3.0).ping()
        )
        checks["celery_worker"] = "ok" if result else "error"
    except Exception:
        checks["celery_worker"] = "error"

    # Core checks: DB, Redis, listener. Celery worker is advisory-only.
    core_ok = all(checks[k] == "ok" for k in ("database", "redis", "listener"))
    status_code = 200 if core_ok else 503
    all_ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        content={"status": "healthy" if all_ok else "degraded", "checks": checks},
        status_code=status_code,
    )


@router.get("/metrics")
async def metrics() -> dict[str, Any]:
    today = datetime.date.today()

    async with get_session() as session:
        groups = await GroupRepository(session).get_active()
        pending = await DraftRepository(session).get_pending()
        queued = await DraftRepository(session).get_queued()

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

    # LLM token counters (Redis, lifetime totals)
    llm_usage: dict[str, dict[str, int]] = {}
    try:
        r = aioredis.from_url(settings.redis_url, decode_responses=True)
        async with r:
            for model in ("haiku", "sonnet"):
                keys = [
                    f"mie:llm:{model}:input_tokens",
                    f"mie:llm:{model}:output_tokens",
                    f"mie:llm:{model}:requests",
                ]
                values = await r.mget(*keys)
                llm_usage[model] = {
                    "input_tokens": int(values[0] or 0),
                    "output_tokens": int(values[1] or 0),
                    "requests": int(values[2] or 0),
                }
    except Exception:
        logger.warning("Could not read LLM usage from Redis")

    return {
        "messages_processed_today": msg_count,
        "drafts_generated_today": draft_count,
        "published_today": pub_count,
        "filtered_today": filtered_count,
        "pending_drafts": len(pending),
        "queue_size": len(queued),
        "active_groups": len(groups),
        "llm_usage": llm_usage,
    }
