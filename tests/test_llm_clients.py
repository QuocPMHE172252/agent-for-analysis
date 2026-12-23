"""Unit tests for OpenAI, Gemini, and Anthropic LLM adapters (Step 1 P0 wire-protocol fixes)."""

from __future__ import annotations

import builtins
import io
import json
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from report_agent.agent.llm_client import (
    DEFAULT_ANTHROPIC_MODEL,
    AnthropicClient,
    GoogleGenAIClient,
    LLMResponse,
    OpenAICompatibleClient,
    ToolCallRequest,
    _build_anthropic_messages,
    _build_gemini_contents,
    _build_gemini_function_declarations,
    _build_openai_payload,
    _parse_json_arguments,
    create_llm_client_from_env,
)
from report_agent.agent.runner import INVESTIGATION_TOOLS, _assistant_msg_dict


def _make_parallel_3_tool_history(*, trailing_user: str | None = None) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [
        {"role": "user", "content": "Hãy điều tra đột biến tuần này."},
        {
            "role": "assistant",
            "content": "Tôi sẽ gọi song song 3 công cụ.",
            "tool_calls": [
                {"id": "tc_1", "name": "query_data", "arguments": {"sql": "SELECT 1"}},
                {"id": "tc_2", "name": "calc", "arguments": {"expressions": {"a": "1 + 1"}, "inputs": ["c-0001"]}},
                {"id": "tc_3", "name": "plot_chart", "arguments": {"chart_type": "line_trend", "title": "Trend"}},
            ],
        },
        {"role": "tool", "tool_call_id": "tc_1", "name": "query_data", "content": json.dumps({"status": "ok", "rows": []})},
        {"role": "tool", "tool_call_id": "tc_2", "name": "calc", "content": json.dumps([1, 2, 3])},
        {"role": "tool", "tool_call_id": "tc_3", "name": "plot_chart", "content": "plain non-json text"},
    ]
    if trailing_user is not None:
        msgs.append({"role": "user", "content": trailing_user})
    return msgs


def _assert_no_empty_object_properties(node: Any, path: str = "$") -> None:
    if isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_no_empty_object_properties(item, f"{path}[{idx}]")
        return
    if not isinstance(node, dict):
        return

    node_type = node.get("type")
    if isinstance(node_type, str) and node_type.lower() == "object":
        props = node.get("properties")
        assert not (isinstance(props, dict) and len(props) == 0), (
            f"Found OBJECT with empty properties at {path}: {node}"
        )
        assert bool(props) or ("additionalProperties" in node), (
            f"Found bare OBJECT without properties or additionalProperties at {path}: {node}"
        )

    for key, val in node.items():
        _assert_no_empty_object_properties(val, f"{path}.{key}")


def _make_fake_gemini_types() -> ModuleType:
    """Create a lightweight fake google.genai.types module for offline unit testing."""

    class FakePart:
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)

        @classmethod
        def from_text(cls, *, text: str) -> FakePart:
            return cls(text=text)

        @classmethod
        def from_function_call(cls, *, name: str, args: dict[str, Any]) -> FakePart:
            return cls(function_call=SimpleNamespace(name=name, args=args))

        @classmethod
        def from_function_response(cls, *, name: str, response: dict[str, Any]) -> FakePart:
            return cls(function_response=SimpleNamespace(name=name, response=response))

    class FakeContent:
        def __init__(self, *, role: str, parts: list[Any]) -> None:
            self.role = role
            self.parts = parts

    class FakeFunctionDeclaration:
        def __init__(
            self,
            *,
            name: str,
            description: str = "",
            parameters_json_schema: dict[str, Any] | None = None,
        ) -> None:
            self.name = name
            self.description = description
            self.parameters_json_schema = parameters_json_schema

    class FakeTool:
        def __init__(self, *, function_declarations: list[Any]) -> None:
            self.function_declarations = function_declarations

    class FakeGenerateContentConfig:
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)

    mod = ModuleType("google.genai.types")
    mod.Part = FakePart  # type: ignore[attr-defined]
    mod.Content = FakeContent  # type: ignore[attr-defined]
    mod.FunctionDeclaration = FakeFunctionDeclaration  # type: ignore[attr-defined]
    mod.Tool = FakeTool  # type: ignore[attr-defined]
    mod.GenerateContentConfig = FakeGenerateContentConfig  # type: ignore[attr-defined]
    return mod


# ---------------------------------------------------------------------------
# 1. _parse_json_arguments & ToolCallRequest
# ---------------------------------------------------------------------------


def test_parse_json_arguments_valid_malformed_and_nondict():
    assert _parse_json_arguments({"sql": "SELECT 1"}) == ({"sql": "SELECT 1"}, None)
    assert _parse_json_arguments('{"limit": 10}') == ({"limit": 10}, None)
    assert _parse_json_arguments("") == ({}, None)
    assert _parse_json_arguments(None) == ({}, None)

    parsed_bad, err_bad = _parse_json_arguments('{"sql": "SELECT 1')
    assert parsed_bad == {}
    assert err_bad is not None
    assert err_bad.startswith("Malformed tool JSON arguments:")

    for non_dict_raw in ("[1, 2, 3]", '"just a string"', "42", "true", [1, 2]):
        parsed_nd, err_nd = _parse_json_arguments(non_dict_raw)
        assert parsed_nd == {}
        assert err_nd == "Tool arguments phải là JSON object."

    tc = ToolCallRequest(id="c1", name="query_data")
    assert tc.raw_arguments_error is None
    tc_err = ToolCallRequest(
        id="c2",
        name="query_data",
        arguments={},
        raw_arguments_error="Malformed tool JSON arguments: Unterminated string",
    )
    assert tc_err.raw_arguments_error is not None


# ---------------------------------------------------------------------------
# 2. Anthropic multi-tool coalescing, adjacent-user merge, empty assistant & default model
# ---------------------------------------------------------------------------


def test_anthropic_multi_tool_single_user_turn_and_adjacent_user_merge():
    # Case A: 3 consecutive tool messages -> exactly 1 user turn with 3 tool_result blocks
    msgs = _make_parallel_3_tool_history()
    ant_msgs = _build_anthropic_messages(msgs)

    assert [m["role"] for m in ant_msgs] == ["user", "assistant", "user"]
    tool_user_msg = ant_msgs[2]
    assert isinstance(tool_user_msg["content"], list)
    assert len(tool_user_msg["content"]) == 3
    assert [b["type"] for b in tool_user_msg["content"]] == ["tool_result", "tool_result", "tool_result"]
    assert [b["tool_use_id"] for b in tool_user_msg["content"]] == ["tc_1", "tc_2", "tc_3"]

    # Case B: 3 tool messages immediately followed by a user feedback message -> merged into 1 user message
    msgs_with_fb = _make_parallel_3_tool_history(trailing_user="Sửa bản nháp theo phản hồi Hard Gate.")
    ant_msgs_fb = _build_anthropic_messages(msgs_with_fb)

    assert [m["role"] for m in ant_msgs_fb] == ["user", "assistant", "user"]
    for prev_m, next_m in zip(ant_msgs_fb, ant_msgs_fb[1:]):
        assert not (prev_m["role"] == "user" and next_m["role"] == "user")
    merged_blocks = ant_msgs_fb[2]["content"]
    assert len(merged_blocks) == 4
    assert [b["type"] for b in merged_blocks] == ["tool_result", "tool_result", "tool_result", "text"]
    assert merged_blocks[3]["text"] == "Sửa bản nháp theo phản hồi Hard Gate."


def test_anthropic_no_empty_assistant_content_and_default_model(monkeypatch: pytest.MonkeyPatch):
    msgs = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "", "tool_calls": []},
        {"role": "user", "content": "Continue"},
    ]
    ant_msgs = _build_anthropic_messages(msgs)
    assert [m["role"] for m in ant_msgs] == ["user", "assistant", "user"]
    assert ant_msgs[1]["content"] != ""
    assert isinstance(ant_msgs[1]["content"], list)
    assert len(ant_msgs[1]["content"]) == 1
    assert ant_msgs[1]["content"][0]["text"] == "(no content)"

    # Default model via env uses updated Sonnet 4 model; REPORT_AGENT_MODEL takes precedence
    monkeypatch.setenv("REPORT_AGENT_PROVIDER", "anthropic")
    monkeypatch.setenv("REPORT_AGENT_API_KEY", "sk-ant-test-key-1234567890")
    monkeypatch.delenv("REPORT_AGENT_MODEL", raising=False)
    client_default = create_llm_client_from_env()
    assert isinstance(client_default, AnthropicClient)
    assert client_default.model == DEFAULT_ANTHROPIC_MODEL == "claude-sonnet-4-20250514"

    monkeypatch.setenv("REPORT_AGENT_MODEL", "claude-opus-4-20250514")
    client_override = create_llm_client_from_env()
    assert isinstance(client_override, AnthropicClient)
    assert client_override.model == "claude-opus-4-20250514"


def test_anthropic_client_uses_coalesced_messages_with_sdk_stub(monkeypatch: pytest.MonkeyPatch):
    captured_kwargs: dict[str, Any] = {}

    class FakeMessagesAPI:
        def create(self, **kwargs: Any) -> Any:
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                content=[
                    SimpleNamespace(type="text", text="Done"),
                    SimpleNamespace(type="tool_use", id="tu_1", name="calc", input={"expression": "1+1"}),
                ],
                usage=SimpleNamespace(input_tokens=11, output_tokens=7),
                model=DEFAULT_ANTHROPIC_MODEL,
            )

    class FakeAnthropic:
        def __init__(self, *, api_key: str) -> None:
            self.api_key = api_key
            self.messages = FakeMessagesAPI()

    fake_mod = ModuleType("anthropic")
    fake_mod.Anthropic = FakeAnthropic  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", fake_mod)

    client = AnthropicClient(api_key="sk-ant-dummy-1234567890", model=DEFAULT_ANTHROPIC_MODEL)
    resp = client.chat_with_tools(
        _make_parallel_3_tool_history(trailing_user="Check again"),
        INVESTIGATION_TOOLS,
        system_prompt="System",
    )
    assert resp.content == "Done"
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].raw_arguments_error is None
    assert [m["role"] for m in captured_kwargs["messages"]] == ["user", "assistant", "user"]
    assert len(captured_kwargs["messages"][2]["content"]) == 4


# ---------------------------------------------------------------------------
# 3. Gemini multi-tool coalescing, schema validation, non-empty model parts & thought_signature
# ---------------------------------------------------------------------------


def test_gemini_multi_tool_single_user_content_and_non_dict_wrapping():
    msgs = _make_parallel_3_tool_history()

    # Pure dict mode (no SDK required)
    contents = _build_gemini_contents(msgs)
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    tool_parts = contents[2]["parts"]
    assert len(tool_parts) == 3
    assert [p["function_response"]["name"] for p in tool_parts] == ["query_data", "calc", "plot_chart"]
    assert tool_parts[0]["function_response"]["response"] == {"status": "ok", "rows": []}
    assert tool_parts[1]["function_response"]["response"] == {"result": [1, 2, 3]}
    assert tool_parts[2]["function_response"]["response"] == {"result": "plain non-json text"}

    # With fake google.genai.types module -> real Content / Part objects
    fake_types = _make_fake_gemini_types()
    typed_contents = _build_gemini_contents(msgs, types_module=fake_types)
    assert [c.role for c in typed_contents] == ["user", "model", "user"]
    assert len(typed_contents[2].parts) == 3
    assert [p.function_response.name for p in typed_contents[2].parts] == ["query_data", "calc", "plot_chart"]
    assert typed_contents[2].parts[1].function_response.response == {"result": [1, 2, 3]}


def test_gemini_blocks_empty_model_parts_and_validates_investigation_tools_schema():
    # Empty assistant turn must never emit parts=[]
    fake_types = _make_fake_gemini_types()
    msgs = [
        {"role": "user", "content": "Start"},
        {"role": "assistant", "content": "", "tool_calls": []},
    ]
    contents = _build_gemini_contents(msgs, types_module=fake_types)
    assert len(contents) == 2
    assert contents[1].role == "model"
    assert len(contents[1].parts) == 1
    assert contents[1].parts[0].text == " "

    # INVESTIGATION_TOOLS schema conversion: calc.expressions uses additionalProperties & no empty OBJECT properties
    calc_tool = next(t for t in INVESTIGATION_TOOLS if t["name"] == "calc")
    assert calc_tool["parameters"]["properties"]["expressions"] == {
        "type": "object",
        "additionalProperties": {"type": "string"},
    }

    decls = _build_gemini_function_declarations(INVESTIGATION_TOOLS)
    assert len(decls) == len(INVESTIGATION_TOOLS)
    for d in decls:
        assert "parameters_json_schema" in d
        _assert_no_empty_object_properties(d["parameters_json_schema"], path=d["name"])

    # Also verify synthetic empty-properties object gets normalized cleanly
    synthetic_decls = _build_gemini_function_declarations(
        [
            {
                "name": "empty_obj_tool",
                "description": "test",
                "parameters": {
                    "type": "object",
                    "properties": {"bag": {"type": "object", "properties": {}}},
                },
            }
        ]
    )
    _assert_no_empty_object_properties(synthetic_decls[0]["parameters_json_schema"], path="empty_obj_tool")
    assert "properties" not in synthetic_decls[0]["parameters_json_schema"]["properties"]["bag"]


def test_gemini_preserves_thought_signature_provider_parts_roundtrip(monkeypatch: pytest.MonkeyPatch):
    fake_types = _make_fake_gemini_types()
    sent_contents_history: list[Any] = []

    thought_part = fake_types.Part(
        function_call=SimpleNamespace(name="query_data", args={"sql": "SELECT 1"}),
        thought_signature=b"sig-gemini-2.5-thinking",
    )

    class FakeModelsAPI:
        def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
            sent_contents_history.append(contents)
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=SimpleNamespace(parts=[thought_part]))],
                function_calls=[SimpleNamespace(id="g1", name="query_data", args={"sql": "SELECT 1"})],
                usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=10),
                text="",
            )

    class FakeClient:
        def __init__(self, *, api_key: str) -> None:
            self.api_key = api_key
            self.models = FakeModelsAPI()

    fake_google = ModuleType("google")
    fake_genai = ModuleType("google.genai")
    fake_genai.Client = FakeClient  # type: ignore[attr-defined]
    fake_genai.types = fake_types  # type: ignore[attr-defined]
    fake_google.genai = fake_genai  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)

    client = GoogleGenAIClient(api_key="AIzaSyDummyTestKey1234567890", model="gemini-2.5-flash")
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Analyze"}]
    resp = client.chat_with_tools(messages, INVESTIGATION_TOOLS, system_prompt="Sys")

    assert resp.provider_parts == [thought_part]
    assistant_msg = _assistant_msg_dict(resp)
    assert assistant_msg["provider_parts"] == [thought_part]

    # Next turn should reuse the exact provider_parts object verbatim
    messages.append(assistant_msg)
    messages.append({"role": "tool", "tool_call_id": "g1", "name": "query_data", "content": '{"status": "ok"}'})
    client.chat_with_tools(messages, INVESTIGATION_TOOLS, system_prompt="Sys")

    turn2_contents = sent_contents_history[1]
    assert [c.role for c in turn2_contents] == ["user", "model", "user"]
    assert turn2_contents[1].parts == [thought_part]
    assert turn2_contents[1].parts[0].thought_signature == b"sig-gemini-2.5-thinking"


# ---------------------------------------------------------------------------
# 4. OpenAI payload builder, reasoning models, and malformed JSON in SDK & urllib
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reasoning_model", ["o1", "o1-mini", "o3", "o3-mini", "gpt-5", "gpt-5-mini", "openai/o3"])
def test_openai_payload_maps_max_completion_tokens_for_reasoning_models(reasoning_model: str):
    payload = _build_openai_payload(
        reasoning_model,
        _make_parallel_3_tool_history(),
        INVESTIGATION_TOOLS,
        system_prompt="Sys",
        max_tokens=2048,
        temperature=0.1,
    )
    assert payload["max_completion_tokens"] == 2048
    assert "max_tokens" not in payload
    assert payload["messages"][0]["role"] == "system"
    assert len([m for m in payload["messages"] if m["role"] == "tool"]) == 3


def test_openai_payload_standard_model_uses_max_tokens():
    payload = _build_openai_payload(
        "gpt-4o-mini",
        [{"role": "user", "content": "hi"}],
        INVESTIGATION_TOOLS,
        system_prompt="Sys",
        max_tokens=1024,
        temperature=0.2,
    )
    assert payload["max_tokens"] == 1024
    assert payload["temperature"] == 0.2
    assert "max_completion_tokens" not in payload


def test_openai_sdk_branch_sets_raw_arguments_error_and_reasoning_tokens(monkeypatch: pytest.MonkeyPatch):
    captured_kwargs: dict[str, Any] = {}

    class FakeCompletions:
        def create(self, **kwargs: Any) -> Any:
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="",
                            tool_calls=[
                                SimpleNamespace(
                                    id="call_bad_json",
                                    function=SimpleNamespace(name="query_data", arguments='{"sql": "SELECT 1'),
                                ),
                                SimpleNamespace(
                                    id="call_non_dict",
                                    function=SimpleNamespace(name="calc", arguments='["not", "dict"]'),
                                ),
                                SimpleNamespace(
                                    id="call_ok",
                                    function=SimpleNamespace(name="query_data", arguments='{"sql": "SELECT 1"}'),
                                ),
                            ],
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=30, completion_tokens=15),
                model="o3-mini",
            )

    class FakeOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.chat = SimpleNamespace(completions=FakeCompletions())

    fake_openai = ModuleType("openai")
    fake_openai.OpenAI = FakeOpenAI  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openai", fake_openai)

    client = OpenAICompatibleClient(api_key="sk-test-dummy-1234567890", model="o3-mini")
    resp = client.chat_with_tools([{"role": "user", "content": "go"}], INVESTIGATION_TOOLS, max_tokens=1500)

    assert captured_kwargs["max_completion_tokens"] == 1500
    assert "max_tokens" not in captured_kwargs
    assert len(resp.tool_calls) == 3

    assert resp.tool_calls[0].arguments == {}
    assert resp.tool_calls[0].raw_arguments_error is not None
    assert resp.tool_calls[0].raw_arguments_error.startswith("Malformed tool JSON arguments:")

    assert resp.tool_calls[1].arguments == {}
    assert resp.tool_calls[1].raw_arguments_error == "Tool arguments phải là JSON object."

    assert resp.tool_calls[2].arguments == {"sql": "SELECT 1"}
    assert resp.tool_calls[2].raw_arguments_error is None


def test_openai_urllib_fallback_sets_raw_arguments_error_and_reasoning_tokens(monkeypatch: pytest.MonkeyPatch):
    captured_body: dict[str, Any] = {}
    real_import = builtins.__import__

    def _block_openai(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "openai":
            raise ImportError("simulated missing openai package")
        return real_import(name, *args, **kwargs)

    class FakeHTTPResponse:
        def __init__(self, body_dict: dict[str, Any]) -> None:
            self._buf = io.BytesIO(json.dumps(body_dict).encode("utf-8"))

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self) -> FakeHTTPResponse:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def _fake_urlopen(req: Any, timeout: float = 120.0) -> FakeHTTPResponse:
        captured_body.update(json.loads(req.data.decode("utf-8")))
        return FakeHTTPResponse(
            {
                "model": "gpt-5-mini",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "u_bad",
                                    "type": "function",
                                    "function": {"name": "query_data", "arguments": "{bad json"},
                                },
                                {
                                    "id": "u_list",
                                    "type": "function",
                                    "function": {"name": "calc", "arguments": "[1, 2]"},
                                },
                                {
                                    "id": "u_ok",
                                    "type": "function",
                                    "function": {"name": "query_data", "arguments": '{"sql": "SELECT 2"}'},
                                },
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 25, "completion_tokens": 12},
            }
        )

    monkeypatch.setattr(builtins, "__import__", _block_openai)
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    client = OpenAICompatibleClient(api_key="sk-test-dummy-1234567890", model="gpt-5-mini")
    resp = client.chat_with_tools([{"role": "user", "content": "go"}], INVESTIGATION_TOOLS, max_tokens=2222)

    assert captured_body["max_completion_tokens"] == 2222
    assert "max_tokens" not in captured_body
    assert len(resp.tool_calls) == 3

    assert resp.tool_calls[0].arguments == {}
    assert resp.tool_calls[0].raw_arguments_error is not None
    assert resp.tool_calls[0].raw_arguments_error.startswith("Malformed tool JSON arguments:")

    assert resp.tool_calls[1].arguments == {}
    assert resp.tool_calls[1].raw_arguments_error == "Tool arguments phải là JSON object."

    assert resp.tool_calls[2].arguments == {"sql": "SELECT 2"}
    assert resp.tool_calls[2].raw_arguments_error is None


# ---------------------------------------------------------------------------
# 5. Transient 429/503 retry with backoff & retryDelay parsing
# ---------------------------------------------------------------------------


def test_transient_retry_handles_429_retry_delay_and_503_backoff():
    from report_agent.agent.llm_client import _call_with_transient_retry

    sleeps: list[float] = []
    attempts = {"n": 0}

    def _flaky_call() -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError(
                "429 RESOURCE_EXHAUSTED. Please retry in 36.5s. {'retryDelay': '36s'}"
            )
        if attempts["n"] == 2:
            raise RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand.")
        return "ok-after-retries"

    result = _call_with_transient_retry(
        _flaky_call,
        provider_label="GoogleGenAI",
        max_retries=3,
        base_delay_sec=2.0,
        sleep_fn=sleeps.append,
    )
    assert result == "ok-after-retries"
    assert attempts["n"] == 3
    assert len(sleeps) == 2
    assert sleeps[0] == pytest.approx(37.5, abs=0.01)  # 36.5s + 1.0s buffer
    assert sleeps[1] == pytest.approx(4.0, abs=0.01)  # 2.0 * 2**1


def test_transient_retry_does_not_retry_400_or_404():
    from report_agent.agent.llm_client import _call_with_transient_retry

    sleeps: list[float] = []
    attempts = {"n": 0}

    def _bad_req() -> str:
        attempts["n"] += 1
        raise RuntimeError("404 NOT_FOUND: model not available")

    with pytest.raises(RuntimeError, match="404 NOT_FOUND"):
        _call_with_transient_retry(
            _bad_req,
            provider_label="GoogleGenAI",
            max_retries=3,
            sleep_fn=sleeps.append,
        )
    assert attempts["n"] == 1
    assert sleeps == []
