from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import Blacklist


class BlacklistRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def is_blocked(self, telegram_user_id: int) -> bool:
        stmt = select(Blacklist.id).where(Blacklist.telegram_user_id == telegram_user_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def add(self, telegram_user_id: int, reason: str | None = None) -> Blacklist:
        entry = Blacklist(telegram_user_id=telegram_user_id, reason=reason)
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def remove(self, telegram_user_id: int) -> None:
        stmt = delete(Blacklist).where(Blacklist.telegram_user_id == telegram_user_id)
        await self.session.execute(stmt)
        await self.session.flush()
