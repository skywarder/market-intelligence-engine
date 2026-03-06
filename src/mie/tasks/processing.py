from __future__ import annotations

import logging

from mie.tasks import celery_app, run_async

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, max_retries=3, default_retry_delay=5, soft_time_limit=60, time_limit=90)  # type: ignore[misc]
def process_message(self: object, message_id: int) -> None:
    try:
        run_async(_process_message(message_id))
    except Exception as exc:
        request = getattr(self, "request", None)
        retries = getattr(request, "retries", 0) if request else 0
        logger.exception("process_message failed for %d (attempt %d)", message_id, retries)
        retry = getattr(self, "retry", None)
        if retry is not None:
            raise retry(exc=exc) from exc
        raise


async def _process_message(message_id: int) -> None:
    from mie.processing.pipeline import process_message as pipeline_process

    await pipeline_process(message_id)
