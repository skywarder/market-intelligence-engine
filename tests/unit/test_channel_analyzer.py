from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mie.analyzer.backfill import BackfillRequester
from mie.analyzer.classifier import BatchClassifier, ClassifiedMessage
from mie.analyzer.metrics import ChannelScore, MetricsCalculator
from mie.analyzer.report import ReportFormatter, send_report
from mie.llm.exceptions import CircuitOpenError, LLMInvocationError
from mie.llm.schemas import BatchClassificationItem

# ============================================================
# Helpers
# ============================================================


def _make_message(
    msg_id: int = 1,
    text: str = "Тестовое сообщение",
    telegram_message_id: int = 100,
    group_id: int = 1,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=msg_id,
        text=text,
        telegram_message_id=telegram_message_id,
        group_id=group_id,
    )


def _make_classified(
    msg_id: int = 1,
    is_target: bool = False,
    category: str = "other",
    expertise: int = 1,
    commercial: int = 1,
    text: str = "Тест",
) -> ClassifiedMessage:
    return ClassifiedMessage(
        message=_make_message(msg_id=msg_id, text=text),  # type: ignore[arg-type]
        classification=BatchClassificationItem(
            message_index=msg_id,
            is_target_question=is_target,
            category=category,
            expertise_level=expertise,
            commercial_potential=commercial,
        ),
    )


def _make_group(title: str = "Тестовая группа") -> SimpleNamespace:
    return SimpleNamespace(title=title)


def _make_settings() -> MagicMock:
    s = MagicMock()
    s.redis_url = "redis://localhost:6379/0"
    s.bot_token = "test-token"
    s.owner_telegram_id = 123
    s.bedrock_classifier_model_id = "test-model"
    return s


# ============================================================
# TestBatchClassifier
# ============================================================


class TestBatchClassifier:
    """Tests for BatchClassifier."""

    def _make_classifier(
        self,
        llm: MagicMock | None = None,
        prompt_manager: MagicMock | None = None,
    ) -> BatchClassifier:
        _llm = llm or MagicMock()
        _pm = prompt_manager or MagicMock()
        _pm.render_batch_classification_prompt = MagicMock(return_value=("system", "user"))
        settings = _make_settings()
        return BatchClassifier(_llm, _pm, settings)

    async def test_prefilter_skips_short_messages(self) -> None:
        """Short messages without question markers are skipped."""
        llm = MagicMock()
        llm.invoke = AsyncMock()
        classifier = self._make_classifier(llm=llm)

        msg = _make_message(text="Привет")  # short, no '?', no question word
        result = await classifier.classify_all([msg])  # type: ignore[list-item]

        assert len(result) == 1
        assert result[0].classification.is_target_question is False
        llm.invoke.assert_not_called()

    async def test_prefilter_skips_non_questions(self) -> None:
        """Messages without '?' and without question words are skipped."""
        llm = MagicMock()
        llm.invoke = AsyncMock()
        classifier = self._make_classifier(llm=llm)

        # Long but no question markers
        msg = _make_message(text="Продажи растут каждый день " * 10)
        result = await classifier.classify_all([msg])  # type: ignore[list-item]

        assert len(result) == 1
        assert result[0].classification.is_target_question is False
        llm.invoke.assert_not_called()

    async def test_question_mark_passes_prefilter(self) -> None:
        """Messages with '?' pass the pre-filter and LLM is called."""
        llm = MagicMock()
        llm.invoke = AsyncMock(
            return_value=json.dumps(
                {
                    "items": [
                        {
                            "message_index": 1,
                            "is_target_question": True,
                            "category": "logistics",
                            "expertise_level": 3,
                            "commercial_potential": 4,
                        }
                    ]
                }
            )
        )
        classifier = self._make_classifier(llm=llm)

        msg = _make_message(text="Как отправить товар на склад маркетплейса?")
        result = await classifier.classify_all([msg])  # type: ignore[list-item]

        assert len(result) == 1
        assert result[0].classification.is_target_question is True
        llm.invoke.assert_called_once()

    async def test_question_word_passes_prefilter(self) -> None:
        """Messages with Russian question words pass the pre-filter."""
        llm = MagicMock()
        llm.invoke = AsyncMock(
            return_value=json.dumps(
                {
                    "items": [
                        {
                            "message_index": 1,
                            "is_target_question": True,
                            "category": "pricing",
                            "expertise_level": 2,
                            "commercial_potential": 3,
                        }
                    ]
                }
            )
        )
        classifier = self._make_classifier(llm=llm)

        msg = _make_message(text="подскажите как выставить цену")
        result = await classifier.classify_all([msg])  # type: ignore[list-item]

        assert len(result) == 1
        assert result[0].classification.is_target_question is True
        llm.invoke.assert_called_once()

    async def test_llm_error_returns_defaults(self) -> None:
        """LLM errors produce not-target defaults for all messages."""
        llm = MagicMock()
        llm.invoke = AsyncMock(side_effect=LLMInvocationError("fail"))
        classifier = self._make_classifier(llm=llm)

        msg = _make_message(text="Как настроить рекламу на Озон?")
        result = await classifier.classify_all([msg])  # type: ignore[list-item]

        assert len(result) == 1
        assert result[0].classification.is_target_question is False

    async def test_circuit_open_error_reraised(self) -> None:
        """CircuitOpenError is re-raised, not swallowed."""
        llm = MagicMock()
        llm.invoke = AsyncMock(side_effect=CircuitOpenError("open"))
        classifier = self._make_classifier(llm=llm)

        msg = _make_message(text="Как настроить рекламу на Озон?")
        with pytest.raises(CircuitOpenError):
            await classifier.classify_all([msg])  # type: ignore[list-item]

    async def test_partial_llm_results_fill_defaults(self) -> None:
        """Missing indices in LLM response get default not-target classification."""
        llm = MagicMock()
        # LLM only returns result for index 1, not index 2
        llm.invoke = AsyncMock(
            return_value=json.dumps(
                {
                    "items": [
                        {
                            "message_index": 1,
                            "is_target_question": True,
                            "category": "product_card",
                            "expertise_level": 4,
                            "commercial_potential": 5,
                        }
                    ]
                }
            )
        )
        classifier = self._make_classifier(llm=llm)

        msgs = [
            _make_message(msg_id=1, text="Как создать карточку товара?"),
            _make_message(msg_id=2, text="Как улучшить продажи на Вайлдберриз?"),
        ]
        result = await classifier.classify_all(msgs)  # type: ignore[list-item]

        assert len(result) == 2
        # First message has LLM result
        classified = [r for r in result if r.classification.is_target_question]
        not_classified = [r for r in result if not r.classification.is_target_question]
        assert len(classified) == 1
        assert len(not_classified) == 1

    async def test_batch_splitting(self) -> None:
        """75 messages are split into 2 LLM calls: 50 + 25."""
        llm = MagicMock()

        def _mock_invoke(*_args: object, **_kwargs: object) -> str:
            return json.dumps({"items": []})

        llm.invoke = AsyncMock(side_effect=_mock_invoke)
        classifier = self._make_classifier(llm=llm)

        msgs = [_make_message(msg_id=i, text="Как настроить рекламу на Озон?") for i in range(75)]
        result = await classifier.classify_all(msgs)  # type: ignore[list-item]

        assert len(result) == 75
        assert llm.invoke.call_count == 2


# ============================================================
# TestMetricsCalculator
# ============================================================


class TestMetricsCalculator:
    """Tests for MetricsCalculator."""

    def test_empty_channel(self) -> None:
        calc = MetricsCalculator()
        score = calc.compute([], {}, 30)
        assert score.final_score == 0.0
        assert score.recommendation == "skip"

    def test_all_target_messages(self) -> None:
        classified = [
            _make_classified(msg_id=i, is_target=True, expertise=4, commercial=5)
            for i in range(100)
        ]
        reply_counts = {i: 5 for i in range(100)}
        calc = MetricsCalculator()
        score = calc.compute(classified, reply_counts, 30)
        assert score.target_ratio == 1.0
        assert score.final_score > 60
        assert score.recommendation in ("active", "monitor")

    def test_all_noise(self) -> None:
        classified = [
            _make_classified(msg_id=i, is_target=False, expertise=1, commercial=1)
            for i in range(50)
        ]
        calc = MetricsCalculator()
        score = calc.compute(classified, {}, 30)
        assert score.noise_ratio == 1.0
        assert score.recommendation == "skip"

    def test_mixed_channel(self) -> None:
        classified = [
            _make_classified(msg_id=i, is_target=True, expertise=3, commercial=3)
            for i in range(30)
        ] + [
            _make_classified(msg_id=i + 30, is_target=False, expertise=1, commercial=1)
            for i in range(70)
        ]
        reply_counts = {i: 2 for i in range(10)}
        calc = MetricsCalculator()
        score = calc.compute(classified, reply_counts, 30)
        assert 0 < score.final_score < 100
        assert score.target_ratio == 0.3

    def test_configurable_thresholds(self) -> None:
        classified = [
            _make_classified(msg_id=i, is_target=True, expertise=3, commercial=3)
            for i in range(50)
        ] + [
            _make_classified(msg_id=i + 50, is_target=False, expertise=1, commercial=2)
            for i in range(50)
        ]
        # With very high threshold, should get "skip"
        calc = MetricsCalculator(active_threshold=99, monitor_threshold=98)
        score = calc.compute(classified, {}, 30)
        assert score.recommendation == "skip"

    def test_engagement_calculation(self) -> None:
        classified = [_make_classified(msg_id=1, is_target=True)]
        reply_counts = {1: 3, 2: 7, 3: 10}  # avg = (3+7+10)/3 = 6.67
        calc = MetricsCalculator()
        score = calc.compute(classified, reply_counts, 30)
        assert abs(score.engagement_score - 6.67) < 0.01

    def test_final_score_bounded(self) -> None:
        # All positive signals maxed out
        classified = [
            _make_classified(msg_id=i, is_target=True, expertise=5, commercial=5)
            for i in range(1000)
        ]
        reply_counts = {i: 100 for i in range(1000)}
        calc = MetricsCalculator()
        score = calc.compute(classified, reply_counts, 1)
        assert 0 <= score.final_score <= 100


# ============================================================
# TestReportFormatter
# ============================================================


class TestReportFormatter:
    """Tests for ReportFormatter."""

    def test_all_fields_present(self) -> None:
        formatter = ReportFormatter()
        group = _make_group(title="Продавцы WB")
        score = ChannelScore(
            target_ratio=0.45,
            avg_questions_per_day=3.2,
            engagement_score=4.5,
            expert_score=0.2,
            noise_ratio=0.1,
            final_score=72.0,
            recommendation="active",
        )
        report = formatter.format(group, score, message_count=500)  # type: ignore[arg-type]

        assert "Продавцы WB" in report
        assert "30 дней" in report
        assert "500" in report
        assert "45%" in report
        assert "3.2" in report
        assert "4.5" in report
        assert "20%" in report
        assert "10%" in report
        assert "72 / 100" in report
        assert "Активно участвовать" in report

    def test_recommendation_monitor(self) -> None:
        formatter = ReportFormatter()
        group = _make_group()
        score = ChannelScore(
            target_ratio=0.3,
            avg_questions_per_day=1.0,
            engagement_score=2.0,
            expert_score=0.1,
            noise_ratio=0.2,
            final_score=50.0,
            recommendation="monitor",
        )
        report = formatter.format(group, score, message_count=100)  # type: ignore[arg-type]
        assert "Мониторить" in report

    def test_recommendation_skip(self) -> None:
        formatter = ReportFormatter()
        group = _make_group()
        score = ChannelScore(
            target_ratio=0.0,
            avg_questions_per_day=0.0,
            engagement_score=0.0,
            expert_score=0.0,
            noise_ratio=0.9,
            final_score=5.0,
            recommendation="skip",
        )
        report = formatter.format(group, score, message_count=10)  # type: ignore[arg-type]
        assert "Не стоит внимания" in report

    def test_missing_group_title(self) -> None:
        formatter = ReportFormatter()
        group = _make_group(title=None)  # type: ignore[arg-type]
        score = ChannelScore(
            target_ratio=0.0,
            avg_questions_per_day=0.0,
            engagement_score=0.0,
            expert_score=0.0,
            noise_ratio=0.0,
            final_score=0.0,
            recommendation="skip",
        )
        report = formatter.format(group, score, message_count=0)  # type: ignore[arg-type]
        assert "N/A" in report


# ============================================================
# TestSendReport
# ============================================================


class TestSendReport:
    """Tests for send_report()."""

    @patch("mie.analyzer.report.Bot")
    async def test_success_returns_message_id(self, mock_bot_cls: MagicMock) -> None:
        bot_instance = AsyncMock()
        msg = MagicMock()
        msg.message_id = 42
        bot_instance.send_message = AsyncMock(return_value=msg)
        bot_instance.session = AsyncMock()
        mock_bot_cls.return_value = bot_instance

        settings = _make_settings()
        result = await send_report("Отчёт", settings)
        assert result == 42
        bot_instance.send_message.assert_called_once()

    @patch("mie.analyzer.report.Bot")
    async def test_exception_returns_none(self, mock_bot_cls: MagicMock) -> None:
        bot_instance = AsyncMock()
        bot_instance.send_message = AsyncMock(side_effect=Exception("network error"))
        bot_instance.session = AsyncMock()
        mock_bot_cls.return_value = bot_instance

        settings = _make_settings()
        result = await send_report("Отчёт", settings)
        assert result is None


# ============================================================
# TestBackfillRequester
# ============================================================


class TestBackfillRequester:
    """Tests for BackfillRequester."""

    @patch("mie.analyzer.backfill.aioredis")
    async def test_success_returns_count(self, mock_aioredis: MagicMock) -> None:
        settings = _make_settings()

        # Mock Redis
        mock_redis = AsyncMock()
        mock_aioredis.from_url.return_value = mock_redis

        # Track the published task_id
        published_task_id = None

        async def capture_publish(channel: str, payload: str) -> None:
            nonlocal published_task_id
            data = json.loads(payload)
            published_task_id = data["task_id"]

        mock_redis.publish = AsyncMock(side_effect=capture_publish)

        # Mock PubSub — pubsub() is sync, so use MagicMock for that call
        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.unsubscribe = AsyncMock()
        mock_pubsub.close = AsyncMock()
        mock_redis.pubsub = MagicMock(return_value=mock_pubsub)

        async def listen_generator():  # type: ignore[no-untyped-def]
            # First message: subscription confirmation (skipped)
            yield {"type": "subscribe", "data": 1, "channel": b"mie:backfill_done"}
            # Wait for publish to set task_id, then return matching response
            await asyncio.sleep(0)
            yield {
                "type": "message",
                "data": json.dumps(
                    {
                        "task_id": published_task_id,
                        "group_id": 1,
                        "count": 150,
                    }
                ).encode(),
                "channel": b"mie:backfill_done",
            }

        mock_pubsub.listen = listen_generator

        requester = BackfillRequester(settings)
        count = await requester.request_and_wait(group_id=1, timeout=5)
        assert count == 150

    @patch("mie.analyzer.backfill.aioredis")
    async def test_timeout_raises(self, mock_aioredis: MagicMock) -> None:
        settings = _make_settings()

        mock_redis = AsyncMock()
        mock_aioredis.from_url.return_value = mock_redis
        mock_redis.publish = AsyncMock()

        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.unsubscribe = AsyncMock()
        mock_pubsub.close = AsyncMock()
        mock_redis.pubsub = MagicMock(return_value=mock_pubsub)

        async def listen_forever():  # type: ignore[no-untyped-def]
            yield {"type": "subscribe", "data": 1, "channel": b"mie:backfill_done"}
            # Never yield a matching message
            await asyncio.sleep(100)

        mock_pubsub.listen = listen_forever

        requester = BackfillRequester(settings)
        with pytest.raises(TimeoutError):
            await requester.request_and_wait(group_id=1, timeout=0.1)


# ============================================================
# TestAnalyzeChannel
# ============================================================


class TestAnalyzeChannel:
    """Tests for analyze_channel orchestrator."""

    @patch("mie.analyzer.orchestrator.send_report", new_callable=AsyncMock)
    @patch("mie.analyzer.orchestrator.get_session")
    @patch("mie.analyzer.orchestrator.BackfillRequester")
    @patch("mie.analyzer.orchestrator.BedrockLLM")
    @patch("mie.analyzer.orchestrator.get_settings")
    async def test_happy_path(
        self,
        mock_get_settings: MagicMock,
        mock_llm_cls: MagicMock,
        mock_backfill_cls: MagicMock,
        mock_get_session: MagicMock,
        mock_send_report: AsyncMock,
    ) -> None:
        from mie.analyzer.orchestrator import analyze_channel

        settings = _make_settings()
        mock_get_settings.return_value = settings

        # Backfill
        mock_requester = AsyncMock()
        mock_requester.request_and_wait = AsyncMock(return_value=100)
        mock_backfill_cls.return_value = mock_requester

        # DB session
        mock_session = AsyncMock()
        group = _make_group(title="Test Group")
        messages = [_make_message(msg_id=i, text="Как дела?") for i in range(5)]

        # GroupRepository.get
        mock_group_repo = AsyncMock()
        mock_group_repo.get = AsyncMock(return_value=group)

        # MessageRepository
        mock_msg_repo = AsyncMock()
        mock_msg_repo.get_by_group_and_period = AsyncMock(return_value=messages)
        mock_msg_repo.get_reply_counts_for_group = AsyncMock(return_value={})

        # ConfigRepository
        mock_config_repo = AsyncMock()
        mock_config_repo.get = AsyncMock(return_value=70)

        # ChannelStatsRepository
        mock_stats_repo = AsyncMock()
        mock_stats_repo.create = AsyncMock()

        @asynccontextmanager
        async def session_ctx():  # type: ignore[no-untyped-def]
            yield mock_session

        mock_get_session.side_effect = lambda: session_ctx()

        # Patch repository constructors
        with (
            patch("mie.analyzer.orchestrator.GroupRepository", return_value=mock_group_repo),
            patch("mie.analyzer.orchestrator.MessageRepository", return_value=mock_msg_repo),
            patch("mie.analyzer.orchestrator.ConfigRepository", return_value=mock_config_repo),
            patch(
                "mie.analyzer.orchestrator.ChannelStatsRepository",
                return_value=mock_stats_repo,
            ),
            patch("mie.analyzer.orchestrator.BatchClassifier") as mock_classifier_cls,
            patch("mie.analyzer.orchestrator.PromptManager"),
        ):
            mock_classifier = AsyncMock()
            mock_classifier.classify_all = AsyncMock(
                return_value=[_make_classified(msg_id=i, is_target=True) for i in range(5)]
            )
            mock_classifier_cls.return_value = mock_classifier

            await analyze_channel(group_id=1)

        mock_requester.request_and_wait.assert_called_once_with(1)
        mock_stats_repo.create.assert_called_once()
        mock_send_report.assert_called_once()

    @patch("mie.analyzer.orchestrator.send_report", new_callable=AsyncMock)
    @patch("mie.analyzer.orchestrator.get_session")
    @patch("mie.analyzer.orchestrator.BedrockLLM")
    @patch("mie.analyzer.orchestrator.get_settings")
    async def test_skip_backfill(
        self,
        mock_get_settings: MagicMock,
        mock_llm_cls: MagicMock,
        mock_get_session: MagicMock,
        mock_send_report: AsyncMock,
    ) -> None:
        from mie.analyzer.orchestrator import analyze_channel

        settings = _make_settings()
        mock_get_settings.return_value = settings

        mock_session = AsyncMock()
        group = _make_group(title="Test Group")
        messages = [_make_message(msg_id=1, text="Как дела?")]

        mock_group_repo = AsyncMock()
        mock_group_repo.get = AsyncMock(return_value=group)

        mock_msg_repo = AsyncMock()
        mock_msg_repo.get_by_group_and_period = AsyncMock(return_value=messages)
        mock_msg_repo.get_reply_counts_for_group = AsyncMock(return_value={})

        mock_config_repo = AsyncMock()
        mock_config_repo.get = AsyncMock(return_value=70)

        mock_stats_repo = AsyncMock()
        mock_stats_repo.create = AsyncMock()

        @asynccontextmanager
        async def session_ctx():  # type: ignore[no-untyped-def]
            yield mock_session

        mock_get_session.side_effect = lambda: session_ctx()

        with (
            patch("mie.analyzer.orchestrator.GroupRepository", return_value=mock_group_repo),
            patch("mie.analyzer.orchestrator.MessageRepository", return_value=mock_msg_repo),
            patch("mie.analyzer.orchestrator.ConfigRepository", return_value=mock_config_repo),
            patch(
                "mie.analyzer.orchestrator.ChannelStatsRepository",
                return_value=mock_stats_repo,
            ),
            patch("mie.analyzer.orchestrator.BatchClassifier") as mock_classifier_cls,
            patch("mie.analyzer.orchestrator.PromptManager"),
            patch("mie.analyzer.orchestrator.BackfillRequester") as mock_backfill_cls,
        ):
            mock_classifier = AsyncMock()
            mock_classifier.classify_all = AsyncMock(
                return_value=[_make_classified(msg_id=1, is_target=True)]
            )
            mock_classifier_cls.return_value = mock_classifier

            await analyze_channel(group_id=1, skip_backfill=True)

        mock_backfill_cls.assert_not_called()
        mock_stats_repo.create.assert_called_once()
