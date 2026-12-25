import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from pydantic import ValidationError

from mie.llm.bedrock import BedrockLLM, CircuitBreaker
from mie.llm.exceptions import CircuitOpenError, LLMInvocationError, LLMParseError
from mie.llm.prompts import (
    DEFAULT_SYSTEM_PROMPT,
    PromptManager,
)
from mie.llm.schemas import (
    BatchClassificationItem,
    BatchClassificationResult,
    DraftResult,
    MessageContext,
    RelevanceResult,
)

# ============================================================
# Schema Tests
# ============================================================


class TestRelevanceResult:
    def test_valid(self) -> None:
        r = RelevanceResult(relevance_score=0.85, category="logistics", is_question=True)
        assert r.relevance_score == 0.85
        assert r.category == "logistics"
        assert r.is_question is True

    def test_score_out_of_range(self) -> None:
        with pytest.raises(ValidationError):
            RelevanceResult(relevance_score=1.5, category="other", is_question=False)

    def test_score_negative(self) -> None:
        with pytest.raises(ValidationError):
            RelevanceResult(relevance_score=-0.1, category="other", is_question=False)

    def test_invalid_category(self) -> None:
        with pytest.raises(ValidationError):
            RelevanceResult(relevance_score=0.5, category="invalid_cat", is_question=True)

    def test_boundary_scores(self) -> None:
        r0 = RelevanceResult(relevance_score=0.0, category="other", is_question=False)
        r1 = RelevanceResult(relevance_score=1.0, category="conversion", is_question=True)
        assert r0.relevance_score == 0.0
        assert r1.relevance_score == 1.0


class TestDraftResult:
    def test_valid(self) -> None:
        d = DraftResult(draft_answer="Ответ", confidence_score=0.9)
        assert d.draft_answer == "Ответ"
        assert d.confidence_score == 0.9
        assert d.risk_flag is None

    def test_with_risk_flag(self) -> None:
        d = DraftResult(draft_answer="Ответ", confidence_score=0.7, risk_flag="low_confidence")
        assert d.risk_flag == "low_confidence"

    def test_invalid_confidence(self) -> None:
        with pytest.raises(ValidationError):
            DraftResult(draft_answer="text", confidence_score=2.0)


class TestBatchClassificationItem:
    def test_valid(self) -> None:
        item = BatchClassificationItem(
            message_index=0,
            is_target_question=True,
            category="logistics",
            expertise_level=3,
            commercial_potential=4,
        )
        assert item.expertise_level == 3

    def test_expertise_level_clamped_to_min(self) -> None:
        item = BatchClassificationItem(
            message_index=0,
            is_target_question=True,
            category="other",
            expertise_level=0,
            commercial_potential=3,
        )
        assert item.expertise_level == 1

    def test_commercial_potential_clamped_to_max(self) -> None:
        item = BatchClassificationItem(
            message_index=0,
            is_target_question=True,
            category="other",
            expertise_level=3,
            commercial_potential=6,
        )
        assert item.commercial_potential == 5

    def test_batch_result(self) -> None:
        result = BatchClassificationResult(
            items=[
                BatchClassificationItem(
                    message_index=0,
                    is_target_question=True,
                    category="pricing",
                    expertise_level=2,
                    commercial_potential=5,
                )
            ]
        )
        assert len(result.items) == 1


# ============================================================
# Prompt Tests
# ============================================================


class TestPromptManager:
    def _make_manager(self, config_value: str | None = None) -> PromptManager:
        config_repo = MagicMock()
        config_repo.get = AsyncMock(return_value=config_value)
        return PromptManager(config_repo)

    def test_default_system_prompt_asks_for_short_casual_reply(self) -> None:
        assert "развёрнуто" not in DEFAULT_SYSTEM_PROMPT
        assert "максимум 500" in DEFAULT_SYSTEM_PROMPT
        assert "draft_answer" in DEFAULT_SYSTEM_PROMPT

    async def test_get_system_prompt_default(self) -> None:
        manager = self._make_manager(config_value=DEFAULT_SYSTEM_PROMPT)
        prompt = await manager.get_system_prompt()
        assert prompt == DEFAULT_SYSTEM_PROMPT

    async def test_get_system_prompt_custom(self) -> None:
        custom = "Кастомный промпт"
        manager = self._make_manager(config_value=custom)
        prompt = await manager.get_system_prompt()
        assert prompt == custom

    def test_render_user_prompt_full_context(self) -> None:
        config_repo = MagicMock()
        manager = PromptManager(config_repo)
        context = MessageContext(
            target_message="Как настроить рекламу?",
            thread_messages=["Я тоже хочу знать", "Уже пробовал, не помогло"],
            group_title="Чат продавцов",
            group_category="advertising",
            rag_documents=["Документ по рекламе"],
        )
        result = manager.render_user_prompt(context)
        assert "Как настроить рекламу?" in result
        assert "Чат продавцов" in result
        assert "advertising" in result
        assert "Я тоже хочу знать" in result
        assert "Документ по рекламе" in result
        assert "короткий ответ в чат" in result

    def test_render_user_prompt_minimal_context(self) -> None:
        config_repo = MagicMock()
        manager = PromptManager(config_repo)
        context = MessageContext(
            target_message="Простой вопрос",
            group_title="WB Chat",
        )
        result = manager.render_user_prompt(context)
        assert "Простой вопрос" in result
        assert "WB Chat" in result
        assert "Контекст обсуждения" not in result
        assert "Релевантные материалы" not in result

    def test_render_relevance_prompt(self) -> None:
        config_repo = MagicMock()
        manager = PromptManager(config_repo)
        system, user = manager.render_relevance_prompt(
            "Какой процент комиссии?", ["Предыдущее сообщение"]
        )
        assert "классификатор" in system.lower()
        assert "Какой процент комиссии?" in user
        assert "Предыдущее сообщение" in user

    def test_render_batch_classification_prompt(self) -> None:
        config_repo = MagicMock()
        manager = PromptManager(config_repo)
        messages = ["Сообщение 1", "Сообщение 2", "Сообщение 3"]
        system, user = manager.render_batch_classification_prompt(messages)
        assert "классификатор" in system.lower()
        assert "1. Сообщение 1" in user
        assert "2. Сообщение 2" in user
        assert "3. Сообщение 3" in user


# ============================================================
# Circuit Breaker Tests
# ============================================================


class TestCircuitBreaker:
    def test_starts_closed(self) -> None:
        cb = CircuitBreaker()
        assert cb.state == "closed"
        assert cb.allow_request() is True

    def test_opens_after_threshold_failures(self) -> None:
        cb = CircuitBreaker(failure_threshold=5, window_seconds=120)
        for _ in range(5):
            cb.record_failure()
        assert cb.state == "open"
        assert cb.allow_request() is False

    def test_rejects_when_open(self) -> None:
        cb = CircuitBreaker(failure_threshold=2, window_seconds=120, recovery_seconds=300)
        cb.record_failure()
        cb.record_failure()
        assert cb.state == "open"
        assert cb.allow_request() is False

    def test_transitions_to_half_open(self) -> None:
        cb = CircuitBreaker(failure_threshold=2, window_seconds=120, recovery_seconds=0.01)
        cb.record_failure()
        cb.record_failure()
        assert cb.state == "open"
        time.sleep(0.02)
        assert cb.allow_request() is True
        assert cb.state == "half_open"

    def test_closes_on_success_in_half_open(self) -> None:
        cb = CircuitBreaker(failure_threshold=2, window_seconds=120, recovery_seconds=0.01)
        cb.record_failure()
        cb.record_failure()
        time.sleep(0.02)
        cb.allow_request()  # transition to half-open
        assert cb.state == "half_open"
        cb.record_success()
        assert cb.state == "closed"

    def test_resets_failures_on_success(self) -> None:
        cb = CircuitBreaker(failure_threshold=5)
        for _ in range(3):
            cb.record_failure()
        cb.record_success()
        assert cb.state == "closed"
        # Need full threshold again after reset
        for _ in range(4):
            cb.record_failure()
        assert cb.state == "closed"


# ============================================================
# Bedrock Client Tests (mocked boto3)
# ============================================================


def _make_bedrock_response(text: str, input_tokens: int = 100, output_tokens: int = 50) -> dict:
    """Create a mock Bedrock response structure."""
    body_content = json.dumps(
        {
            "content": [{"text": text}],
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        }
    ).encode()
    body_mock = MagicMock()
    body_mock.read.return_value = body_content
    return {"body": body_mock}


def _make_client_error(code: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": "test error"}},
        "InvokeModel",
    )


def _make_llm(
    model_id: str = "us.anthropic.claude-sonnet-5-6",
    classifier_id: str = "us.anthropic.claude-haiku-5-5",
) -> BedrockLLM:
    settings = MagicMock()
    settings.aws_region = "us-east-1"
    settings.bedrock_model_id = model_id
    settings.bedrock_classifier_model_id = classifier_id
    settings.redis_url = "redis://localhost:6379/0"
    with patch("mie.llm.bedrock.boto3.client"):
        return BedrockLLM(settings)


@pytest.fixture(autouse=True)
def mock_redis_track(monkeypatch: pytest.MonkeyPatch) -> None:
    """Suppress Redis calls in all BedrockLLM tests."""
    monkeypatch.setattr(
        "mie.llm.bedrock.BedrockLLM._track_usage",
        AsyncMock(),
    )


class TestBedrockLLM:
    async def test_successful_invocation(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(return_value=_make_bedrock_response("Hello world"))
        result = await llm.invoke("system", "user")
        assert result == "Hello world"

    async def test_retries_on_throttling(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(
            side_effect=[
                _make_client_error("ThrottlingException"),
                _make_bedrock_response("Success after retry"),
            ]
        )
        with patch("mie.llm.bedrock.asyncio.sleep", new_callable=AsyncMock):
            result = await llm.invoke("system", "user")
        assert result == "Success after retry"

    async def test_gives_up_after_retries(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(
            side_effect=[
                _make_client_error("ThrottlingException"),
                _make_client_error("ThrottlingException"),
                _make_client_error("ThrottlingException"),
            ]
        )
        with (
            patch("mie.llm.bedrock.asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(LLMInvocationError),
        ):
            await llm.invoke("system", "user")

    async def test_invoke_classifier_uses_correct_model(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(
            return_value=_make_bedrock_response('{"result": true}')
        )
        await llm.invoke_classifier("system", "user")
        call_args = llm._client.invoke_model.call_args
        body = json.loads(call_args.kwargs.get("body", call_args[1].get("body", "")))
        assert body["max_tokens"] == 256
        assert body["output_config"] == {"effort": "low"}
        assert body["thinking"] == {"type": "disabled"}
        assert call_args.kwargs.get("modelId", call_args[1].get("modelId")) == (
            "us.anthropic.claude-haiku-5-5"
        )

    async def test_invoke_generator_uses_correct_model(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(
            return_value=_make_bedrock_response("Generated draft")
        )
        await llm.invoke_generator("system", "user")
        call_args = llm._client.invoke_model.call_args
        body = json.loads(call_args.kwargs.get("body", call_args[1].get("body", "")))
        assert body["max_tokens"] == 4096
        assert body["output_config"] == {"effort": "low"}
        # Sonnet 5.6 rejects disabled thinking, so the generator must not send it.
        assert "thinking" not in body
        assert call_args.kwargs.get("modelId", call_args[1].get("modelId")) == (
            "us.anthropic.claude-sonnet-5-6"
        )

    async def test_invoke_default_omits_optional_params(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(return_value=_make_bedrock_response("ok"))
        await llm.invoke("system", "user")
        body = json.loads(llm._client.invoke_model.call_args.kwargs["body"])
        assert "output_config" not in body
        assert "thinking" not in body

    async def test_skips_thinking_blocks_and_joins_text(self) -> None:
        llm = _make_llm()
        body_mock = MagicMock()
        body_mock.read.return_value = json.dumps(
            {
                "content": [
                    {"type": "thinking", "thinking": "", "signature": "sig"},
                    {"type": "text", "text": "Первая часть. "},
                    {"type": "text", "text": "Вторая часть."},
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        ).encode()
        llm._client.invoke_model = MagicMock(return_value={"body": body_mock})
        assert await llm.invoke("system", "user") == "Первая часть. Вторая часть."

    async def test_no_text_block_raises(self) -> None:
        llm = _make_llm()
        body_mock = MagicMock()
        body_mock.read.return_value = json.dumps(
            {"content": [], "stop_reason": "refusal", "usage": {}}
        ).encode()
        llm._client.invoke_model = MagicMock(return_value={"body": body_mock})
        track = AsyncMock()
        llm._track_usage = track  # type: ignore[method-assign]
        with pytest.raises(LLMInvocationError, match="refusal"):
            await llm.invoke("system", "user")
        # Tokens are still tracked, and an empty answer is not an outage.
        track.assert_awaited_once()
        assert llm.circuit_breaker.allow_request()
        assert llm.circuit_breaker._failures == []

    async def test_circuit_breaker_blocks_when_open(self) -> None:
        llm = _make_llm()
        # Force circuit open
        for _ in range(5):
            llm.circuit_breaker.record_failure()
        with pytest.raises(CircuitOpenError):
            await llm.invoke("system", "user")

    async def test_track_usage_called_on_success(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(
            return_value=_make_bedrock_response("ok", input_tokens=120, output_tokens=40)
        )
        track = AsyncMock()
        llm._track_usage = track  # type: ignore[method-assign]
        await llm.invoke("system", "user")
        track.assert_awaited_once_with(
            "us.anthropic.claude-sonnet-5-6",
            {"input_tokens": 120, "output_tokens": 40},
        )

    async def test_track_usage_not_called_on_failure(self) -> None:
        llm = _make_llm()
        llm._client.invoke_model = MagicMock(side_effect=_make_client_error("ValidationException"))
        track = AsyncMock()
        llm._track_usage = track  # type: ignore[method-assign]
        with pytest.raises(LLMInvocationError):
            await llm.invoke("system", "user")
        track.assert_not_awaited()


# ============================================================
# JSON Parsing Tests
# ============================================================


class TestParseJson:
    def test_clean_json(self) -> None:
        text = '{"relevance_score": 0.8, "category": "logistics", "is_question": true}'
        result = BedrockLLM.parse_json(text, RelevanceResult)
        assert result.relevance_score == 0.8
        assert result.category == "logistics"

    def test_markdown_wrapped_json(self) -> None:
        text = '```json\n{"relevance_score": 0.5, "category": "other", "is_question": false}\n```'
        result = BedrockLLM.parse_json(text, RelevanceResult)
        assert result.relevance_score == 0.5

    def test_malformed_json(self) -> None:
        with pytest.raises(LLMParseError, match="Invalid JSON"):
            BedrockLLM.parse_json("{broken json", RelevanceResult)

    def test_schema_validation_failure(self) -> None:
        text = '{"relevance_score": 5.0, "category": "other", "is_question": true}'
        with pytest.raises(LLMParseError, match="Schema validation"):
            BedrockLLM.parse_json(text, RelevanceResult)

    def test_parse_batch_result(self) -> None:
        data = {
            "items": [
                {
                    "message_index": 0,
                    "is_target_question": True,
                    "category": "pricing",
                    "expertise_level": 3,
                    "commercial_potential": 4,
                }
            ]
        }
        result = BedrockLLM.parse_json(json.dumps(data), BatchClassificationResult)
        assert len(result.items) == 1
        assert result.items[0].category == "pricing"
