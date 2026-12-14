"""Gemini (google-genai) structured output client with retry, error typing, and trace logging."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any, Generic, Optional, TypeVar

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ConfigDict, ValidationError

from report_agent.schemas import StructuredSlideDraft

T = TypeVar("T", bound=BaseModel)

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_RETRY_HTTP_CODES: list[int] = [408, 429, 500, 502, 503, 504, 529]
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)


class LlmClientError(RuntimeError):
    """Base exception for Gemini LLM client errors."""


class MissingApiKeyError(LlmClientError):
    """Raised when GEMINI_API_KEY (or Vertex AI config) is missing or empty."""


class LlmAuthError(LlmClientError):
    """Raised when Gemini rejects credentials or permissions (HTTP 401/403)."""


class LlmModelNotFoundError(LlmClientError):
    """Raised when the configured Gemini model does not exist or is unavailable (HTTP 404)."""


class LlmRateLimitError(LlmClientError):
    """Raised when Gemini quota / rate limit is exhausted after retries (HTTP 429)."""


class LlmTimeoutError(LlmClientError):
    """Raised when the Gemini API call times out."""


class LlmResponseParseError(LlmClientError):
    """Raised when Gemini returns empty text or invalid structured JSON."""


class LlmCallTrace(BaseModel):
    """Audit trace record for a single Gemini API call."""

    model_config = ConfigDict(extra="forbid")

    model_id: str
    temperature: float
    prompt: str
    system_instruction: Optional[str] = None
    raw_response: Optional[str] = None
    latency_ms: float
    success: bool
    error: Optional[str] = None
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    thinking_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    finish_reason: Optional[str] = None
    http_status: Optional[int] = None


@dataclass
class StructuredLlmResult(Generic[T]):
    """Validated Pydantic output paired with its call trace."""

    parsed: T
    trace: LlmCallTrace


def _parse_env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _parse_env_int(name: str, default: Optional[int]) -> Optional[int]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _parse_env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return default


def _strip_json_code_fences(raw_text: str) -> str:
    """Strip surrounding ```json ... ``` markdown fences if a model wraps JSON output."""
    stripped = raw_text.strip()
    match = _JSON_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _extract_usage_fields(response: Any) -> dict[str, Optional[int]]:
    """Extract token counts from response.usage_metadata safely."""
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return {
            "prompt_tokens": None,
            "output_tokens": None,
            "thinking_tokens": None,
            "total_tokens": None,
        }

    def _to_int(val: Any) -> Optional[int]:
        if val is None:
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    return {
        "prompt_tokens": _to_int(getattr(meta, "prompt_token_count", None)),
        "output_tokens": _to_int(getattr(meta, "candidates_token_count", None)),
        "thinking_tokens": _to_int(getattr(meta, "thoughts_token_count", None)),
        "total_tokens": _to_int(getattr(meta, "total_token_count", None)),
    }


def _enum_or_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    name = getattr(val, "name", None)
    if isinstance(name, str) and name:
        return name
    return str(val)


def _extract_finish_and_block_reason(response: Any) -> tuple[Optional[str], Optional[str]]:
    """Extract finish_reason from candidates[0] and block_reason from prompt_feedback safely."""
    finish_reason: Optional[str] = None
    candidates = getattr(response, "candidates", None)
    if isinstance(candidates, (list, tuple)) and candidates:
        finish_reason = _enum_or_str(getattr(candidates[0], "finish_reason", None))

    block_reason: Optional[str] = None
    feedback = getattr(response, "prompt_feedback", None)
    if feedback is not None:
        block_reason = _enum_or_str(getattr(feedback, "block_reason", None))

    return finish_reason, block_reason


def _classify_api_error(
    exc: Exception,
    *,
    model_id: str,
    latency_ms: float,
) -> tuple[LlmClientError, Optional[int]]:
    """Map google-genai APIError / network exceptions to typed LlmClientError subclasses."""
    raw_code = getattr(exc, "code", None) if isinstance(exc, genai_errors.APIError) else getattr(exc, "code", None)
    http_status = raw_code if isinstance(raw_code, int) else None
    err_str = f"{type(exc).__name__}: {exc}"
    lower = err_str.lower()

    if http_status in (401, 403):
        return (
            LlmAuthError(
                f"Xác thực Gemini API thất bại (HTTP {http_status}) cho model '{model_id}'. "
                f"Hãy kiểm tra GEMINI_API_KEY hoặc quyền truy cập: {exc}"
            ),
            http_status,
        )
    if http_status == 404:
        return (
            LlmModelNotFoundError(
                f"Không tìm thấy model Gemini '{model_id}' (HTTP 404). "
                f"Hãy kiểm tra GEMINI_MODEL hoặc tham số --model: {exc}"
            ),
            http_status,
        )
    if http_status == 429:
        return (
            LlmRateLimitError(
                f"Vượt giới hạn tốc độ / quota Gemini API (HTTP 429) sau khi đã retry: {exc}"
            ),
            http_status,
        )
    if (
        http_status in (408, 504)
        or isinstance(exc, TimeoutError)
        or any(tok in lower for tok in ("timeout", "timed out", "deadline"))
    ):
        return (
            LlmTimeoutError(f"Gemini API timeout sau {latency_ms:.0f}ms: {exc}"),
            http_status,
        )
    return (
        LlmClientError(f"Lỗi gọi Gemini API ({model_id}): {exc}"),
        http_status,
    )


class GeminiClient:
    """Single-provider adapter for Google Gemini (google-genai) returning Pydantic schemas."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model_id: Optional[str] = None,
        temperature: float = 0.0,
        timeout_sec: Optional[float] = None,
        load_env: bool = True,
        sdk_client: Optional[Any] = None,
        max_http_retries: Optional[int] = None,
        max_output_tokens: Optional[int] = None,
        thinking_budget: Optional[int] = None,
        use_vertexai: Optional[bool] = None,
        project: Optional[str] = None,
        location: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> None:
        if load_env and sdk_client is None:
            load_dotenv(override=False)

        resolved_key = (api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")).strip()
        resolved_model = (
            (model_id if model_id is not None else os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
            or DEFAULT_GEMINI_MODEL
        )
        resolved_timeout = float(timeout_sec) if timeout_sec is not None else _parse_env_float("GEMINI_TIMEOUT_SEC", 60.0)
        resolved_retries = (
            int(max_http_retries)
            if max_http_retries is not None
            else (_parse_env_int("GEMINI_MAX_RETRIES", 3) or 3)
        )
        resolved_max_output = (
            int(max_output_tokens)
            if max_output_tokens is not None
            else _parse_env_int("GEMINI_MAX_OUTPUT_TOKENS", 2048)
        )
        resolved_thinking = (
            int(thinking_budget) if thinking_budget is not None else _parse_env_int("GEMINI_THINKING_BUDGET", None)
        )
        resolved_vertex = use_vertexai if use_vertexai is not None else _parse_env_bool("GEMINI_USE_VERTEXAI", False)
        resolved_project = (
            (project if project is not None else os.getenv("GOOGLE_CLOUD_PROJECT", "")).strip() or None
        )
        resolved_location = (
            (location if location is not None else os.getenv("GOOGLE_CLOUD_LOCATION", "")).strip() or None
        )
        resolved_base_url = (
            (base_url if base_url is not None else os.getenv("GEMINI_BASE_URL", "")).strip() or None
        )

        self.model_id = resolved_model
        self.temperature = float(temperature)
        self.timeout_sec = max(1.0, resolved_timeout)
        self.max_http_retries = max(1, resolved_retries)
        self.max_output_tokens = resolved_max_output
        self.thinking_budget = resolved_thinking
        self.use_vertexai = bool(resolved_vertex)
        self.project = resolved_project
        self.location = resolved_location
        self.base_url = resolved_base_url
        self.is_mock = sdk_client is not None
        self.traces: list[LlmCallTrace] = []

        if sdk_client is not None:
            self._client = sdk_client
        else:
            retry_options = types.HttpRetryOptions(
                attempts=self.max_http_retries,
                initial_delay=1.5,
                max_delay=30.0,
                exp_base=2.0,
                jitter=1.0,
                http_status_codes=list(DEFAULT_RETRY_HTTP_CODES),
            )
            http_opts_kwargs: dict[str, Any] = {
                "timeout": max(1000, int(self.timeout_sec * 1000)),
                "retry_options": retry_options,
            }
            if self.base_url:
                http_opts_kwargs["base_url"] = self.base_url
            http_options = types.HttpOptions(**http_opts_kwargs)

            if self.use_vertexai:
                if not self.project or not self.location:
                    raise MissingApiKeyError(
                        "Đã bật GEMINI_USE_VERTEXAI=true nhưng thiếu GOOGLE_CLOUD_PROJECT hoặc GOOGLE_CLOUD_LOCATION."
                    )
                self._client = genai.Client(
                    vertexai=True,
                    project=self.project,
                    location=self.location,
                    http_options=http_options,
                )
            else:
                if not resolved_key:
                    raise MissingApiKeyError(
                        "Thiếu GEMINI_API_KEY trong biến môi trường hoặc file .env. "
                        "Hãy copy .env.example thành .env và điền GEMINI_API_KEY (hoặc chạy với --no-llm)."
                    )
                self._client = genai.Client(
                    api_key=resolved_key,
                    http_options=http_options,
                )

    def _resolve_thinking_budget(self) -> Optional[int]:
        if self.thinking_budget is not None:
            return self.thinking_budget
        if self.model_id.lower().startswith("gemini-2.5-flash"):
            return 0
        return None

    def generate_structured(
        self,
        prompt: str,
        response_schema: type[T] = StructuredSlideDraft,  # type: ignore[assignment]
        *,
        system_instruction: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> StructuredLlmResult[T]:
        """Call Gemini with temperature=0 and validate response against response_schema."""
        eff_temp = self.temperature if temperature is None else float(temperature)
        config_kwargs: dict[str, Any] = {
            "temperature": eff_temp,
            "response_mime_type": "application/json",
            "response_json_schema": response_schema.model_json_schema(),
            "system_instruction": system_instruction,
        }
        if self.max_output_tokens is not None and self.max_output_tokens > 0:
            config_kwargs["max_output_tokens"] = self.max_output_tokens
        eff_thinking_budget = self._resolve_thinking_budget()
        if eff_thinking_budget is not None:
            config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=eff_thinking_budget)

        config = types.GenerateContentConfig(**config_kwargs)

        t0 = time.perf_counter()
        raw_text: Optional[str] = None
        try:
            response = self._client.models.generate_content(
                model=self.model_id,
                contents=prompt,
                config=config,
            )
            latency_ms = (time.perf_counter() - t0) * 1000.0
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            err_msg = f"{type(exc).__name__}: {exc}"
            classified_exc, http_status = _classify_api_error(
                exc,
                model_id=self.model_id,
                latency_ms=latency_ms,
            )
            trace = LlmCallTrace(
                model_id=self.model_id,
                temperature=eff_temp,
                prompt=prompt,
                system_instruction=system_instruction,
                raw_response=None,
                latency_ms=latency_ms,
                success=False,
                error=err_msg,
                http_status=http_status,
            )
            self.traces.append(trace)
            raise classified_exc from exc

        usage = _extract_usage_fields(response)
        finish_reason, block_reason = _extract_finish_and_block_reason(response)
        raw_text = getattr(response, "text", None)

        if not raw_text or not str(raw_text).strip():
            reason_parts = [p for p in (f"finish_reason={finish_reason}" if finish_reason else None, f"block_reason={block_reason}" if block_reason else None) if p]
            suffix = f" ({', '.join(reason_parts)})" if reason_parts else ""
            err_msg = f"Gemini trả về phản hồi rỗng (response.text is empty){suffix}."
            self.traces.append(
                LlmCallTrace(
                    model_id=self.model_id,
                    temperature=eff_temp,
                    prompt=prompt,
                    system_instruction=system_instruction,
                    raw_response=raw_text,
                    latency_ms=latency_ms,
                    success=False,
                    error=err_msg,
                    finish_reason=finish_reason,
                    **usage,
                )
            )
            raise LlmResponseParseError(err_msg)

        cleaned_text = _strip_json_code_fences(str(raw_text))
        try:
            parsed = response_schema.model_validate_json(cleaned_text)
        except (ValidationError, ValueError) as exc:
            suffix = f" (finish_reason={finish_reason})" if finish_reason else ""
            err_msg = f"JSON trả về từ Gemini không khớp schema {response_schema.__name__}{suffix}: {exc}"
            self.traces.append(
                LlmCallTrace(
                    model_id=self.model_id,
                    temperature=eff_temp,
                    prompt=prompt,
                    system_instruction=system_instruction,
                    raw_response=raw_text,
                    latency_ms=latency_ms,
                    success=False,
                    error=err_msg,
                    finish_reason=finish_reason,
                    **usage,
                )
            )
            raise LlmResponseParseError(err_msg) from exc

        trace = LlmCallTrace(
            model_id=self.model_id,
            temperature=eff_temp,
            prompt=prompt,
            system_instruction=system_instruction,
            raw_response=raw_text,
            latency_ms=latency_ms,
            success=True,
            error=None,
            finish_reason=finish_reason,
            **usage,
        )
        self.traces.append(trace)
        return StructuredLlmResult(parsed=parsed, trace=trace)

    def health_check(self) -> dict[str, Any]:
        """Verify Gemini API key and configured model availability."""
        t0 = time.perf_counter()
        try:
            info = self._client.models.get(model=self.model_id)
            latency_ms = (time.perf_counter() - t0) * 1000.0
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            classified_exc, _ = _classify_api_error(
                exc,
                model_id=self.model_id,
                latency_ms=latency_ms,
            )
            raise classified_exc from exc

        display_name = getattr(info, "display_name", None) or getattr(info, "name", None) or self.model_id
        return {
            "ok": True,
            "model_id": self.model_id,
            "display_name": display_name,
            "vertexai": self.use_vertexai,
            "latency_ms": round(latency_ms, 1),
        }
