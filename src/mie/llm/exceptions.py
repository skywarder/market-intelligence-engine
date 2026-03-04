class LLMError(Exception):
    """Base exception for LLM-related errors."""


class CircuitOpenError(LLMError):
    """Circuit breaker is open — refusing requests."""


class LLMParseError(LLMError):
    """Failed to parse LLM response into expected schema."""


class LLMInvocationError(LLMError):
    """Non-retryable Bedrock invocation error."""
