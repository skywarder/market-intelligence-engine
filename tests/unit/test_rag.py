import json
from unittest.mock import AsyncMock, MagicMock, patch

from mie.processing.rag import PgVectorRAGRetriever

# ============================================================
# BedrockEmbedder Tests
# ============================================================


class TestBedrockEmbedder:
    def _make_embedder(self, embedding: list[float] | None = None) -> "BedrockEmbedder":  # noqa: F821
        from mie.llm.embeddings import BedrockEmbedder

        settings = MagicMock()
        settings.aws_region = "us-east-1"
        settings.bedrock_embedding_model_id = "amazon.titan-embed-text-v2:0"
        settings.embedding_dimensions = 1024

        with patch("mie.llm.embeddings.boto3") as mock_boto3:
            mock_client = MagicMock()
            if embedding is None:
                embedding = [0.1] * 1024
            response_body = json.dumps({"embedding": embedding}).encode()
            mock_response = MagicMock()
            mock_response.read.return_value = response_body
            mock_client.invoke_model.return_value = {"body": mock_response}
            mock_boto3.client.return_value = mock_client
            embedder = BedrockEmbedder(settings)

        embedder._client = mock_client
        return embedder

    def test_embed_sync_request_body(self) -> None:
        embedder = self._make_embedder()
        result = embedder.embed_sync("тестовый текст")

        call_kwargs = embedder._client.invoke_model.call_args.kwargs
        body = json.loads(call_kwargs["body"])
        assert body["inputText"] == "тестовый текст"
        assert body["dimensions"] == 1024
        assert body["normalize"] is True
        assert call_kwargs["modelId"] == "amazon.titan-embed-text-v2:0"
        assert len(result) == 1024

    def test_embed_sync_returns_embedding(self) -> None:
        expected = [0.5, 0.3, 0.2]
        embedder = self._make_embedder(embedding=expected)
        result = embedder.embed_sync("text")
        assert result == expected

    async def test_embed_async(self) -> None:
        embedder = self._make_embedder()
        result = await embedder.embed("async text")
        assert len(result) == 1024
        embedder._client.invoke_model.assert_called_once()


# ============================================================
# PgVectorRAGRetriever Tests
# ============================================================


class TestPgVectorRAGRetriever:
    async def test_search_returns_content_strings(self) -> None:
        session = AsyncMock()
        embedder = MagicMock()
        embedder.embed = AsyncMock(return_value=[0.1] * 1024)

        doc1 = MagicMock()
        doc1.content = "Документ 1"
        doc2 = MagicMock()
        doc2.content = "Документ 2"

        with patch(
            "mie.processing.rag.KnowledgeDocumentRepository"
        ) as mock_repo_cls:
            mock_repo = MagicMock()
            mock_repo.search_similar = AsyncMock(return_value=[doc1, doc2])
            mock_repo_cls.return_value = mock_repo

            retriever = PgVectorRAGRetriever(session, embedder)
            results = await retriever.search("запрос")

        assert results == ["Документ 1", "Документ 2"]
        embedder.embed.assert_called_once_with("запрос")

    async def test_graceful_degradation_on_embedder_error(self) -> None:
        session = AsyncMock()
        embedder = MagicMock()
        embedder.embed = AsyncMock(side_effect=RuntimeError("Bedrock down"))

        retriever = PgVectorRAGRetriever(session, embedder)
        results = await retriever.search("запрос")

        assert results == []

    async def test_graceful_degradation_on_repo_error(self) -> None:
        session = AsyncMock()
        embedder = MagicMock()
        embedder.embed = AsyncMock(return_value=[0.1] * 1024)

        with patch(
            "mie.processing.rag.KnowledgeDocumentRepository"
        ) as mock_repo_cls:
            mock_repo = MagicMock()
            mock_repo.search_similar = AsyncMock(side_effect=RuntimeError("DB down"))
            mock_repo_cls.return_value = mock_repo

            retriever = PgVectorRAGRetriever(session, embedder)
            results = await retriever.search("запрос")

        assert results == []

    async def test_empty_query_returns_empty(self) -> None:
        session = AsyncMock()
        embedder = MagicMock()
        retriever = PgVectorRAGRetriever(session, embedder)

        results = await retriever.search("")
        assert results == []
        embedder.embed.assert_not_called()

    async def test_whitespace_query_returns_empty(self) -> None:
        session = AsyncMock()
        embedder = MagicMock()
        retriever = PgVectorRAGRetriever(session, embedder)

        results = await retriever.search("   ")
        assert results == []
        embedder.embed.assert_not_called()


# ============================================================
# Chunking Tests
# ============================================================


class TestChunkMarkdown:
    def test_heading_based_splitting(self) -> None:
        from scripts.load_rag_documents import chunk_markdown

        text = "## Section A\n\nContent A\n\n## Section B\n\nContent B"
        chunks = chunk_markdown(text, "test.md")
        assert len(chunks) == 2
        assert chunks[0]["section_heading"] == "Section A"
        assert chunks[1]["section_heading"] == "Section B"
        assert "Content A" in str(chunks[0]["content"])
        assert "Content B" in str(chunks[1]["content"])

    def test_no_heading_document(self) -> None:
        from scripts.load_rag_documents import chunk_markdown

        text = "Just some plain text without any headings."
        chunks = chunk_markdown(text, "plain.md")
        assert len(chunks) == 1
        assert chunks[0]["section_heading"] is None
        assert "plain text" in str(chunks[0]["content"])

    def test_large_section_split_on_paragraphs(self) -> None:
        from scripts.load_rag_documents import chunk_markdown

        paragraphs = [f"Параграф номер {i}. " + "Текст " * 50 for i in range(10)]
        text = "## Большой раздел\n\n" + "\n\n".join(paragraphs)
        chunks = chunk_markdown(text, "big.md")
        assert len(chunks) > 1
        for chunk in chunks:
            assert chunk["section_heading"] == "Большой раздел"

    def test_chunk_index_sequential(self) -> None:
        from scripts.load_rag_documents import chunk_markdown

        text = "## A\n\nContent A\n\n## B\n\nContent B\n\n## C\n\nContent C"
        chunks = chunk_markdown(text, "test.md")
        indices = [c["chunk_index"] for c in chunks]
        assert indices == list(range(len(chunks)))

    def test_source_file_preserved(self) -> None:
        from scripts.load_rag_documents import chunk_markdown

        chunks = chunk_markdown("## X\n\nText", "my-doc.md")
        assert all(c["source_file"] == "my-doc.md" for c in chunks)

    def test_token_count_populated(self) -> None:
        from scripts.load_rag_documents import chunk_markdown

        chunks = chunk_markdown("## Title\n\nSome words here", "test.md")
        assert chunks[0]["token_count"] is not None
        assert chunks[0]["token_count"] > 0  # type: ignore[operator]


# ============================================================
# ContextBuilder with Embedder Tests
# ============================================================


class TestContextBuilderWithEmbedder:
    def _make_message(self, text: str = "Вопрос?") -> MagicMock:
        msg = MagicMock()
        msg.text = text
        msg.group_id = 1
        return msg

    def _make_group(self, rag_enabled: bool = False) -> MagicMock:
        group = MagicMock()
        group.title = "Test Group"
        group.rag_enabled = rag_enabled
        return group

    async def test_rag_enabled_with_embedder_calls_retriever(self) -> None:
        from mie.processing.context import ContextBuilder

        session = AsyncMock()
        embedder = MagicMock()
        cb = ContextBuilder(session, embedder=embedder)
        msg = self._make_message("Как настроить карточку?")
        group = self._make_group(rag_enabled=True)

        with patch("mie.processing.context.PgVectorRAGRetriever") as mock_cls:
            mock_retriever = MagicMock()
            mock_retriever.search = AsyncMock(return_value=["doc1"])
            mock_cls.return_value = mock_retriever
            ctx = await cb.build(msg, [], group)

        mock_cls.assert_called_once_with(session, embedder)
        assert ctx.rag_documents == ["doc1"]

    async def test_rag_enabled_without_embedder_skips_retrieval(self) -> None:
        from mie.processing.context import ContextBuilder

        session = AsyncMock()
        cb = ContextBuilder(session, embedder=None)
        msg = self._make_message("Вопрос")
        group = self._make_group(rag_enabled=True)

        ctx = await cb.build(msg, [], group)
        assert ctx.rag_documents is None

    async def test_rag_disabled_skips_retrieval(self) -> None:
        from mie.processing.context import ContextBuilder

        session = AsyncMock()
        embedder = MagicMock()
        cb = ContextBuilder(session, embedder=embedder)
        msg = self._make_message("Вопрос")
        group = self._make_group(rag_enabled=False)

        ctx = await cb.build(msg, [], group)
        assert ctx.rag_documents is None
