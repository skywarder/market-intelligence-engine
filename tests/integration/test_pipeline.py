"""Integration tests for the message processing pipeline.

These tests use a real PostgreSQL database (via testcontainers) and mock only
the LLM and Bot API (external services).
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.repositories.blacklist import BlacklistRepository
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository
from mie.db.repositories.keywords import KeywordRepository
from mie.db.repositories.messages import MessageRepository


def _mock_settings() -> MagicMock:
    s = MagicMock()
    s.default_relevance_threshold = 0.5
    s.default_daily_publish_limit = 5
    s.default_min_publish_interval_minutes = 10
    s.default_quiet_hours_start = 23
    s.default_quiet_hours_end = 7
    s.default_publish_delay_min = 30
    s.default_publish_delay_max = 120
    s.default_max_thread_replies = 10
    s.default_max_message_age_hours = 2
    s.default_min_message_length = 20
    s.bot_token = "fake:token"
    s.owner_telegram_id = 12345
    s.aws_region = "us-east-1"
    s.bedrock_model_id = "model"
    s.bedrock_classifier_model_id = "classifier"
    return s


@pytest.fixture
async def group(session: AsyncSession) -> object:
    repo = GroupRepository(session)
    return await repo.create(telegram_chat_id=-5001001, title="Test Group")


@pytest.fixture
async def keyword(session: AsyncSession) -> None:
    repo = KeywordRepository(session)
    await repo.add("маркетплейс")


class TestPipelineHappyPath:
    async def test_message_produces_draft(
        self, session: AsyncSession, group: object, keyword: None
    ) -> None:
        """Happy path: message with keyword → LLM relevant → draft generated."""
        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(
            group_id=group.id,  # type: ignore[attr-defined]
            telegram_message_id=1,
            user_id=99,
            username="seller",
            text="Как увеличить продажи на маркетплейсе? Подскажите стратегию.",
        )
        await session.commit()
        message_id = msg.id

        relevance_json = json.dumps(
            {"relevance_score": 0.9, "category": "conversion", "is_question": True}
        )
        draft_json = json.dumps(
            {
                "draft_answer": "Вот рекомендации по увеличению продаж...",
                "confidence_score": 0.85,
                "risk_flag": None,
            }
        )

        mock_llm = AsyncMock()
        mock_llm.invoke_classifier = AsyncMock(return_value=relevance_json)
        mock_llm.invoke_generator = AsyncMock(return_value=draft_json)

        with (
            patch("mie.processing.pipeline.get_settings", return_value=_mock_settings()),
            patch("mie.processing.pipeline.BedrockLLM", return_value=mock_llm),
            patch("mie.processing.pipeline.get_session") as mock_get_session,
            patch("mie.processing.pipeline._notify_owner", new_callable=AsyncMock) as mock_notify,
        ):
            mock_notify.return_value = 777

            # Make get_session return a context manager that yields our test session
            cm = AsyncMock()
            cm.__aenter__ = AsyncMock(return_value=session)
            cm.__aexit__ = AsyncMock(return_value=False)
            mock_get_session.return_value = cm

            from mie.processing.pipeline import process_message

            await process_message(message_id)

        # Verify draft was created
        draft_repo = DraftRepository(session)
        draft = await draft_repo.get_by_message_id(message_id)
        assert draft is not None
        assert draft.generated_text == "Вот рекомендации по увеличению продаж..."
        assert draft.status == "pending"
        assert draft.confidence_score == pytest.approx(0.85)

        # Verify message status
        updated_msg = await msg_repo.get(message_id)
        assert updated_msg is not None
        assert updated_msg.status == "draft"


class TestPipelineKeywordFilter:
    async def test_no_keyword_match_filters_message(
        self, session: AsyncSession, group: object, keyword: None
    ) -> None:
        """Message without matching keyword is filtered out."""
        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(
            group_id=group.id,  # type: ignore[attr-defined]
            telegram_message_id=2,
            user_id=100,
            text="Привет, как дела? Просто болтаем тут о погоде.",
        )
        await session.commit()
        message_id = msg.id

        with (
            patch("mie.processing.pipeline.get_settings", return_value=_mock_settings()),
            patch("mie.processing.pipeline.BedrockLLM") as mock_llm_cls,
            patch("mie.processing.pipeline.get_session") as mock_get_session,
        ):
            cm = AsyncMock()
            cm.__aenter__ = AsyncMock(return_value=session)
            cm.__aexit__ = AsyncMock(return_value=False)
            mock_get_session.return_value = cm

            from mie.processing.pipeline import process_message

            await process_message(message_id)

            # LLM should never be called
            mock_llm_cls.return_value.invoke_classifier.assert_not_called()

        updated_msg = await msg_repo.get(message_id)
        assert updated_msg is not None
        assert updated_msg.status == "filtered"

        # No draft created
        draft_repo = DraftRepository(session)
        draft = await draft_repo.get_by_message_id(message_id)
        assert draft is None


class TestPipelineAntiSpam:
    async def test_blacklisted_user_filtered(
        self, session: AsyncSession, group: object, keyword: None
    ) -> None:
        """Message from blacklisted user is filtered by anti-spam."""
        blacklist_repo = BlacklistRepository(session)
        await blacklist_repo.add(55555, reason="spam")

        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(
            group_id=group.id,  # type: ignore[attr-defined]
            telegram_message_id=3,
            user_id=55555,
            username="spammer",
            text="Как продавать на маркетплейсе? Нужен совет по карточкам.",
        )
        await session.commit()
        message_id = msg.id

        with (
            patch("mie.processing.pipeline.get_settings", return_value=_mock_settings()),
            patch("mie.processing.pipeline.BedrockLLM") as mock_llm_cls,
            patch("mie.processing.pipeline.get_session") as mock_get_session,
        ):
            cm = AsyncMock()
            cm.__aenter__ = AsyncMock(return_value=session)
            cm.__aexit__ = AsyncMock(return_value=False)
            mock_get_session.return_value = cm

            from mie.processing.pipeline import process_message

            await process_message(message_id)

            # LLM should never be called
            mock_llm_cls.return_value.invoke_classifier.assert_not_called()

        updated_msg = await msg_repo.get(message_id)
        assert updated_msg is not None
        assert updated_msg.status == "filtered"
