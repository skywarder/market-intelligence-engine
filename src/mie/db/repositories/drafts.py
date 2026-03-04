import datetime

from sqlalchemy import Date, cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import Draft, Message


class DraftRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        message_id: int,
        generated_text: str,
        confidence_score: float | None = None,
        risk_flag: str | None = None,
    ) -> Draft:
        draft = Draft(
            message_id=message_id,
            generated_text=generated_text,
            confidence_score=confidence_score,
            risk_flag=risk_flag,
        )
        self.session.add(draft)
        await self.session.flush()
        return draft

    async def get(self, draft_id: int) -> Draft | None:
        return await self.session.get(Draft, draft_id)

    async def get_by_message_id(self, message_id: int) -> Draft | None:
        stmt = select(Draft).where(Draft.message_id == message_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update_status(self, draft_id: int, status: str) -> None:
        stmt = update(Draft).where(Draft.id == draft_id).values(status=status)
        await self.session.execute(stmt)
        await self.session.flush()

    async def set_approval(
        self,
        draft_id: int,
        action: str,
        status: str,
        edited_text: str | None = None,
    ) -> None:
        values: dict[str, object] = {
            "approval_action": action,
            "status": status,
            "approved_at": func.now(),
        }
        if edited_text is not None:
            values["edited_text"] = edited_text
        stmt = update(Draft).where(Draft.id == draft_id).values(**values)
        await self.session.execute(stmt)
        await self.session.flush()

    async def set_published(self, draft_id: int, published_text: str) -> None:
        stmt = (
            update(Draft)
            .where(Draft.id == draft_id)
            .values(
                status="published",
                published_text=published_text,
                published_at=func.now(),
            )
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def get_queued(self, group_id: int | None = None) -> list[Draft]:
        stmt = select(Draft).where(Draft.status == "queued")
        if group_id is not None:
            stmt = stmt.join(Message).where(Message.group_id == group_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_pending(self) -> list[Draft]:
        stmt = select(Draft).where(Draft.status == "pending")
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_published_today(self, group_id: int, tz: datetime.tzinfo | None = None) -> int:
        today = datetime.datetime.now(tz=tz).date() if tz else datetime.date.today()
        stmt = (
            select(func.count())
            .select_from(Draft)
            .join(Message)
            .where(
                Message.group_id == group_id,
                Draft.status == "published",
                cast(Draft.published_at, Date) == today,
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def get_last_published_time(self) -> datetime.datetime | None:
        stmt = (
            select(Draft.published_at)
            .where(Draft.status == "published")
            .order_by(Draft.published_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
