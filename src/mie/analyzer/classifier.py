from __future__ import annotations

import logging
from dataclasses import dataclass

from mie.db.models import Message
from mie.llm.bedrock import BedrockLLM
from mie.llm.exceptions import CircuitOpenError, LLMInvocationError, LLMParseError
from mie.llm.prompts import PromptManager
from mie.llm.schemas import BatchClassificationItem, BatchClassificationResult
from mie.settings import Settings

logger = logging.getLogger(__name__)

_BATCH_SIZE = 50

_QUESTION_WORDS = frozenset(
    {
        "кто",
        "что",
        "где",
        "когда",
        "как",
        "почему",
        "зачем",
        "сколько",
        "какой",
        "какая",
        "какое",
        "какие",
        "чем",
        "куда",
        "откуда",
        "можно",
        "нужно",
        "стоит",
        "подскажите",
        "посоветуйте",
        "помогите",
    }
)

_DEFAULT_ITEM = BatchClassificationItem(
    message_index=0,
    is_target_question=False,
    category="other",
    expertise_level=1,
    commercial_potential=1,
)


@dataclass
class ClassifiedMessage:
    message: Message
    classification: BatchClassificationItem


class BatchClassifier:
    """Classifies messages in batches using LLM with a pre-filter."""

    def __init__(
        self,
        llm: BedrockLLM,
        prompt_manager: PromptManager,
        settings: Settings,
    ) -> None:
        self._llm = llm
        self._prompt_manager = prompt_manager
        self._settings = settings

    def _is_potential_question(self, text: str) -> bool:
        if "?" in text:
            return True
        words = set(text.lower().split())
        return bool(_QUESTION_WORDS & words)

    async def classify_all(self, messages: list[Message]) -> list[ClassifiedMessage]:
        """Classify messages: pre-filter then LLM batch classification.

        Raises CircuitOpenError if the circuit breaker is open.
        """
        results: list[ClassifiedMessage] = []
        llm_eligible: list[Message] = []

        for msg in messages:
            if not msg.text or not self._is_potential_question(msg.text):
                results.append(
                    ClassifiedMessage(
                        message=msg,
                        classification=BatchClassificationItem(
                            message_index=0,
                            is_target_question=False,
                            category="other",
                            expertise_level=1,
                            commercial_potential=1,
                        ),
                    )
                )
            else:
                llm_eligible.append(msg)

        # Process LLM-eligible messages in batches
        for i in range(0, len(llm_eligible), _BATCH_SIZE):
            batch = llm_eligible[i : i + _BATCH_SIZE]
            batch_results = await self._classify_batch(batch)
            results.extend(batch_results)

        return results

    async def _classify_batch(self, batch: list[Message]) -> list[ClassifiedMessage]:
        """Classify a single batch via LLM. Re-raises CircuitOpenError."""
        texts = [msg.text or "" for msg in batch]
        system, user = self._prompt_manager.render_batch_classification_prompt(texts)

        try:
            raw = await self._llm.invoke(
                system,
                user,
                model_id=self._settings.bedrock_classifier_model_id,
                max_tokens=4096,
                effort="low",
                thinking=False,
            )
            parsed = BedrockLLM.parse_json(raw, BatchClassificationResult)
        except CircuitOpenError:
            raise
        except (LLMInvocationError, LLMParseError) as exc:
            logger.error("Batch classification failed: %s", exc)
            return [
                ClassifiedMessage(
                    message=msg,
                    classification=BatchClassificationItem(
                        message_index=idx + 1,
                        is_target_question=False,
                        category="other",
                        expertise_level=1,
                        commercial_potential=1,
                    ),
                )
                for idx, msg in enumerate(batch)
            ]

        # Map results by message_index (1-based, matching Jinja loop.index)
        index_map: dict[int, BatchClassificationItem] = {
            item.message_index: item for item in parsed.items
        }

        results: list[ClassifiedMessage] = []
        for idx, msg in enumerate(batch):
            item = index_map.get(idx + 1)
            if item is None:
                item = BatchClassificationItem(
                    message_index=idx + 1,
                    is_target_question=False,
                    category="other",
                    expertise_level=1,
                    commercial_potential=1,
                )
            results.append(ClassifiedMessage(message=msg, classification=item))

        return results
