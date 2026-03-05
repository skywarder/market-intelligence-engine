from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.repositories.knowledge_documents import KnowledgeDocumentRepository
from mie.llm.embeddings import BedrockEmbedder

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
    """Retrieves relevant knowledge documents via pgvector cosine similarity."""

    def __init__(self, session: AsyncSession, embedder: BedrockEmbedder) -> None:
        self._session = session
        self._embedder = embedder

    async def search(self, query: str, limit: int = 5) -> list[str]:
        if not query.strip():
            return []
        try:
            query_embedding = await self._embedder.embed(query)
            repo = KnowledgeDocumentRepository(self._session)
            docs = await repo.search_similar(query_embedding, limit=limit)
            return [doc.content for doc in docs]
        except Exception:
            logger.exception("RAG retrieval failed, returning empty results")
            return []
