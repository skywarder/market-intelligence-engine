import datetime
import uuid
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import OutboundEvent


class OutboundEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def enqueue(
        self,
        event_type: str,
        payload: dict[str, Any],
        occurred_at: datetime.datetime,
        event_id: uuid.UUID | None = None,
    ) -> None:
        """Insert a pending event. Idempotent on ``event_id``."""
        stmt = (
            insert(OutboundEvent)
            .values(
                event_id=event_id or uuid.uuid4(),
                event_type=event_type,
                payload=payload,
                occurred_at=occurred_at,
            )
            .on_conflict_do_nothing(index_elements=[OutboundEvent.event_id])
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def claim_due(self, limit: int, after_id: int = 0) -> list[OutboundEvent]:
        """Lock and return due pending events with ``id > after_id``.

        Rows locked by another session are skipped. The locks last until the caller's
        transaction ends.
        """
        stmt = (
            select(OutboundEvent)
            .where(
                OutboundEvent.id > after_id,
                OutboundEvent.status == "pending",
                OutboundEvent.next_attempt_at <= func.now(),
            )
            .order_by(OutboundEvent.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def _update(self, row_id: int, **values: Any) -> None:
        stmt = (
            update(OutboundEvent)
            .where(OutboundEvent.id == row_id)
            .values(attempts=OutboundEvent.attempts + 1, **values)
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def mark_sent(self, row_id: int) -> None:
        await self._update(row_id, status="sent", sent_at=func.now(), last_error=None)

    async def mark_retry(
        self, row_id: int, error: str, next_attempt_at: datetime.datetime
    ) -> None:
        await self._update(row_id, last_error=error, next_attempt_at=next_attempt_at)

    async def mark_dead(self, row_id: int, error: str) -> None:
        await self._update(row_id, status="dead", last_error=error)

    async def count_dead(self) -> int:
        stmt = (
            select(func.count()).select_from(OutboundEvent).where(OutboundEvent.status == "dead")
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def purge_sent(self, older_than: datetime.datetime) -> None:
        stmt = delete(OutboundEvent).where(
            OutboundEvent.status == "sent", OutboundEvent.sent_at < older_than
        )
        await self.session.execute(stmt)
        await self.session.flush()
