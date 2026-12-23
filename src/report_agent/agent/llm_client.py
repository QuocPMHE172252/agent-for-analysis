"""Provider-agnostic LLM tool-calling adapters with lazy SDK imports and secret redaction."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from typing import Any, Callable, Optional, Sequence, Union
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z\-_]{16,}"),
    re.compile(r"sk-ant-[0-9A-Za-z\-_]{16,}"),
    re.compile(r"sk-[0-9A-Za-z\-_]{16,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{12,}"),
)
_SECRET_ENV_VARS: tuple[str, ...] = (
    "REPORT_AGENT_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
)


def redact_secrets(text: str, *, extra_secrets: Sequence[str] = ()) -> str:
    """Redact API keys and Bearer tokens from logs, traces, and exception messages."""
    cleaned = str(text)
    for env_name in _SECRET_ENV_VARS:
        val = os.environ.get(env_name, "").strip()
        if len(val) >= 8:
            cleaned = cleaned.replace(val, "[REDACTED_API_KEY]")
    for sec in extra_secrets:
        s = str(sec).strip()
        if len(s) >= 8:
            cleaned = cleaned.replace(s, "[REDACTED_API_KEY]")
    for rx in _SECRET_PATTERNS:
        cleaned = rx.sub("[REDACTED_API_KEY]", cleaned)
    return cleaned


class ToolCallRequest(BaseModel):
    """Normalized tool call emitted by any LLM provider."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMResponse(BaseModel):
    """Normalized response from chat_with_tools across OpenAI, Gemini, Anthropic, and Mock."""

    model_config = ConfigDict(extra="forbid")

    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""


class BaseLLMClient(ABC):
    """Unified interface for tool-calling LLM clients."""

    @abstractmethod
    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        system_prompt: Optional[str] = None,
        max_tokens: int = 4096,
        temperature: float = 0.1,
    ) -> LLMResponse:
        """Send messages and tool declarations to the LLM and return a normalized LLMResponse."""


def _to_openai_messages(
    messages: list[dict[str, Any]],
    system_prompt: Optional[str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system_prompt:
        out.append({"role": "system", "content": system_prompt})
    for msg in messages:
        role = str(msg.get("role", "user"))
        if role == "assistant" and msg.get("tool_calls"):
            formatted_tcs = []
            for tc in msg["tool_calls"]:
                args = tc.get("arguments", {})
                args_str = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
                formatted_tcs.append(
                    {
                        "id": str(tc.get("id") or f"call_{uuid4().hex[:8]}"),
                        "type": "function",
                        "function": {
                            "name": str(tc["name"]),
                            "arguments": args_str,
                        },
                    }
                )
            out.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": formatted_tcs,
                }
            )
        elif role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": str(msg.get("tool_call_id", "")),
                    "name": str(msg.get("name", "")),
                    "content": str(msg.get("content", "")),
                }
            )
        else:
            out.append({"role": role, "content": str(msg.get("content", ""))})
    return out


def _to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for t in tools:
        out.append(
            {
                "type": "function",
                "function": {
                    "name": str(t["name"]),
                    "description": str(t.get("description", "")),
                    "parameters": dict(t.get("parameters") or {"type": "object", "properties": {}}),
                },
            }
        )
    return out


def _parse_json_arguments(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if not raw_args:
        return {}
    try:
        parsed = json.loads(str(raw_args))
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        return {}


class OpenAICompatibleClient(BaseLLMClient):
    """OpenAI-compatible client (supports OpenAI, Gemini OpenAI-compat, vLLM/Ollama/OpenRouter).

    Uses lazy `import openai` when installed, or falls back to stdlib `urllib.request`.
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: Optional[str] = None,
        timeout_sec: float = 120.0,
    ) -> None:
        self._api_key = api_key.strip()
        self.model = model.strip()
        self.base_url = (base_url.strip().rstrip("/") if base_url and base_url.strip() else "https://api.openai.com/v1")
        self.timeout_sec = float(timeout_sec)

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        system_prompt: Optional[str] = None,
        max_tokens: int = 4096,
        temperature: float = 0.1,
    ) -> LLMResponse:
        oai_messages = _to_openai_messages(messages, system_prompt)
        oai_tools = _to_openai_tools(tools)

        try:
            import openai  # type: ignore[import-not-found]
        except ImportError:
            return self._chat_via_urllib(
                oai_messages,
                oai_tools,
                max_tokens=max_tokens,
                temperature=temperature,
            )

        try:
            client = openai.OpenAI(
                api_key=self._api_key,
                base_url=self.base_url,
                timeout=self.timeout_sec,
            )
            kwargs: dict[str, Any] = {
                "model": self.model,
                "messages": oai_messages,
                "max_tokens": int(max_tokens),
                "temperature": float(temperature),
            }
            if oai_tools:
                kwargs["tools"] = oai_tools
            resp = client.chat.completions.create(**kwargs)
            choice = resp.choices[0].message
            tcs: list[ToolCallRequest] = []
            for tc in getattr(choice, "tool_calls", None) or []:
                tcs.append(
                    ToolCallRequest(
                        id=str(tc.id),
                        name=str(tc.function.name),
                        arguments=_parse_json_arguments(tc.function.arguments),
                    )
                )
            usage = getattr(resp, "usage", None)
            return LLMResponse(
                content=str(getattr(choice, "content", None) or ""),
                tool_calls=tcs,
                prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                model=str(getattr(resp, "model", self.model) or self.model),
            )
        except Exception as exc:
            raise RuntimeError(
                f"Lỗi gọi OpenAI-compatible API: {redact_secrets(str(exc), extra_secrets=[self._api_key])}"
            ) from None

    def _chat_via_urllib(
        self,
        oai_messages: list[dict[str, Any]],
        oai_tools: list[dict[str, Any]],
        *,
        max_tokens: int,
        temperature: float,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": oai_messages,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
        }
        if oai_tools:
            payload["tools"] = oai_tools

        url = f"{self.base_url}/chat/completions"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            raise RuntimeError(
                f"HTTP {exc.code} khi gọi OpenAI-compatible API: "
                f"{redact_secrets(body, extra_secrets=[self._api_key])}"
            ) from None
        except Exception as exc:
            raise RuntimeError(
                f"Lỗi kết nối OpenAI-compatible API: "
                f"{redact_secrets(str(exc), extra_secrets=[self._api_key])}"
            ) from None

        msg = (raw.get("choices") or [{}])[0].get("message") or {}
        tcs: list[ToolCallRequest] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            tcs.append(
                ToolCallRequest(
                    id=str(tc.get("id") or f"call_{uuid4().hex[:8]}"),
                    name=str(fn.get("name", "")),
                    arguments=_parse_json_arguments(fn.get("arguments")),
                )
            )
        usage = raw.get("usage") or {}
        return LLMResponse(
            content=str(msg.get("content") or ""),
            tool_calls=tcs,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            model=str(raw.get("model") or self.model),
        )


class GoogleGenAIClient(BaseLLMClient):
    """Google GenAI (Gemini) adapter with lazy `google.genai` import."""

    def __init__(self, api_key: str, model: str) -> None:
        self._api_key = api_key.strip()
        self.model = model.strip()

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        system_prompt: Optional[str] = None,
        max_tokens: int = 4096,
        temperature: float = 0.1,
    ) -> LLMResponse:
        try:
            from google import genai  # type: ignore[import-not-found]
            from google.genai import types  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "Chưa cài package 'google-genai'. Hãy cài optional extra: pip install -e '.[agent]'."
            ) from exc

        try:
            client = genai.Client(api_key=self._api_key)
            contents: list[Any] = []
            for msg in messages:
                role = str(msg.get("role", "user"))
                if role == "assistant":
                    parts: list[Any] = []
                    if msg.get("content"):
                        parts.append(types.Part.from_text(text=str(msg["content"])))
                    for tc in msg.get("tool_calls") or []:
                        parts.append(
                            types.Part.from_function_call(
                                name=str(tc["name"]),
                                args=dict(tc.get("arguments") or {}),
                            )
                        )
                    contents.append(types.Content(role="model", parts=parts))
                elif role == "tool":
                    resp_obj = _parse_json_arguments(msg.get("content"))
                    contents.append(
                        types.Content(
                            role="user",
                            parts=[
                                types.Part.from_function_response(
                                    name=str(msg.get("name", "tool")),
                                    response=resp_obj,
                                )
                            ],
                        )
                    )
                else:
                    contents.append(
                        types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=str(msg.get("content", "")))],
                        )
                    )

            fn_decls = [
                types.FunctionDeclaration(
                    name=str(t["name"]),
                    description=str(t.get("description", "")),
                    parameters=dict(t.get("parameters") or {"type": "object", "properties": {}}),
                )
                for t in tools
            ]
            cfg = types.GenerateContentConfig(
                system_instruction=system_prompt,
                max_output_tokens=int(max_tokens),
                temperature=float(temperature),
                tools=[types.Tool(function_declarations=fn_decls)] if fn_decls else None,
            )
            resp = client.models.generate_content(
                model=self.model,
                contents=contents,
                config=cfg,
            )

            tcs: list[ToolCallRequest] = []
            for idx, fc in enumerate(getattr(resp, "function_calls", None) or []):
                tcs.append(
                    ToolCallRequest(
                        id=str(getattr(fc, "id", None) or f"gemini_tc_{idx}_{uuid4().hex[:6]}"),
                        name=str(fc.name),
                        arguments=dict(fc.args or {}),
                    )
                )
            usage = getattr(resp, "usage_metadata", None)
            text_out = ""
            try:
                text_out = str(resp.text or "")
            except Exception:
                text_out = ""
            return LLMResponse(
                content=text_out,
                tool_calls=tcs,
                prompt_tokens=int(getattr(usage, "prompt_token_count", 0) or 0),
                completion_tokens=int(getattr(usage, "candidates_token_count", 0) or 0),
                model=self.model,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Lỗi gọi Google GenAI API: {redact_secrets(str(exc), extra_secrets=[self._api_key])}"
            ) from None


class AnthropicClient(BaseLLMClient):
    """Anthropic Messages API adapter with lazy `anthropic` import."""

    def __init__(self, api_key: str, model: str) -> None:
        self._api_key = api_key.strip()
        self.model = model.strip()

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        system_prompt: Optional[str] = None,
        max_tokens: int = 4096,
        temperature: float = 0.1,
    ) -> LLMResponse:
        try:
            import anthropic  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "Chưa cài package 'anthropic'. Hãy cài optional extra: pip install -e '.[agent]'."
            ) from exc

        try:
            client = anthropic.Anthropic(api_key=self._api_key)
            ant_messages: list[dict[str, Any]] = []
            for msg in messages:
                role = str(msg.get("role", "user"))
                if role == "assistant":
                    blocks: list[dict[str, Any]] = []
                    if msg.get("content"):
                        blocks.append({"type": "text", "text": str(msg["content"])})
                    for tc in msg.get("tool_calls") or []:
                        blocks.append(
                            {
                                "type": "tool_use",
                                "id": str(tc.get("id") or f"toolu_{uuid4().hex[:8]}"),
                                "name": str(tc["name"]),
                                "input": dict(tc.get("arguments") or {}),
                            }
                        )
                    ant_messages.append({"role": "assistant", "content": blocks or ""})
                elif role == "tool":
                    ant_messages.append(
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": str(msg.get("tool_call_id", "")),
                                    "content": str(msg.get("content", "")),
                                }
                            ],
                        }
                    )
                else:
                    ant_messages.append({"role": "user", "content": str(msg.get("content", ""))})

            ant_tools = [
                {
                    "name": str(t["name"]),
                    "description": str(t.get("description", "")),
                    "input_schema": dict(t.get("parameters") or {"type": "object", "properties": {}}),
                }
                for t in tools
            ]
            kwargs: dict[str, Any] = {
                "model": self.model,
                "messages": ant_messages,
                "max_tokens": int(max_tokens),
                "temperature": float(temperature),
            }
            if system_prompt:
                kwargs["system"] = system_prompt
            if ant_tools:
                kwargs["tools"] = ant_tools

            resp = client.messages.create(**kwargs)
            text_parts: list[str] = []
            tcs: list[ToolCallRequest] = []
            for block in getattr(resp, "content", None) or []:
                btype = getattr(block, "type", "")
                if btype == "text":
                    text_parts.append(str(getattr(block, "text", "")))
                elif btype == "tool_use":
                    tcs.append(
                        ToolCallRequest(
                            id=str(getattr(block, "id", f"toolu_{uuid4().hex[:8]}")),
                            name=str(getattr(block, "name", "")),
                            arguments=dict(getattr(block, "input", None) or {}),
                        )
                    )
            usage = getattr(resp, "usage", None)
            return LLMResponse(
                content="\n".join(text_parts),
                tool_calls=tcs,
                prompt_tokens=int(getattr(usage, "input_tokens", 0) or 0),
                completion_tokens=int(getattr(usage, "output_tokens", 0) or 0),
                model=str(getattr(resp, "model", self.model) or self.model),
            )
        except Exception as exc:
            raise RuntimeError(
                f"Lỗi gọi Anthropic API: {redact_secrets(str(exc), extra_secrets=[self._api_key])}"
            ) from None


ScriptedTurn = Union[LLMResponse, Callable[..., LLMResponse]]


class MockLLMClient(BaseLLMClient):
    """Deterministic scripted LLM client for offline unit tests and eval suites."""

    def __init__(
        self,
        scripted_turns: Sequence[ScriptedTurn],
        *,
        model: str = "mock-llm",
    ) -> None:
        self._turns: list[ScriptedTurn] = list(scripted_turns)
        self._cursor: int = 0
        self.model = model
        self.calls: list[dict[str, Any]] = []

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        system_prompt: Optional[str] = None,
        max_tokens: int = 4096,
        temperature: float = 0.1,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": [t["name"] for t in tools],
                "system_prompt": system_prompt,
            }
        )
        if self._cursor >= len(self._turns):
            raise RuntimeError(
                f"MockLLMClient hết lượt kịch bản (đã gọi {self._cursor + 1} lượt, chỉ có {len(self._turns)})."
            )
        turn = self._turns[self._cursor]
        self._cursor += 1
        if callable(turn):
            resp = turn(messages, tools, system_prompt)
        else:
            resp = turn
        if not resp.model:
            resp = resp.model_copy(update={"model": self.model})
        return resp


def create_llm_client_from_env() -> BaseLLMClient:
    """Create a concrete LLM client from REPORT_AGENT_* environment variables."""
    provider = os.environ.get("REPORT_AGENT_PROVIDER", "openai").strip().lower()
    model = os.environ.get("REPORT_AGENT_MODEL", "").strip()
    base_url = os.environ.get("REPORT_AGENT_BASE_URL", "").strip() or None

    api_key = os.environ.get("REPORT_AGENT_API_KEY", "").strip()
    if not api_key:
        fallback_map = {
            "openai": "OPENAI_API_KEY",
            "gemini": "GEMINI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
        }
        fb_var = fallback_map.get(provider)
        if fb_var:
            api_key = os.environ.get(fb_var, "").strip()

    if not api_key:
        raise ValueError(
            f"Thiếu API key cho provider '{provider}'. Hãy thiết lập biến môi trường REPORT_AGENT_API_KEY."
        )

    if provider == "openai":
        return OpenAICompatibleClient(
            api_key=api_key,
            model=model or "gpt-4o-mini",
            base_url=base_url,
        )
    if provider == "gemini":
        if base_url:
            return OpenAICompatibleClient(
                api_key=api_key,
                model=model or "gemini-2.5-flash",
                base_url=base_url,
            )
        return GoogleGenAIClient(
            api_key=api_key,
            model=model or "gemini-2.5-flash",
        )
    if provider == "anthropic":
        return AnthropicClient(
            api_key=api_key,
            model=model or "claude-3-5-sonnet-latest",
        )
    raise ValueError(
        f"REPORT_AGENT_PROVIDER không hợp lệ: '{provider}' (chỉ hỗ trợ 'openai', 'gemini', 'anthropic')."
    )
