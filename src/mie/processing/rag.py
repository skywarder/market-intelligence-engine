from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class RAGRetriever(ABC):
    """Abstract base for RAG document retrieval."""

    @abstractmethod
    async def search(self, query: str, limit: int = 5) -> list[str]: ...


class NullRAGRetriever(RAGRetriever):
    """No-op retriever used when RAG is disabled for a group."""

    async def search(self, query: str, limit: int = 5) -> list[str]:
        return []


class PgVectorRAGRetriever(RAGRetriever):
    """Placeholder for pgvector-based RAG retrieval (full implementation later)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search(self, query: str, limit: int = 5) -> list[str]:
        logger.debug(
            "PgVectorRAGRetriever.search() called — returning empty (not yet implemented)"
        )
        return []
