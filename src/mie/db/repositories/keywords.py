from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import Keyword


class KeywordRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_active(self) -> list[str]:
        stmt = select(Keyword.word).where(Keyword.is_active.is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def add(self, word: str) -> Keyword:
        normalized = word.lower().strip()
        keyword = Keyword(word=normalized)
        self.session.add(keyword)
        await self.session.flush()
        return keyword

    async def remove(self, word: str) -> None:
        normalized = word.lower().strip()
        stmt = update(Keyword).where(Keyword.word == normalized).values(is_active=False)
        await self.session.execute(stmt)
        await self.session.flush()
