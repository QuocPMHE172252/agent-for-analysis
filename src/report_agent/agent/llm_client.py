"""Provider-agnostic LLM tool-calling adapters with lazy SDK imports and secret redaction."""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Callable, Optional, Sequence, TypeVar, Union
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)
_R = TypeVar("_R")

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
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-20250514"
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BASE_DELAY_SEC = 2.0
DEFAULT_RETRY_MAX_DELAY_SEC = 65.0
_REASONING_MODEL_RE = re.compile(
    r"^(?:.*/)?(?:o1(?:$|[-_.])|o3(?:$|[-_.])|o4(?:$|[-_.])|gpt-5(?:$|[-_.]))",
    re.IGNORECASE,
)
_TRANSIENT_HTTP_CODES = frozenset({429, 503, 529})
_TRANSIENT_ERROR_RE = re.compile(
    r"(?:\b(?:429|503|529)\b|RESOURCE_EXHAUSTED|UNAVAILABLE|rate[\s_-]?limit|overloaded|high demand|too many requests)",
    re.IGNORECASE,
)
_RETRY_DELAY_RE = re.compile(
    r"(?:retry\s+in\s+(\d+(?:\.\d+)?)s|retryDelay['\"]?\s*:\s*['\"]?(\d+(?:\.\d+)?)s)",
    re.IGNORECASE,
)


def _is_transient_api_error(exc: Exception) -> bool:
    """Return True if exception looks like a retryable 429/503/529 rate-limit or overload error."""
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and val in _TRANSIENT_HTTP_CODES:
            return True
    return bool(_TRANSIENT_ERROR_RE.search(str(exc)))


def _extract_retry_delay_sec(
    exc: Exception,
    attempt: int,
    *,
    base_delay_sec: float = DEFAULT_RETRY_BASE_DELAY_SEC,
    max_delay_sec: float = DEFAULT_RETRY_MAX_DELAY_SEC,
) -> float:
    """Compute retry delay respecting Retry-After / Gemini retryDelay when available."""
    headers = getattr(exc, "headers", None)
    if headers is not None and hasattr(headers, "get"):
        ra = headers.get("Retry-After") or headers.get("retry-after")
        if ra is not None:
            try:
                return max(1.0, min(float(str(ra).strip()) + 1.0, max_delay_sec))
            except ValueError:
                pass
    m = _RETRY_DELAY_RE.search(str(exc))
    if m:
        raw_sec = m.group(1) or m.group(2)
        if raw_sec:
            try:
                return max(1.0, min(float(raw_sec) + 1.0, max_delay_sec))
            except ValueError:
                pass
    return max(0.0, min(base_delay_sec * (2**attempt), max_delay_sec))


def _call_with_transient_retry(
    fn: Callable[[], _R],
    *,
    provider_label: str,
    extra_secrets: Sequence[str] = (),
    max_retries: int = DEFAULT_MAX_RETRIES,
    base_delay_sec: float = DEFAULT_RETRY_BASE_DELAY_SEC,
    max_delay_sec: float = DEFAULT_RETRY_MAX_DELAY_SEC,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> _R:
    """Invoke an LLM API call with automatic backoff retry on transient 429/503/529 errors."""
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt >= max_retries or not _is_transient_api_error(exc):
                raise
            delay = _extract_retry_delay_sec(
                exc,
                attempt,
                base_delay_sec=base_delay_sec,
                max_delay_sec=max_delay_sec,
            )
            logger.warning(
                "[%s] Lỗi tạm thời 429/503 (lần %d/%d), tự động thử lại sau %.1fs: %s",
                provider_label,
                attempt + 1,
                max_retries,
                delay,
                redact_secrets(str(exc)[:220], extra_secrets=extra_secrets),
            )
            sleep_fn(delay)
    raise RuntimeError("Unreachable retry loop exit.")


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
    raw_arguments_error: Optional[str] = None


class LLMResponse(BaseModel):
    """Normalized response from chat_with_tools across OpenAI, Gemini, Anthropic, and Mock."""

    model_config = ConfigDict(extra="forbid")

    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    provider_parts: Optional[list[Any]] = None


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


def _parse_json_arguments(raw_args: Any) -> tuple[dict[str, Any], Optional[str]]:
    if isinstance(raw_args, Mapping):
        return dict(raw_args), None
    if raw_args is None:
        return {}, None
    if isinstance(raw_args, str):
        if not raw_args.strip():
            return {}, None
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return {}, f"Malformed tool JSON arguments: {exc.msg}"
        if not isinstance(parsed, dict):
            return {}, "Tool arguments phải là JSON object."
        return parsed, None
    return {}, "Tool arguments phải là JSON object."


def _parse_tool_response_dict(raw_content: Any) -> dict[str, Any]:
    """Parse tool response payload into a JSON object dict for Gemini FunctionResponse."""
    if isinstance(raw_content, Mapping):
        return dict(raw_content)
    if raw_content is None:
        return {"result": ""}
    if isinstance(raw_content, str):
        if not raw_content.strip():
            return {"result": ""}
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError:
            return {"result": raw_content}
        if isinstance(parsed, dict):
            return parsed
        return {"result": parsed}
    return {"result": raw_content}


def _is_openai_reasoning_model(model: str) -> bool:
    return bool(_REASONING_MODEL_RE.match(str(model).strip()))


def _build_openai_payload(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    system_prompt: Optional[str] = None,
    max_tokens: int = 4096,
    temperature: float = 0.1,
) -> dict[str, Any]:
    """Build an OpenAI-compatible chat completions request payload (pure function)."""
    oai_messages = _to_openai_messages(messages, system_prompt)
    oai_tools = _to_openai_tools(tools)
    payload: dict[str, Any] = {
        "model": str(model).strip(),
        "messages": oai_messages,
    }
    if _is_openai_reasoning_model(model):
        payload["max_completion_tokens"] = int(max_tokens)
    else:
        payload["max_tokens"] = int(max_tokens)
        payload["temperature"] = float(temperature)
    if oai_tools:
        payload["tools"] = oai_tools
    return payload


def _normalize_gemini_json_schema(schema: Any) -> Any:
    """Recursively normalize JSON Schema so no OBJECT node has empty properties."""
    if isinstance(schema, list):
        return [_normalize_gemini_json_schema(item) for item in schema]
    if not isinstance(schema, Mapping):
        return schema

    out: dict[str, Any] = {}
    for key, val in schema.items():
        if key == "properties" and isinstance(val, Mapping):
            out["properties"] = {
                str(pk): _normalize_gemini_json_schema(pv) for pk, pv in val.items()
            }
        elif key in {"items", "additionalProperties"} and isinstance(val, Mapping):
            out[key] = _normalize_gemini_json_schema(val)
        elif key in {"anyOf", "oneOf", "allOf"} and isinstance(val, list):
            out[key] = [_normalize_gemini_json_schema(item) for item in val]
        else:
            out[key] = val

    node_type = out.get("type")
    if isinstance(node_type, str) and node_type.lower() == "object":
        props = out.get("properties")
        if isinstance(props, Mapping) and len(props) == 0:
            out.pop("properties", None)
            props = None
        if not props and "additionalProperties" not in out:
            out["additionalProperties"] = True

    return out


def _build_gemini_function_declarations(
    tools: list[dict[str, Any]],
    *,
    types_module: Any = None,
) -> list[Any]:
    """Build Gemini function declarations using parameters_json_schema without empty OBJECT properties."""
    decls: list[Any] = []
    for t in tools:
        raw_params = dict(t.get("parameters") or {"type": "object"})
        norm_params = _normalize_gemini_json_schema(raw_params)
        spec = {
            "name": str(t["name"]),
            "description": str(t.get("description", "")),
            "parameters_json_schema": norm_params,
        }
        if types_module is not None:
            decls.append(
                types_module.FunctionDeclaration(
                    name=spec["name"],
                    description=spec["description"],
                    parameters_json_schema=spec["parameters_json_schema"],
                )
            )
        else:
            decls.append(spec)
    return decls


def _build_gemini_contents(
    messages: list[dict[str, Any]],
    *,
    types_module: Any = None,
) -> list[Any]:
    """Build Gemini Content turns (pure function), coalescing consecutive tool messages into one user turn."""

    def _make_text_part(text: str) -> Any:
        if types_module is not None:
            return types_module.Part.from_text(text=text)
        return {"text": text}

    def _make_fc_part(name: str, args: dict[str, Any]) -> Any:
        if types_module is not None:
            return types_module.Part.from_function_call(name=name, args=args)
        return {"function_call": {"name": name, "args": args}}

    def _make_fr_part(name: str, response: dict[str, Any]) -> Any:
        if types_module is not None:
            return types_module.Part.from_function_response(name=name, response=response)
        return {"function_response": {"name": name, "response": response}}

    contents: list[Any] = []

    def _append_content(role: str, parts: list[Any]) -> None:
        if not parts:
            return
        if role == "user" and contents:
            last = contents[-1]
            last_role = getattr(last, "role", None) if types_module is not None else last["role"]
            if last_role == "user":
                if types_module is not None:
                    prev_parts = list(getattr(last, "parts", None) or [])
                    contents[-1] = types_module.Content(role="user", parts=prev_parts + parts)
                else:
                    last["parts"].extend(parts)
                return
        if types_module is not None:
            contents.append(types_module.Content(role=role, parts=parts))
        else:
            contents.append({"role": role, "parts": parts})

    idx = 0
    total = len(messages)
    while idx < total:
        msg = messages[idx]
        role = str(msg.get("role", "user"))
        if role == "assistant":
            provider_parts = msg.get("provider_parts")
            if isinstance(provider_parts, list) and len(provider_parts) > 0:
                parts = list(provider_parts)
            else:
                parts = []
                if msg.get("content"):
                    parts.append(_make_text_part(str(msg["content"])))
                for tc in msg.get("tool_calls") or []:
                    parts.append(
                        _make_fc_part(
                            str(tc["name"]),
                            dict(tc.get("arguments") or {}),
                        )
                    )
                if not parts:
                    parts.append(_make_text_part(" "))
            _append_content("model", parts)
            idx += 1
        elif role == "tool":
            tool_parts: list[Any] = []
            while idx < total and str(messages[idx].get("role", "user")) == "tool":
                tmsg = messages[idx]
                resp_obj = _parse_tool_response_dict(tmsg.get("content"))
                tool_parts.append(
                    _make_fr_part(
                        str(tmsg.get("name") or "tool"),
                        resp_obj,
                    )
                )
                idx += 1
            _append_content("user", tool_parts)
        else:
            text_val = str(msg.get("content", ""))
            _append_content("user", [_make_text_part(text_val if text_val else " ")])
            idx += 1

    return contents


def _build_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build Anthropic Messages list (pure function): coalesce tool results and merge adjacent user turns."""
    ant_messages: list[dict[str, Any]] = []

    def _append_user_blocks(
        new_blocks: list[dict[str, Any]],
        *,
        plain_text: Optional[str] = None,
    ) -> None:
        if ant_messages and ant_messages[-1]["role"] == "user":
            prev = ant_messages[-1]["content"]
            if isinstance(prev, str):
                merged: list[dict[str, Any]] = (
                    [{"type": "text", "text": prev}] if prev else []
                )
            else:
                merged = list(prev)
            merged.extend(new_blocks)
            ant_messages[-1]["content"] = merged
            return
        if plain_text is not None:
            ant_messages.append({"role": "user", "content": plain_text})
        else:
            ant_messages.append({"role": "user", "content": new_blocks})

    idx = 0
    total = len(messages)
    while idx < total:
        msg = messages[idx]
        role = str(msg.get("role", "user"))
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            text_val = str(msg.get("content") or "")
            if text_val.strip():
                blocks.append({"type": "text", "text": text_val})
            for tc in msg.get("tool_calls") or []:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id") or f"toolu_{uuid4().hex[:8]}"),
                        "name": str(tc["name"]),
                        "input": dict(tc.get("arguments") or {}),
                    }
                )
            if not blocks:
                blocks.append({"type": "text", "text": "(no content)"})
            ant_messages.append({"role": "assistant", "content": blocks})
            idx += 1
        elif role == "tool":
            tool_blocks: list[dict[str, Any]] = []
            while idx < total and str(messages[idx].get("role", "user")) == "tool":
                tmsg = messages[idx]
                tool_blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": str(tmsg.get("tool_call_id", "")),
                        "content": str(tmsg.get("content", "")),
                    }
                )
                idx += 1
            _append_user_blocks(tool_blocks)
        else:
            text_val = str(msg.get("content", ""))
            safe_text = text_val if text_val.strip() else "(no content)"
            _append_user_blocks(
                [{"type": "text", "text": safe_text}],
                plain_text=safe_text,
            )
            idx += 1

    return ant_messages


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
        payload = _build_openai_payload(
            self.model,
            messages,
            tools,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )

        try:
            import openai  # type: ignore[import-not-found]
        except ImportError:
            return self._chat_via_urllib(payload)

        try:
            client = openai.OpenAI(
                api_key=self._api_key,
                base_url=self.base_url,
                timeout=self.timeout_sec,
            )
            resp = _call_with_transient_retry(
                lambda: client.chat.completions.create(**payload),
                provider_label="OpenAI",
                extra_secrets=[self._api_key],
            )
            choice = resp.choices[0].message
            tcs: list[ToolCallRequest] = []
            for tc in getattr(choice, "tool_calls", None) or []:
                parsed_args, args_err = _parse_json_arguments(tc.function.arguments)
                tcs.append(
                    ToolCallRequest(
                        id=str(tc.id),
                        name=str(tc.function.name),
                        arguments=parsed_args,
                        raw_arguments_error=args_err,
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

    def _chat_via_urllib(self, payload: dict[str, Any]) -> LLMResponse:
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
        def _do_urlopen() -> dict[str, Any]:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                return json.loads(resp.read().decode("utf-8"))

        try:
            raw = _call_with_transient_retry(
                _do_urlopen,
                provider_label="OpenAI-HTTP",
                extra_secrets=[self._api_key],
            )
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
            parsed_args, args_err = _parse_json_arguments(fn.get("arguments"))
            tcs.append(
                ToolCallRequest(
                    id=str(tc.get("id") or f"call_{uuid4().hex[:8]}"),
                    name=str(fn.get("name", "")),
                    arguments=parsed_args,
                    raw_arguments_error=args_err,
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
            contents = _build_gemini_contents(messages, types_module=types)
            fn_decls = _build_gemini_function_declarations(tools, types_module=types)
            cfg = types.GenerateContentConfig(
                system_instruction=system_prompt,
                max_output_tokens=int(max_tokens),
                temperature=float(temperature),
                tools=[types.Tool(function_declarations=fn_decls)] if fn_decls else None,
            )
            resp = _call_with_transient_retry(
                lambda: client.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=cfg,
                ),
                provider_label="GoogleGenAI",
                extra_secrets=[self._api_key],
            )

            tcs: list[ToolCallRequest] = []
            for idx, fc in enumerate(getattr(resp, "function_calls", None) or []):
                parsed_args, args_err = _parse_json_arguments(getattr(fc, "args", None))
                tcs.append(
                    ToolCallRequest(
                        id=str(getattr(fc, "id", None) or f"gemini_tc_{idx}_{uuid4().hex[:6]}"),
                        name=str(fc.name),
                        arguments=parsed_args,
                        raw_arguments_error=args_err,
                    )
                )

            provider_parts: Optional[list[Any]] = None
            candidates = getattr(resp, "candidates", None) or []
            if candidates:
                cand_content = getattr(candidates[0], "content", None)
                cand_parts = list(getattr(cand_content, "parts", None) or [])
                if any(getattr(p, "thought_signature", None) is not None for p in cand_parts):
                    provider_parts = cand_parts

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
                provider_parts=provider_parts,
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
            ant_messages = _build_anthropic_messages(messages)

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

            resp = _call_with_transient_retry(
                lambda: client.messages.create(**kwargs),
                provider_label="Anthropic",
                extra_secrets=[self._api_key],
            )
            text_parts: list[str] = []
            tcs: list[ToolCallRequest] = []
            for block in getattr(resp, "content", None) or []:
                btype = getattr(block, "type", "")
                if btype == "text":
                    text_parts.append(str(getattr(block, "text", "")))
                elif btype == "tool_use":
                    parsed_args, args_err = _parse_json_arguments(getattr(block, "input", None))
                    tcs.append(
                        ToolCallRequest(
                            id=str(getattr(block, "id", f"toolu_{uuid4().hex[:8]}")),
                            name=str(getattr(block, "name", "")),
                            arguments=parsed_args,
                            raw_arguments_error=args_err,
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
            model=model or DEFAULT_ANTHROPIC_MODEL,
        )
    raise ValueError(
        f"REPORT_AGENT_PROVIDER không hợp lệ: '{provider}' (chỉ hỗ trợ 'openai', 'gemini', 'anthropic')."
    )
