import asyncio
import enum
import json
import re
import time
from typing import TypeVar

import boto3
from botocore.exceptions import ClientError
from pydantic import BaseModel

from mie.llm.exceptions import CircuitOpenError, LLMInvocationError, LLMParseError
from mie.settings import Settings

T = TypeVar("T", bound=BaseModel)

_RETRYABLE_CODES = frozenset(
    {"ThrottlingException", "ServiceUnavailableException", "ModelTimeoutException"}
)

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


class BedrockLLM:
    """Async wrapper around Amazon Bedrock with retry and circuit breaker."""

    def __init__(self, settings: Settings) -> None:
        self._client = boto3.client(
            "bedrock-runtime",
            region_name=settings.aws_region,
        )
        self._model_id = settings.bedrock_model_id
        self._classifier_model_id = settings.bedrock_classifier_model_id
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
    ) -> str:
        if not self._circuit_breaker.allow_request():
            raise CircuitOpenError("Circuit breaker is open")

        resolved_model = model_id or self._model_id
        last_error: Exception | None = None

        for attempt in range(3):
            try:
                result = await asyncio.to_thread(
                    self._invoke_sync, system, user, resolved_model, max_tokens
                )
                self._circuit_breaker.record_success()
                return result
            except ClientError as exc:
                error_code = exc.response.get("Error", {}).get("Code", "")
                if error_code in _RETRYABLE_CODES and attempt < 2:
                    last_error = exc
                    await asyncio.sleep(2**attempt)  # 1s, 2s, 4s
                    continue
                self._circuit_breaker.record_failure()
                raise LLMInvocationError(str(exc)) from exc
            except Exception as exc:
                self._circuit_breaker.record_failure()
                raise LLMInvocationError(str(exc)) from exc

        # Should not reach here, but just in case
        self._circuit_breaker.record_failure()
        raise LLMInvocationError(str(last_error))

    def _invoke_sync(self, system: str, user: str, model_id: str, max_tokens: int) -> str:
        body = json.dumps(
            {
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            }
        )
        response = self._client.invoke_model(
            modelId=model_id,
            contentType="application/json",
            accept="application/json",
            body=body,
        )
        response_body = json.loads(response["body"].read())
        return str(response_body["content"][0]["text"])

    async def invoke_classifier(self, system: str, user: str) -> str:
        return await self.invoke(system, user, model_id=self._classifier_model_id, max_tokens=256)

    async def invoke_generator(self, system: str, user: str) -> str:
        return await self.invoke(system, user, model_id=self._model_id, max_tokens=2048)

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
