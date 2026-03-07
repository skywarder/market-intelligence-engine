import datetime

from sqlalchemy import Date, cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import Message


class MessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        group_id: int,
        telegram_message_id: int,
        user_id: int | None = None,
        username: str | None = None,
        text: str | None = None,
        reply_to_message_id: int | None = None,
        has_media: bool = False,
        created_at: datetime.datetime | None = None,
    ) -> Message:
        message = Message(
            group_id=group_id,
            telegram_message_id=telegram_message_id,
            user_id=user_id,
            username=username,
            text=text,
            reply_to_message_id=reply_to_message_id,
            has_media=has_media,
        )
        if created_at is not None:
            message.created_at = created_at
        self.session.add(message)
        await self.session.flush()
        return message

    async def get(self, message_id: int) -> Message | None:
        return await self.session.get(Message, message_id)

    async def get_by_telegram_id(self, group_id: int, telegram_message_id: int) -> Message | None:
        stmt = select(Message).where(
            Message.group_id == group_id,
            Message.telegram_message_id == telegram_message_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update_status(self, message_id: int, status: str) -> None:
        stmt = (
            update(Message)
            .where(Message.id == message_id)
            .values(status=status, processed_at=func.now())
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def update_relevance(
        self,
        message_id: int,
        *,
        relevance_score: float,
        category: str,
        is_question: bool,
    ) -> None:
        stmt = (
            update(Message)
            .where(Message.id == message_id)
            .values(
                relevance_score=relevance_score,
                category=category,
                is_question=is_question,
            )
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def get_thread(
        self, group_id: int, reply_to_id: int | None, limit: int = 5
    ) -> list[Message]:
        """Follow the reply chain up to `limit` messages, return in chronological order."""
        if reply_to_id is None:
            return []

        messages: list[Message] = []
        current_reply_to: int | None = reply_to_id

        for _ in range(limit):
            if current_reply_to is None:
                break
            msg = await self.get_by_telegram_id(group_id, current_reply_to)
            if msg is None:
                break
            messages.append(msg)
            current_reply_to = msg.reply_to_message_id

        messages.reverse()
        return messages

    async def get_by_group_and_period(
        self, group_id: int, start_date: datetime.date, end_date: datetime.date
    ) -> list[Message]:
        stmt = (
            select(Message)
            .where(
                Message.group_id == group_id,
                cast(Message.created_at, Date) >= start_date,
                cast(Message.created_at, Date) <= end_date,
            )
            .order_by(Message.created_at)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_reply_counts_for_group(
        self, group_id: int, start_date: datetime.date, end_date: datetime.date
    ) -> dict[int, int]:
        stmt = (
            select(
                Message.reply_to_message_id,
                func.count().label("cnt"),
            )
            .where(
                Message.group_id == group_id,
                Message.reply_to_message_id.is_not(None),
                cast(Message.created_at, Date) >= start_date,
                cast(Message.created_at, Date) <= end_date,
            )
            .group_by(Message.reply_to_message_id)
        )
        result = await self.session.execute(stmt)
        return {int(row[0]): int(row[1]) for row in result.all()}

    async def count_by_group_and_date(self, group_id: int, date: datetime.date) -> int:
        stmt = (
            select(func.count())
            .select_from(Message)
            .where(
                Message.group_id == group_id,
                cast(Message.created_at, Date) == date,
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def get_replies_count(self, group_id: int, telegram_message_id: int) -> int:
        stmt = (
            select(func.count())
            .select_from(Message)
            .where(
                Message.group_id == group_id,
                Message.reply_to_message_id == telegram_message_id,
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()
