from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import Group


class GroupRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, *, telegram_chat_id: int, title: str | None = None) -> Group:
        group = Group(telegram_chat_id=telegram_chat_id, title=title)
        self.session.add(group)
        await self.session.flush()
        return group

    async def get(self, group_id: int) -> Group | None:
        return await self.session.get(Group, group_id)

    async def get_by_chat_id(self, chat_id: int) -> Group | None:
        stmt = select(Group).where(Group.telegram_chat_id == chat_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_active(self) -> list[Group]:
        stmt = select(Group).where(Group.is_active.is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_active_chat_ids(self) -> set[int]:
        stmt = select(Group.telegram_chat_id).where(Group.is_active.is_(True))
        result = await self.session.execute(stmt)
        return set(result.scalars().all())

    async def update(self, group_id: int, **kwargs: Any) -> Group:
        stmt = update(Group).where(Group.id == group_id).values(**kwargs).returning(Group)
        result = await self.session.execute(stmt)
        group = result.scalar_one()
        await self.session.flush()
        return group

    async def deactivate(self, group_id: int) -> None:
        stmt = update(Group).where(Group.id == group_id).values(is_active=False)
        await self.session.execute(stmt)
        await self.session.flush()
