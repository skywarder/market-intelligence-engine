from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import KnowledgeDocument


class KnowledgeDocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        source_file: str,
        section_heading: str | None,
        chunk_index: int,
        content: str,
        token_count: int | None,
        embedding: list[float],
    ) -> KnowledgeDocument:
        doc = KnowledgeDocument(
            source_file=source_file,
            section_heading=section_heading,
            chunk_index=chunk_index,
            content=content,
            token_count=token_count,
            embedding=embedding,
        )
        self.session.add(doc)
        await self.session.flush()
        return doc

    async def search_similar(
        self, query_embedding: list[float], limit: int = 5
    ) -> list[KnowledgeDocument]:
        stmt = (
            select(KnowledgeDocument)
            .order_by(KnowledgeDocument.embedding.cosine_distance(query_embedding))
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def delete_by_source(self, source_file: str) -> int:
        stmt = (
            delete(KnowledgeDocument)
            .where(KnowledgeDocument.source_file == source_file)
        )
        cursor = await self.session.execute(stmt)
        await self.session.flush()
        rc: int = cursor.rowcount  # type: ignore[attr-defined]
        return rc

    async def count(self) -> int:
        stmt = select(func.count()).select_from(KnowledgeDocument)
        result = await self.session.execute(stmt)
        return result.scalar_one()
