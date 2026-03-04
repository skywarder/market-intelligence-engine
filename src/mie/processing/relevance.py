from __future__ import annotations

import logging

from mie.db.repositories.config import ConfigRepository
from mie.llm.bedrock import BedrockLLM
from mie.llm.exceptions import CircuitOpenError, LLMInvocationError, LLMParseError
from mie.llm.prompts import PromptManager
from mie.llm.schemas import RelevanceResult
from mie.settings import Settings

logger = logging.getLogger(__name__)

_NOT_RELEVANT = RelevanceResult(relevance_score=0.0, category="other", is_question=False)


class RelevanceScorer:
    """Scores message relevance using Haiku LLM classification."""

    def __init__(
        self,
        llm: BedrockLLM,
        prompt_manager: PromptManager,
        config_repo: ConfigRepository,
        settings: Settings,
    ) -> None:
        self._llm = llm
        self._prompt_manager = prompt_manager
        self._config_repo = config_repo
        self._settings = settings

    async def score(self, message_text: str, thread_messages: list[str]) -> RelevanceResult:
        system, user = self._prompt_manager.render_relevance_prompt(message_text, thread_messages)
        try:
            raw = await self._llm.invoke_classifier(system, user)
            return BedrockLLM.parse_json(raw, RelevanceResult)
        except CircuitOpenError:
            raise
        except (LLMInvocationError, LLMParseError) as exc:
            logger.warning("Relevance scoring failed, returning not-relevant: %s", exc)
            return _NOT_RELEVANT

    async def is_relevant(self, result: RelevanceResult) -> bool:
        threshold = await self._config_repo.get(
            "relevance_threshold", self._settings.default_relevance_threshold
        )
        return result.relevance_score >= float(threshold) and result.is_question
