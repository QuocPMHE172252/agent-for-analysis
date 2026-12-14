"""Single-provider Gemini LLM adapter package."""

from report_agent.llm.client import (
    GeminiClient,
    LlmAuthError,
    LlmCallTrace,
    LlmClientError,
    LlmModelNotFoundError,
    LlmRateLimitError,
    LlmResponseParseError,
    LlmTimeoutError,
    MissingApiKeyError,
    StructuredLlmResult,
)

__all__ = [
    "GeminiClient",
    "LlmAuthError",
    "LlmCallTrace",
    "LlmClientError",
    "LlmModelNotFoundError",
    "LlmRateLimitError",
    "LlmResponseParseError",
    "LlmTimeoutError",
    "MissingApiKeyError",
    "StructuredLlmResult",
]
