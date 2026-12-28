import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mie.llm.exceptions import CircuitOpenError, LLMInvocationError
from mie.llm.schemas import RelevanceResult
from mie.processing.context import ContextBuilder
from mie.processing.pipeline import _format_author, _message_link
from mie.processing.relevance import RelevanceScorer

# ============================================================
# RelevanceScorer Tests
# ============================================================


class TestRelevanceScorer:
    def _make_scorer(
        self,
        llm_response: str
        | Exception = '{"relevance_score": 0.8, "category": "logistics", "is_question": true}',
        threshold: float = 0.5,
    ) -> RelevanceScorer:
        llm = MagicMock()
        if isinstance(llm_response, Exception):
            llm.invoke_classifier = AsyncMock(side_effect=llm_response)
        else:
            llm.invoke_classifier = AsyncMock(return_value=llm_response)
        prompt_manager = MagicMock()
        prompt_manager.render_relevance_prompt = MagicMock(return_value=("system", "user"))
        config_repo = MagicMock()
        config_repo.get = AsyncMock(return_value=threshold)
        settings = MagicMock()
        settings.default_relevance_threshold = threshold
        return RelevanceScorer(llm, prompt_manager, config_repo, settings)

    async def test_successful_classification(self) -> None:
        scorer = self._make_scorer()
        result = await scorer.score("Как настроить рекламу?", [])
        assert result.relevance_score == 0.8
        assert result.category == "logistics"
        assert result.is_question is True

    async def test_malformed_llm_output(self) -> None:
        scorer = self._make_scorer(llm_response="{broken json}")
        result = await scorer.score("text", [])
        assert result.relevance_score == 0.0
        assert result.is_question is False

    async def test_llm_invocation_error(self) -> None:
        scorer = self._make_scorer(llm_response=LLMInvocationError("fail"))
        result = await scorer.score("text", [])
        assert result.relevance_score == 0.0

    async def test_circuit_open_error_reraises(self) -> None:
        scorer = self._make_scorer(llm_response=CircuitOpenError("open"))
        with pytest.raises(CircuitOpenError):
            await scorer.score("text", [])

    async def test_is_relevant_above_threshold(self) -> None:
        scorer = self._make_scorer(threshold=0.5)
        result = RelevanceResult(relevance_score=0.8, category="logistics", is_question=True)
        assert await scorer.is_relevant(result) is True

    async def test_is_relevant_below_threshold(self) -> None:
        scorer = self._make_scorer(threshold=0.5)
        result = RelevanceResult(relevance_score=0.3, category="logistics", is_question=True)
        assert await scorer.is_relevant(result) is False

    async def test_is_relevant_not_question(self) -> None:
        scorer = self._make_scorer(threshold=0.5)
        result = RelevanceResult(relevance_score=0.9, category="logistics", is_question=False)
        assert await scorer.is_relevant(result) is False

    async def test_threshold_from_config(self) -> None:
        scorer = self._make_scorer(threshold=0.9)
        result = RelevanceResult(relevance_score=0.8, category="logistics", is_question=True)
        assert await scorer.is_relevant(result) is False


# ============================================================
# ContextBuilder Tests
# ============================================================


class TestContextBuilder:
    def _make_message(self, text: str = "Вопрос?", group_id: int = 1) -> MagicMock:
        msg = MagicMock()
        msg.text = text
        msg.group_id = group_id
        return msg

    def _make_group(self, title: str = "Чат продавцов", rag_enabled: bool = False) -> MagicMock:
        group = MagicMock()
        group.title = title
        group.rag_enabled = rag_enabled
        return group

    def _make_thread(self, texts: list[str]) -> list[MagicMock]:
        messages = []
        for t in texts:
            m = MagicMock()
            m.text = t
            messages.append(m)
        return messages

    async def test_full_context_with_thread(self) -> None:
        session = AsyncMock()
        cb = ContextBuilder(session)
        msg = self._make_message("Как настроить рекламу?")
        group = self._make_group()
        thread = self._make_thread(["Предыдущее сообщение", "Ещё одно"])

        ctx = await cb.build(msg, thread, group)
        assert ctx.target_message == "Как настроить рекламу?"
        assert ctx.thread_messages == ["Предыдущее сообщение", "Ещё одно"]
        assert ctx.group_title == "Чат продавцов"
        assert ctx.group_category is None
        assert ctx.rag_documents is None

    async def test_without_thread(self) -> None:
        session = AsyncMock()
        cb = ContextBuilder(session)
        msg = self._make_message("Простой вопрос")
        group = self._make_group()

        ctx = await cb.build(msg, [], group)
        assert ctx.thread_messages == []

    async def test_rag_enabled(self) -> None:
        session = AsyncMock()
        embedder = MagicMock()
        cb = ContextBuilder(session, embedder=embedder)
        msg = self._make_message("Вопрос про товары")
        group = self._make_group(rag_enabled=True)

        with patch("mie.processing.context.PgVectorRAGRetriever") as mock_rag_cls:
            mock_rag = MagicMock()
            mock_rag.search = AsyncMock(return_value=["doc1", "doc2"])
            mock_rag_cls.return_value = mock_rag
            ctx = await cb.build(msg, [], group)

        assert ctx.rag_documents == ["doc1", "doc2"]

    async def test_rag_disabled(self) -> None:
        session = AsyncMock()
        cb = ContextBuilder(session)
        msg = self._make_message("Вопрос")
        group = self._make_group(rag_enabled=False)

        ctx = await cb.build(msg, [], group)
        assert ctx.rag_documents is None

    async def test_missing_group_title(self) -> None:
        session = AsyncMock()
        cb = ContextBuilder(session)
        msg = self._make_message()
        group = self._make_group(title=None)  # type: ignore[arg-type]

        ctx = await cb.build(msg, [], group)
        assert ctx.group_title == ""

    async def test_empty_rag_results_returns_none(self) -> None:
        session = AsyncMock()
        embedder = MagicMock()
        cb = ContextBuilder(session, embedder=embedder)
        msg = self._make_message()
        group = self._make_group(rag_enabled=True)

        with patch("mie.processing.context.PgVectorRAGRetriever") as mock_rag_cls:
            mock_rag = MagicMock()
            mock_rag.search = AsyncMock(return_value=[])
            mock_rag_cls.return_value = mock_rag
            ctx = await cb.build(msg, [], group)

        assert ctx.rag_documents is None


# ============================================================
# Pipeline Integration Tests (process_message)
# ============================================================


def _make_message_model(
    message_id: int = 1,
    text: str = "Как настроить рекламу на маркетплейсе?",
    group_id: int = 1,
    user_id: int = 12345,
    telegram_message_id: int = 100,
    reply_to_message_id: int | None = None,
    status: str = "new",
) -> MagicMock:
    msg = MagicMock()
    msg.id = message_id
    msg.text = text
    msg.group_id = group_id
    msg.user_id = user_id
    msg.telegram_message_id = telegram_message_id
    msg.reply_to_message_id = reply_to_message_id
    msg.status = status
    msg.created_at = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    return msg


def _make_group_model(
    group_id: int = 1,
    title: str = "Чат продавцов",
    rag_enabled: bool = False,
    daily_publish_limit: int = 5,
) -> MagicMock:
    group = MagicMock()
    group.id = group_id
    group.title = title
    group.rag_enabled = rag_enabled
    group.daily_publish_limit = daily_publish_limit
    return group


def _mock_settings() -> MagicMock:
    s = MagicMock()
    s.bot_token = "test:token"
    s.owner_telegram_id = 999
    s.default_relevance_threshold = 0.5
    s.default_daily_publish_limit = 5
    s.default_min_message_length = 20
    s.default_max_message_age_hours = 2
    s.default_max_thread_replies = 10
    s.aws_region = "us-east-1"
    s.bedrock_model_id = "model"
    s.bedrock_classifier_model_id = "classifier"
    s.bedrock_embedding_model_id = "amazon.titan-embed-text-v2:0"
    s.embedding_dimensions = 1024
    return s


class TestProcessMessage:
    @pytest.fixture(autouse=True)
    def _setup_patches(self) -> None:
        """Common patches for all pipeline tests."""
        self.settings = _mock_settings()
        self.message = _make_message_model()
        self.group = _make_group_model()

        # Repos
        self.message_repo = MagicMock()
        self.message_repo.get = AsyncMock(return_value=self.message)
        self.message_repo.get_thread = AsyncMock(return_value=[])
        self.message_repo.update_status = AsyncMock()
        self.message_repo.update_relevance = AsyncMock()
        self.message_repo.get_replies_count = AsyncMock(return_value=0)

        self.group_repo = MagicMock()
        self.group_repo.get = AsyncMock(return_value=self.group)

        self.keyword_repo = MagicMock()
        self.keyword_repo.get_active = AsyncMock(return_value=["реклам"])

        self.blacklist_repo = MagicMock()
        self.blacklist_repo.is_blocked = AsyncMock(return_value=False)

        self.draft_repo = MagicMock()
        self.draft_repo.count_published_today = AsyncMock(return_value=0)
        self.draft_repo.create = AsyncMock(return_value=MagicMock(id=10))

        self.config_repo = MagicMock()

        async def config_get(key: str, default: object = None) -> object:
            return default

        self.config_repo.get = AsyncMock(side_effect=config_get)

    def _patch_all(self) -> tuple:
        """Return context managers for all pipeline patches."""
        return (
            patch("mie.processing.pipeline.get_settings", return_value=self.settings),
            patch("mie.processing.pipeline.BedrockLLM"),
            patch("mie.processing.pipeline.get_session"),
            patch(
                "mie.processing.pipeline._notify_owner", new_callable=AsyncMock, return_value=555
            ),
            patch("mie.processing.pipeline.BedrockEmbedder"),
        )

    def _setup_session_repos(self, mock_get_session: MagicMock) -> None:
        """Wire up session context manager and repo constructors."""
        session = AsyncMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)
        mock_get_session.return_value = ctx
        # Second session for bot_message_id update
        session.execute = AsyncMock()

    def _setup_llm(self, mock_llm_cls: MagicMock) -> MagicMock:
        from mie.llm.bedrock import BedrockLLM as RealBedrockLLM

        llm = MagicMock()
        classifier_json = (
            '{"relevance_score": 0.9, "category": "advertising", "is_question": true}'
        )
        generator_json = (
            '{"draft_answer": "Вот ответ", "confidence_score": 0.85, "risk_flag": null}'
        )
        llm.invoke_classifier = AsyncMock(return_value=classifier_json)
        llm.invoke_generator = AsyncMock(return_value=generator_json)
        mock_llm_cls.return_value = llm
        mock_llm_cls.parse_json = RealBedrockLLM.parse_json
        return llm

    async def test_happy_path(self) -> None:
        p1, p2, p3, p4, p5 = self._patch_all()
        with p1, p2 as mock_llm_cls, p3 as mock_get_session, p4 as mock_notify, p5:
            self._setup_session_repos(mock_get_session)
            self._setup_llm(mock_llm_cls)

            # Patch repo constructors
            with (
                patch("mie.processing.pipeline.MessageRepository", return_value=self.message_repo),
                patch("mie.processing.pipeline.GroupRepository", return_value=self.group_repo),
                patch("mie.processing.pipeline.KeywordRepository", return_value=self.keyword_repo),
                patch(
                    "mie.processing.pipeline.BlacklistRepository", return_value=self.blacklist_repo
                ),
                patch("mie.processing.pipeline.DraftRepository", return_value=self.draft_repo),
                patch("mie.processing.pipeline.ConfigRepository", return_value=self.config_repo),
                patch("mie.processing.pipeline.PromptManager") as mock_pm_cls,
            ):
                mock_pm = MagicMock()
                mock_pm.render_relevance_prompt = MagicMock(return_value=("sys", "usr"))
                mock_pm.get_system_prompt = AsyncMock(return_value="system")
                mock_pm.render_user_prompt = MagicMock(return_value="user prompt")
                mock_pm_cls.return_value = mock_pm

                from mie.processing.pipeline import process_message

                await process_message(1)

            self.draft_repo.create.assert_called_once()
            self.message_repo.update_status.assert_any_call(1, "draft")
            mock_notify.assert_called_once()

    async def test_message_not_found(self) -> None:
        self.message_repo.get = AsyncMock(return_value=None)

        p1, p2, p3, p4, p5 = self._patch_all()
        with p1, p2 as mock_llm_cls, p3 as mock_get_session, p4 as mock_notify, p5:
            self._setup_session_repos(mock_get_session)
            self._setup_llm(mock_llm_cls)

            with (
                patch("mie.processing.pipeline.MessageRepository", return_value=self.message_repo),
                patch("mie.processing.pipeline.GroupRepository", return_value=self.group_repo),
                patch("mie.processing.pipeline.KeywordRepository", return_value=self.keyword_repo),
                patch(
                    "mie.processing.pipeline.BlacklistRepository", return_value=self.blacklist_repo
                ),
                patch("mie.processing.pipeline.DraftRepository", return_value=self.draft_repo),
                patch("mie.processing.pipeline.ConfigRepository", return_value=self.config_repo),
                patch("mie.processing.pipeline.PromptManager"),
            ):
                from mie.processing.pipeline import process_message

                await process_message(1)

            self.draft_repo.create.assert_not_called()
            mock_notify.assert_not_called()

    async def test_filtered_by_keyword(self) -> None:
        self.message.text = "Привет всем!"  # No keyword match
        self.keyword_repo.get_active = AsyncMock(return_value=["реклам"])

        p1, p2, p3, p4, p5 = self._patch_all()
        with p1, p2 as mock_llm_cls, p3 as mock_get_session, p4, p5:
            self._setup_session_repos(mock_get_session)
            self._setup_llm(mock_llm_cls)

            with (
                patch("mie.processing.pipeline.MessageRepository", return_value=self.message_repo),
                patch("mie.processing.pipeline.GroupRepository", return_value=self.group_repo),
                patch("mie.processing.pipeline.KeywordRepository", return_value=self.keyword_repo),
                patch(
                    "mie.processing.pipeline.BlacklistRepository", return_value=self.blacklist_repo
                ),
                patch("mie.processing.pipeline.DraftRepository", return_value=self.draft_repo),
                patch("mie.processing.pipeline.ConfigRepository", return_value=self.config_repo),
                patch("mie.processing.pipeline.PromptManager"),
            ):
                from mie.processing.pipeline import process_message

                await process_message(1)

            self.message_repo.update_status.assert_called_with(1, "filtered")
            self.draft_repo.create.assert_not_called()

    async def test_filtered_by_antispam(self) -> None:
        self.message.text = "Кратко"  # Too short

        p1, p2, p3, p4, p5 = self._patch_all()
        with p1, p2 as mock_llm_cls, p3 as mock_get_session, p4, p5:
            self._setup_session_repos(mock_get_session)
            self._setup_llm(mock_llm_cls)

            with (
                patch("mie.processing.pipeline.MessageRepository", return_value=self.message_repo),
                patch("mie.processing.pipeline.GroupRepository", return_value=self.group_repo),
                patch("mie.processing.pipeline.KeywordRepository", return_value=self.keyword_repo),
                patch(
                    "mie.processing.pipeline.BlacklistRepository", return_value=self.blacklist_repo
                ),
                patch("mie.processing.pipeline.DraftRepository", return_value=self.draft_repo),
                patch("mie.processing.pipeline.ConfigRepository", return_value=self.config_repo),
                patch("mie.processing.pipeline.PromptManager"),
            ):
                from mie.processing.pipeline import process_message

                await process_message(1)

            # Still filtered since keyword won't match "Кратко" against "реклама"
            self.message_repo.update_status.assert_called_with(1, "filtered")

    async def test_filtered_by_relevance(self) -> None:
        p1, p2, p3, p4, p5 = self._patch_all()
        with p1, p2 as mock_llm_cls, p3 as mock_get_session, p4, p5:
            self._setup_session_repos(mock_get_session)
            llm = MagicMock()
            # Low relevance score, not a question
            classifier_json = '{"relevance_score": 0.1, "category": "other", "is_question": false}'
            llm.invoke_classifier = AsyncMock(return_value=classifier_json)
            mock_llm_cls.return_value = llm

            with (
                patch("mie.processing.pipeline.MessageRepository", return_value=self.message_repo),
                patch("mie.processing.pipeline.GroupRepository", return_value=self.group_repo),
                patch("mie.processing.pipeline.KeywordRepository", return_value=self.keyword_repo),
                patch(
                    "mie.processing.pipeline.BlacklistRepository", return_value=self.blacklist_repo
                ),
                patch("mie.processing.pipeline.DraftRepository", return_value=self.draft_repo),
                patch("mie.processing.pipeline.ConfigRepository", return_value=self.config_repo),
                patch("mie.processing.pipeline.PromptManager") as mock_pm_cls,
            ):
                mock_pm = MagicMock()
                mock_pm.render_relevance_prompt = MagicMock(return_value=("sys", "usr"))
                mock_pm_cls.return_value = mock_pm

                from mie.processing.pipeline import process_message

                await process_message(1)

            self.message_repo.update_relevance.assert_called_once()
            self.message_repo.update_status.assert_called_with(1, "filtered")
            self.draft_repo.create.assert_not_called()

    async def test_circuit_breaker_leaves_status_new(self) -> None:
        p1, p2, p3, p4, p5 = self._patch_all()
        with p1, p2 as mock_llm_cls, p3 as mock_get_session, p4, p5:
            self._setup_session_repos(mock_get_session)
            llm = MagicMock()
            llm.invoke_classifier = AsyncMock(side_effect=CircuitOpenError("open"))
            mock_llm_cls.return_value = llm

            with (
                patch("mie.processing.pipeline.MessageRepository", return_value=self.message_repo),
                patch("mie.processing.pipeline.GroupRepository", return_value=self.group_repo),
                patch("mie.processing.pipeline.KeywordRepository", return_value=self.keyword_repo),
                patch(
                    "mie.processing.pipeline.BlacklistRepository", return_value=self.blacklist_repo
                ),
                patch("mie.processing.pipeline.DraftRepository", return_value=self.draft_repo),
                patch("mie.processing.pipeline.ConfigRepository", return_value=self.config_repo),
                patch("mie.processing.pipeline.PromptManager") as mock_pm_cls,
            ):
                mock_pm = MagicMock()
                mock_pm.render_relevance_prompt = MagicMock(return_value=("sys", "usr"))
                mock_pm_cls.return_value = mock_pm

                from mie.processing.pipeline import process_message

                await process_message(1)

            # Status should NOT be updated — message stays "new"
            self.message_repo.update_status.assert_not_called()

    async def test_draft_generation_error(self) -> None:
        p1, p2, p3, p4, p5 = self._patch_all()
        with p1, p2 as mock_llm_cls, p3 as mock_get_session, p4, p5:
            self._setup_session_repos(mock_get_session)
            llm = MagicMock()
            classifier_json = (
                '{"relevance_score": 0.9, "category": "advertising", "is_question": true}'
            )
            llm.invoke_classifier = AsyncMock(return_value=classifier_json)
            llm.invoke_generator = AsyncMock(side_effect=LLMInvocationError("fail"))
            mock_llm_cls.return_value = llm

            with (
                patch("mie.processing.pipeline.MessageRepository", return_value=self.message_repo),
                patch("mie.processing.pipeline.GroupRepository", return_value=self.group_repo),
                patch("mie.processing.pipeline.KeywordRepository", return_value=self.keyword_repo),
                patch(
                    "mie.processing.pipeline.BlacklistRepository", return_value=self.blacklist_repo
                ),
                patch("mie.processing.pipeline.DraftRepository", return_value=self.draft_repo),
                patch("mie.processing.pipeline.ConfigRepository", return_value=self.config_repo),
                patch("mie.processing.pipeline.PromptManager") as mock_pm_cls,
            ):
                mock_pm = MagicMock()
                mock_pm.render_relevance_prompt = MagicMock(return_value=("sys", "usr"))
                mock_pm.get_system_prompt = AsyncMock(return_value="system")
                mock_pm.render_user_prompt = MagicMock(return_value="user")
                mock_pm_cls.return_value = mock_pm

                from mie.processing.pipeline import process_message

                await process_message(1)

            self.message_repo.update_status.assert_called_with(1, "error")
            self.draft_repo.create.assert_not_called()


# ============================================================
# Notify Owner Tests
# ============================================================


class TestNotifyOwner:
    async def test_correct_inline_keyboard(self) -> None:
        settings = _mock_settings()
        mock_bot_instance = MagicMock()
        mock_msg = MagicMock()
        mock_msg.message_id = 555
        mock_bot_instance.send_message = AsyncMock(return_value=mock_msg)
        mock_bot_instance.session = MagicMock()
        mock_bot_instance.session.close = AsyncMock()

        with patch("mie.processing.pipeline.Bot", return_value=mock_bot_instance):
            from mie.processing.pipeline import _notify_owner

            result = await _notify_owner(
                settings=settings,
                draft_id=10,
                group_title="Чат продавцов",
                author="@seller",
                message_link="https://t.me/c/1234567890/42",
                question_text="Как настроить рекламу?",
                draft_text="Вот ответ на ваш вопрос.",
                confidence=0.85,
                risk_flag=None,
            )

        assert result == 555
        call_kwargs = mock_bot_instance.send_message.call_args.kwargs
        assert "From: @seller" in call_kwargs["text"]
        assert "Message: https://t.me/c/1234567890/42" in call_kwargs["text"]
        keyboard = call_kwargs["reply_markup"]
        buttons = keyboard.inline_keyboard[0]
        assert len(buttons) == 3
        assert buttons[0].text == "Publish"
        assert buttons[0].callback_data == "publish:10"
        assert buttons[1].text == "Edit"
        assert buttons[1].callback_data == "edit:10"
        assert buttons[2].text == "Ignore"
        assert buttons[2].callback_data == "ignore:10"

    async def test_truncates_long_text(self) -> None:
        settings = _mock_settings()
        mock_bot_instance = MagicMock()
        mock_msg = MagicMock()
        mock_msg.message_id = 556
        mock_bot_instance.send_message = AsyncMock(return_value=mock_msg)
        mock_bot_instance.session = MagicMock()
        mock_bot_instance.session.close = AsyncMock()

        long_draft = "A" * 5000

        with patch("mie.processing.pipeline.Bot", return_value=mock_bot_instance):
            from mie.processing.pipeline import _notify_owner

            await _notify_owner(
                settings=settings,
                draft_id=10,
                group_title="G",
                author="@seller",
                message_link="https://t.me/c/1234567890/42",
                question_text="Q",
                draft_text=long_draft,
                confidence=0.5,
                risk_flag=None,
            )

        call_kwargs = mock_bot_instance.send_message.call_args.kwargs
        assert len(call_kwargs["text"]) <= 4003  # 4000 + "..."

    async def test_handles_bot_api_error(self) -> None:
        settings = _mock_settings()
        mock_bot_instance = MagicMock()
        mock_bot_instance.send_message = AsyncMock(side_effect=Exception("Bot API error"))
        mock_bot_instance.session = MagicMock()
        mock_bot_instance.session.close = AsyncMock()

        with patch("mie.processing.pipeline.Bot", return_value=mock_bot_instance):
            from mie.processing.pipeline import _notify_owner

            result = await _notify_owner(
                settings=settings,
                draft_id=10,
                group_title="G",
                author="@seller",
                message_link="https://t.me/c/1234567890/42",
                question_text="Q",
                draft_text="D",
                confidence=0.5,
                risk_flag=None,
            )

        assert result is None


@pytest.mark.parametrize(
    ("chat_id", "expected"),
    [
        (-1001234567890, "https://t.me/c/1234567890/42"),
        (-987654321, None),  # basic group: Telegram has no message links
    ],
)
def test_message_link(chat_id: int, expected: str | None) -> None:
    assert _message_link(chat_id, 42) == expected


@pytest.mark.parametrize(
    ("username", "user_id", "expected"),
    [("seller", 7, "@seller"), (None, 7, "id 7"), (None, None, "unknown")],
)
def test_format_author(username: str | None, user_id: int | None, expected: str) -> None:
    assert _format_author(username, user_id) == expected
