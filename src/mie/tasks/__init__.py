from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Coroutine
from typing import Any

import redis
from celery import Celery
from celery.signals import task_failure, worker_init

from mie.logging import setup_logging

logger = logging.getLogger(__name__)

DLQ_KEY = "mie:dlq"

# Use os.environ directly to avoid importing pydantic Settings at module level
# (which would fail in test environments without .env)
_REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")

celery_app = Celery("mie")
celery_app.config_from_object(
    {
        "broker_url": _REDIS_URL,
        "result_backend": _REDIS_URL,
        "task_serializer": "json",
        "result_serializer": "json",
        "accept_content": ["json"],
        "task_acks_late": True,
        "worker_prefetch_multiplier": 1,
        "task_routes": {
            "mie.tasks.analysis.analyze_channel": {"queue": "analyze"},
            "mie.tasks.analysis.reanalyze_all_channels": {"queue": "analyze"},
        },
    }
)


def run_async(coro: Coroutine[Any, Any, Any], *, timeout: float = 120) -> None:
    """Run a coroutine via ``asyncio.run()`` and dispose the DB engine after.

    Each ``asyncio.run()`` creates a new event loop.  Pooled asyncpg
    connections are bound to the loop that created them, so they become
    invalid once that loop is closed.  Disposing the engine before
    ``asyncio.run()`` returns ensures the next task gets fresh connections.

    The *timeout* (seconds) prevents a hung coroutine from blocking the
    single-threaded ``-P solo`` worker indefinitely.
    """

    async def _wrapper() -> None:
        try:
            await asyncio.wait_for(coro, timeout=timeout)
        finally:
            from mie.db.engine import dispose_engine

            await dispose_engine()

    asyncio.run(_wrapper())


@worker_init.connect  # type: ignore[misc]
def on_worker_init(**_kwargs: object) -> None:
    """Configure structlog when the Celery worker starts."""
    setup_logging("celery")


@task_failure.connect  # type: ignore[misc]
def on_task_failure(
    sender: object,
    task_id: str,
    exception: BaseException,
    args: list[object] | None,
    kwargs: dict[str, object] | None,
    traceback: object,
    einfo: object,
    **kw: object,
) -> None:
    """Push permanently failed tasks to DLQ (Redis list)."""
    request = getattr(sender, "request", None)
    max_retries = getattr(sender, "max_retries", 0)
    retries = getattr(request, "retries", 0) if request else 0
    name = getattr(sender, "name", "unknown")

    if retries >= (max_retries or 0):
        try:
            r = redis.from_url(_REDIS_URL)
            r.rpush(
                DLQ_KEY,
                json.dumps(
                    {
                        "task": name,
                        "task_id": task_id,
                        "args": args,
                        "error": str(exception),
                    }
                ),
            )
            r.close()
        except Exception:
            logger.exception("Failed to push task %s to DLQ", task_id)


# Import task modules to register them with celery_app
from mie.tasks import analysis, outbox, periodic, processing, publishing  # noqa: E402, F401

# Re-export key tasks for convenience (e.g. mie.tasks.process_message.delay(...))
process_message = processing.process_message
publish_draft = publishing.publish_draft
edit_timeout = publishing.edit_timeout
analyze_channel = analysis.analyze_channel
