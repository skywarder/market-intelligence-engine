from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import Group, Message
from mie.llm.schemas import MessageContext
from mie.processing.rag import NullRAGRetriever, PgVectorRAGRetriever


class ContextBuilder:
    """Assembles full MessageContext for draft generation."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def build(
        self,
        message: Message,
        thread_messages: list[Message],
        group: Group,
    ) -> MessageContext:
        thread_texts = [m.text for m in thread_messages if m.text]

        rag_documents: list[str] | None = None
        if group.rag_enabled:
            retriever = PgVectorRAGRetriever(self._session)
            results = await retriever.search(message.text or "")
            rag_documents = results if results else None
        else:
            retriever_null = NullRAGRetriever()
            results = await retriever_null.search(message.text or "")
            rag_documents = results if results else None

        return MessageContext(
            target_message=message.text or "",
            thread_messages=thread_texts,
            group_title=group.title or "",
            group_category=None,
            rag_documents=rag_documents,
        )
