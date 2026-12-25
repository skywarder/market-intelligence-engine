from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.repositories.outbound_events import OutboundEventRepository
from mie.settings import get_settings


async def emit(
    session: AsyncSession,
    event_type: str,
    payload: dict[str, Any],
    *,
    occurred_at: datetime.datetime | None = None,
    event_id: uuid.UUID | None = None,
) -> None:
    """Enqueue an outbound event in the caller's transaction.

    No-op when ``leadgen_events_url`` is empty (integration disabled).
    """
    if not get_settings().leadgen_events_url:
        return
    await OutboundEventRepository(session).enqueue(
        event_type,
        payload,
        occurred_at or datetime.datetime.now(datetime.UTC),
        event_id=event_id,
    )
