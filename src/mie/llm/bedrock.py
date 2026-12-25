import asyncio
import enum
import json
import logging
import re
import time
from typing import Literal, TypeVar

import boto3
import redis.asyncio as aioredis
from botocore.exceptions import ClientError
from pydantic import BaseModel

from mie.llm.exceptions import CircuitOpenError, LLMInvocationError, LLMParseError
from mie.settings import Settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_RETRYABLE_CODES = frozenset(
    {"ThrottlingException", "ServiceUnavailableException", "ModelTimeoutException"}
)


class _EmptyResponseError(LLMInvocationError):
    """The model responded successfully but produced no text block."""


Effort = Literal["low", "medium", "high", "xhigh", "max"]

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)\n?\s*```", re.DOTALL)


class _State(enum.Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Simple circuit breaker for LLM calls."""

    def __init__(
        self,
        failure_threshold: int = 5,
        window_seconds: float = 120.0,
        recovery_seconds: float = 300.0,
    ) -> None:
        self._failure_threshold = failure_threshold
        self._window_seconds = window_seconds
        self._recovery_seconds = recovery_seconds
        self._state = _State.CLOSED
        self._failures: list[float] = []
        self._opened_at: float = 0.0

    @property
    def state(self) -> str:
        return self._state.value

    def allow_request(self) -> bool:
        if self._state == _State.CLOSED:
            return True
        if self._state == _State.OPEN:
            if time.monotonic() - self._opened_at >= self._recovery_seconds:
                self._state = _State.HALF_OPEN
                return True
            return False
        # HALF_OPEN — allow one probe request
        return True

    def record_success(self) -> None:
        self._failures.clear()
        self._state = _State.CLOSED

    def record_failure(self) -> None:
        now = time.monotonic()
        self._failures.append(now)
        # Remove failures outside the window
        cutoff = now - self._window_seconds
        self._failures = [t for t in self._failures if t > cutoff]
        if len(self._failures) >= self._failure_threshold:
            self._state = _State.OPEN
            self._opened_at = now
            self._failures.clear()


def _short_model_name(model_id: str) -> str:
    """Map a Bedrock model ID to a short human-readable name for Redis keys."""
    lower = model_id.lower()
    if "haiku" in lower:
        return "haiku"
    if "sonnet" in lower:
        return "sonnet"
    if "opus" in lower:
        return "opus"
    return model_id.split("/")[-1].split(":")[0]


class BedrockLLM:
    """Async wrapper around Amazon Bedrock with retry and circuit breaker."""

    def __init__(self, settings: Settings) -> None:
        self._client = boto3.client(
            "bedrock-runtime",
            region_name=settings.aws_region,
        )
        self._model_id = settings.bedrock_model_id
        self._classifier_model_id = settings.bedrock_classifier_model_id
        self._redis_url = settings.redis_url
        self._circuit_breaker = CircuitBreaker()

    @property
    def circuit_breaker(self) -> CircuitBreaker:
        return self._circuit_breaker

    async def invoke(
        self,
        system: str,
        user: str,
        model_id: str | None = None,
        max_tokens: int = 2048,
        effort: Effort | None = None,
        thinking: bool = True,
    ) -> str:
        """Invoke a Claude model on Bedrock and return the concatenated text output.

        ``effort`` maps to ``output_config.effort``. ``thinking=False`` disables thinking,
        which Haiku 5.5 accepts at effort ``high`` or below; Sonnet 5.6 rejects it, so keep
        the default for the generator model.
        """
        if not self._circuit_breaker.allow_request():
            raise CircuitOpenError("Circuit breaker is open")

        resolved_model = model_id or self._model_id
        last_error: Exception | None = None

        for attempt in range(3):
            try:
                text, usage, stop_reason = await asyncio.to_thread(
                    self._invoke_sync, system, user, resolved_model, max_tokens, effort, thinking
                )
                self._circuit_breaker.record_success()
                await self._track_usage(resolved_model, usage)
                if not text:
                    # The model answered (e.g. spent max_tokens on thinking, or refused):
                    # not an outage, so it is not counted by the circuit breaker.
                    raise _EmptyResponseError(
                        f"Model returned no text (stop_reason={stop_reason})"
                    )
                return text
            except ClientError as exc:
                error_code = exc.response.get("Error", {}).get("Code", "")
                if error_code in _RETRYABLE_CODES and attempt < 2:
                    last_error = exc
                    await asyncio.sleep(2**attempt)  # 1s, 2s, 4s
                    continue
                self._circuit_breaker.record_failure()
                raise LLMInvocationError(str(exc)) from exc
            except _EmptyResponseError:
                raise
            except Exception as exc:
                self._circuit_breaker.record_failure()
                raise LLMInvocationError(str(exc)) from exc

        # Should not reach here, but just in case
        self._circuit_breaker.record_failure()
        raise LLMInvocationError(str(last_error))

    def _invoke_sync(
        self,
        system: str,
        user: str,
        model_id: str,
        max_tokens: int,
        effort: Effort | None = None,
        thinking: bool = True,
    ) -> tuple[str, dict[str, int], str | None]:
        request: dict[str, object] = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if effort is not None:
            request["output_config"] = {"effort": effort}
        if not thinking:
            request["thinking"] = {"type": "disabled"}
        body = json.dumps(request)
        response = self._client.invoke_model(
            modelId=model_id,
            contentType="application/json",
            accept="application/json",
            body=body,
        )
        response_body = json.loads(response["body"].read())
        usage: dict[str, int] = response_body.get("usage", {})
        # Claude 5.x models may return thinking blocks before the text; keep text blocks only.
        texts = [
            str(block.get("text", ""))
            for block in response_body.get("content", [])
            if block.get("type", "text") == "text"
        ]
        stop_reason = response_body.get("stop_reason")
        return "".join(texts), usage, str(stop_reason) if stop_reason is not None else None

    async def _track_usage(self, model_id: str, usage: dict[str, int]) -> None:
        """Increment per-model token counters in Redis. Best-effort — never raises."""
        if not usage:
            return
        input_tokens = usage.get("input_tokens", 0)
        output_tokens = usage.get("output_tokens", 0)
        if not input_tokens and not output_tokens:
            return
        name = _short_model_name(model_id)
        try:
            r = aioredis.from_url(self._redis_url)
            async with r:
                pipe = r.pipeline()
                pipe.incrby(f"mie:llm:{name}:input_tokens", input_tokens)
                pipe.incrby(f"mie:llm:{name}:output_tokens", output_tokens)
                pipe.incr(f"mie:llm:{name}:requests")
                await pipe.execute()
        except Exception:
            logger.debug("Failed to track LLM usage in Redis", exc_info=True)

    async def invoke_classifier(self, system: str, user: str) -> str:
        return await self.invoke(
            system,
            user,
            model_id=self._classifier_model_id,
            max_tokens=256,
            effort="low",
            thinking=False,
        )

    async def invoke_generator(self, system: str, user: str) -> str:
        # Sonnet 5.6 always thinks; low effort keeps short replies fast, and the
        # max_tokens headroom covers thinking tokens on top of the ~1000-char answer.
        return await self.invoke(
            system, user, model_id=self._model_id, max_tokens=4096, effort="low"
        )

    @staticmethod
    def parse_json(text: str, schema: type[T]) -> T:
        # Strip markdown code fences if present
        match = _CODE_FENCE_RE.search(text)
        if match:
            text = match.group(1)

        try:
            data = json.loads(text.strip())
        except json.JSONDecodeError as exc:
            raise LLMParseError(f"Invalid JSON: {exc}") from exc

        try:
            return schema.model_validate(data)
        except Exception as exc:
            raise LLMParseError(f"Schema validation failed: {exc}") from exc
