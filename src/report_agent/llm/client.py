"""Gemini (google-genai) structured output client with trace logging and error handling."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Generic, Optional, TypeVar

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, ConfigDict, ValidationError

from report_agent.schemas import StructuredSlideDraft

T = TypeVar("T", bound=BaseModel)

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"


class LlmClientError(RuntimeError):
    """Base exception for Gemini LLM client errors."""


class MissingApiKeyError(LlmClientError):
    """Raised when GEMINI_API_KEY is missing or empty."""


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


@dataclass
class StructuredLlmResult(Generic[T]):
    """Validated Pydantic output paired with its call trace."""

    parsed: T
    trace: LlmCallTrace


class GeminiClient:
    """Single-provider adapter for Google Gemini (google-genai) returning Pydantic schemas."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model_id: Optional[str] = None,
        temperature: float = 0.0,
        timeout_sec: float = 60.0,
        load_env: bool = True,
        sdk_client: Optional[Any] = None,
    ) -> None:
        if load_env and sdk_client is None:
            load_dotenv(override=False)

        resolved_key = (api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")).strip()
        resolved_model = (
            (model_id if model_id is not None else os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
            or DEFAULT_GEMINI_MODEL
        )

        self.model_id = resolved_model
        self.temperature = float(temperature)
        self.timeout_sec = float(timeout_sec)
        self.traces: list[LlmCallTrace] = []

        if sdk_client is not None:
            self._client = sdk_client
        else:
            if not resolved_key:
                raise MissingApiKeyError(
                    "Thiếu GEMINI_API_KEY trong biến môi trường hoặc file .env. "
                    "Hãy copy .env.example thành .env và điền GEMINI_API_KEY (hoặc chạy với --no-llm)."
                )
            self._client = genai.Client(
                api_key=resolved_key,
                http_options=types.HttpOptions(timeout=max(1000, int(self.timeout_sec * 1000))),
            )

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
        config = types.GenerateContentConfig(
            temperature=eff_temp,
            response_mime_type="application/json",
            response_json_schema=response_schema.model_json_schema(),
            system_instruction=system_instruction,
        )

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
            trace = LlmCallTrace(
                model_id=self.model_id,
                temperature=eff_temp,
                prompt=prompt,
                system_instruction=system_instruction,
                raw_response=None,
                latency_ms=latency_ms,
                success=False,
                error=err_msg,
            )
            self.traces.append(trace)
            lower = err_msg.lower()
            if isinstance(exc, TimeoutError) or any(tok in lower for tok in ("timeout", "timed out", "deadline")):
                raise LlmTimeoutError(f"Gemini API timeout sau {latency_ms:.0f}ms: {exc}") from exc
            raise LlmClientError(f"Lỗi gọi Gemini API ({self.model_id}): {exc}") from exc

        raw_text = getattr(response, "text", None)
        if not raw_text or not str(raw_text).strip():
            err_msg = "Gemini trả về phản hồi rỗng (response.text is empty)."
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
                )
            )
            raise LlmResponseParseError(err_msg)

        try:
            parsed = response_schema.model_validate_json(raw_text)
        except (ValidationError, ValueError) as exc:
            err_msg = f"JSON trả về từ Gemini không khớp schema {response_schema.__name__}: {exc}"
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
        )
        self.traces.append(trace)
        return StructuredLlmResult(parsed=parsed, trace=trace)
