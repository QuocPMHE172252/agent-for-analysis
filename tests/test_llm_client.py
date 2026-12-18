"""Unit tests for hardened GeminiClient, NarrativeAnalyst fail-fast/pacing, RunManifest tokens, and CLI --check-api."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

import cli
from report_agent.agents.analyst import LLM_TARGET_SECTIONS, NarrativeAnalyst, slice_context_for_section
from report_agent.analytics.engine import run_analytics
from report_agent.data.local_provider import LocalDataProvider, load_site_config, load_slide_spec
from report_agent.llm import (
    GeminiClient,
    LlmAuthError,
    LlmModelNotFoundError,
    LlmRateLimitError,
    LlmTimeoutError,
    MissingApiKeyError,
)
from report_agent.schemas import StructuredClaim, StructuredSlideDraft

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
SLIDE_SPEC_YAML = ROOT / "knowledge" / "slide_spec.yaml"


@pytest.fixture(scope="module")
def site_cfg():
    return load_site_config(SITE_YAML)


@pytest.fixture(scope="module")
def deck_spec():
    return load_slide_spec(SLIDE_SPEC_YAML)


@pytest.fixture(scope="module")
def golden_bundle(site_cfg):
    ds = LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(latest=True)
    return run_analytics(ds, site_cfg)


def test_gemini_client_configures_http_retry_base_url_and_vertexai(monkeypatch):
    captured_calls: list[dict] = []

    def _fake_genai_client(**kwargs):
        captured_calls.append(kwargs)
        return SimpleNamespace(models=SimpleNamespace())

    monkeypatch.setattr("report_agent.llm.client.genai.Client", _fake_genai_client)

    client = GeminiClient(
        api_key="test-key",
        timeout_sec=45.0,
        max_http_retries=4,
        base_url="https://proxy.example.internal",
        load_env=False,
    )
    assert client.is_mock is False
    assert len(captured_calls) == 1
    call = captured_calls[0]
    assert call["api_key"] == "test-key"
    opts = call["http_options"]
    assert opts.timeout == 45000
    assert opts.base_url == "https://proxy.example.internal"
    assert opts.retry_options is not None
    assert opts.retry_options.attempts == 4
    assert 429 in opts.retry_options.http_status_codes
    assert 503 in opts.retry_options.http_status_codes

    # Vertex AI init path requires project + location
    with pytest.raises(MissingApiKeyError):
        GeminiClient(use_vertexai=True, project="", location="", load_env=False)

    GeminiClient(
        use_vertexai=True,
        project="my-gcp-project",
        location="asia-southeast1",
        load_env=False,
    )
    assert len(captured_calls) == 2
    v_call = captured_calls[1]
    assert v_call["vertexai"] is True
    assert v_call["project"] == "my-gcp-project"
    assert v_call["location"] == "asia-southeast1"


def test_thinking_config_and_markdown_fence_json_stripping(monkeypatch):
    monkeypatch.delenv("GEMINI_THINKING_BUDGET", raising=False)
    monkeypatch.delenv("GEMINI_MAX_OUTPUT_TOKENS", raising=False)
    seen_configs: list = []
    valid_draft = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow"])],
    )

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            seen_configs.append((model, config))
            fenced = f"```json\n{valid_draft.model_dump_json(indent=2)}\n```"
            return SimpleNamespace(
                text=fenced,
                usage_metadata=SimpleNamespace(
                    prompt_token_count=120,
                    candidates_token_count=45,
                    thoughts_token_count=0,
                    total_token_count=165,
                ),
                candidates=[SimpleNamespace(finish_reason="STOP")],
            )

    sdk = SimpleNamespace(models=_FakeModels())

    # 1) gemini-2.5-flash auto-sets thinking_budget=0 and strips ```json fences
    c_flash = GeminiClient(api_key="k", model_id="gemini-2.5-flash", load_env=False, sdk_client=sdk)
    res_flash = c_flash.generate_structured("prompt")
    assert res_flash.parsed == valid_draft
    assert res_flash.trace.prompt_tokens == 120
    assert res_flash.trace.output_tokens == 45
    assert res_flash.trace.thinking_tokens == 0
    assert res_flash.trace.total_tokens == 165
    assert res_flash.trace.finish_reason == "STOP"
    assert seen_configs[-1][1].thinking_config is not None
    assert seen_configs[-1][1].thinking_config.thinking_budget == 0
    assert seen_configs[-1][1].max_output_tokens == 2048

    # 2) gemini-2.5-pro and gemini-2.0-flash omit thinking_config when unset
    for non_flash in ("gemini-2.5-pro", "gemini-2.0-flash"):
        c_other = GeminiClient(api_key="k", model_id=non_flash, load_env=False, sdk_client=sdk)
        c_other.generate_structured("prompt")
        assert seen_configs[-1][1].thinking_config is None

    # 3) Explicit thinking_budget is always respected
    c_explicit = GeminiClient(
        api_key="k", model_id="gemini-2.5-pro", thinking_budget=512, load_env=False, sdk_client=sdk
    )
    c_explicit.generate_structured("prompt")
    assert seen_configs[-1][1].thinking_config.thinking_budget == 512


@pytest.mark.parametrize(
    ("status_code", "expected_exc"),
    [
        (401, LlmAuthError),
        (403, LlmAuthError),
        (404, LlmModelNotFoundError),
        (429, LlmRateLimitError),
        (504, LlmTimeoutError),
    ],
)
def test_api_error_classification_and_http_status_trace(status_code, expected_exc):
    class _FakeErrModels:
        def generate_content(self, *, model, contents, config):
            raise genai_errors.APIError(status_code, {"error": {"message": f"HTTP {status_code} err"}})

    client = GeminiClient(
        api_key="k",
        model_id="gemini-2.5-flash",
        load_env=False,
        sdk_client=SimpleNamespace(models=_FakeErrModels()),
    )
    with pytest.raises(expected_exc):
        client.generate_structured("prompt")

    assert len(client.traces) == 1
    assert client.traces[0].success is False
    assert client.traces[0].http_status == status_code


def test_analyst_fail_fast_on_auth_and_model_errors(golden_bundle, site_cfg, deck_spec):
    for status_code, exc_cls in ((401, LlmAuthError), (404, LlmModelNotFoundError)):
        calls = 0

        class _FakeModels:
            def generate_content(self, *, model, contents, config):
                nonlocal calls
                calls += 1
                raise genai_errors.APIError(status_code, {"error": {"message": "bad"}})

        client = GeminiClient(
            api_key="k",
            load_env=False,
            sdk_client=SimpleNamespace(models=_FakeModels()),
        )
        analyst = NarrativeAnalyst(client, max_retries=2)
        with pytest.raises(exc_cls):
            analyst.generate_deck(golden_bundle, site_cfg, deck_spec, use_llm=True)
        # Must fail fast on the very first call instead of looping 12 sections
        assert calls == 1


def test_analyst_parse_error_retries_and_pacing(golden_bundle, site_cfg, deck_spec, monkeypatch):
    # Case A: Malformed JSON once, valid JSON on retry #1 (for generate_section)
    valid_draft = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow"])],
    )
    prompts_seen: list[str] = []

    class _FakeParseThenOk:
        def generate_content(self, *, model, contents, config):
            prompts_seen.append(contents)
            if len(prompts_seen) == 1:
                return SimpleNamespace(text="{not valid json", candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")])
            return SimpleNamespace(text=valid_draft.model_dump_json())

    analyst = NarrativeAnalyst(
        GeminiClient(api_key="k", load_env=False, sdk_client=SimpleNamespace(models=_FakeParseThenOk())),
        max_retries=2,
    )
    draft, _, qa, used_fb, traces = analyst.generate_section(
        "site_traffic_overview", "insights_body", golden_bundle, site_cfg, deck_spec
    )
    assert used_fb is False
    assert qa.passed is True
    assert len(prompts_seen) == 2
    assert "KHÔNG HỢP LỆ" in prompts_seen[1]
    assert "MAX_TOKENS" in traces[0]["error"]

    # Case B: request_delay_sec sleeps exactly len(LLM_TARGET_SECTIONS) - 1 = 11 times
    sleep_calls: list[float] = []
    monkeypatch.setattr("report_agent.agents.analyst.time.sleep", lambda s: sleep_calls.append(s))

    class _FakeQuickFail:
        def generate_content(self, *, model, contents, config):
            raise RuntimeError("transient 503")

    analyst_delay = NarrativeAnalyst(
        GeminiClient(api_key="k", load_env=False, sdk_client=SimpleNamespace(models=_FakeQuickFail())),
        max_retries=0,
        request_delay_sec=0.25,
    )
    res = analyst_delay.generate_deck(golden_bundle, site_cfg, deck_spec, use_llm=True)
    assert len(sleep_calls) == len(LLM_TARGET_SECTIONS) - 1
    assert all(s == pytest.approx(0.25) for s in sleep_calls)
    assert res.llm_sections_total == len(LLM_TARGET_SECTIONS)
    assert res.llm_sections_succeeded == 0
    assert len(res.fallback_sections) == len(LLM_TARGET_SECTIONS)


def test_partial_fallback_manifest_tokens_and_cli_check_api(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("cli.load_dotenv", lambda **kw: False)
    # Partial LLM run: section #1 succeeds, sections #2-#3 hit 429 -> circuit breaker stops LLM calls early; manifest & CLI report honestly
    good_p1 = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="rec_priority_1",
        claims=[
            StructuredClaim(
                claim_type="lever_action",
                fact_ids=["btv_vs_alg.pc.ctr_ratio.full"],
                lever_id="btv_vs_alg_gap",
            )
        ],
    )

    class _FakePartialModels:
        def get(self, *, model):
            return SimpleNamespace(name=f"models/{model}", display_name="Gemini 2.5 Flash Test")

        def generate_content(self, *, model, contents, config):
            if "section_key='rec_priority_1'" in contents:
                return SimpleNamespace(
                    text=good_p1.model_dump_json(),
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=300,
                        candidates_token_count=60,
                        thoughts_token_count=0,
                        total_token_count=360,
                    ),
                    candidates=[SimpleNamespace(finish_reason="STOP")],
                )
            raise genai_errors.APIError(429, {"error": {"message": "quota exceeded"}})

    monkeypatch.setattr(
        "report_agent.orchestrator.GeminiClient",
        lambda **kw: GeminiClient(
            api_key="k",
            model_id="gemini-2.5-flash",
            load_env=False,
            sdk_client=SimpleNamespace(models=_FakePartialModels()),
            **{k: v for k, v in kw.items() if k not in {"api_key", "model_id", "load_env", "sdk_client"}},
        ),
    )

    out_dir = tmp_path / "partial_out"
    code = cli.main(
        [
            "--site",
            "thanhnien",
            "--latest",
            "--skip-doc",
            "--out-dir",
            str(out_dir),
        ]
    )
    assert code == 0
    captured = capsys.readouterr().out
    assert "1/9 mục thành công" in captured
    assert "Cảnh báo: 8/9 mục đã chuyển về fallback" in captured
    assert "Token usage: prompt=300, output=60, thinking=0, total=360" in captured

    manifest = json.loads(
        (out_dir / "thanhnien_20261102_20261115" / "audit" / "run_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["narrative_source"] == "gemini"
    assert manifest["llm_sections_succeeded"] == 1
    assert manifest["llm_sections_total"] == 9
    assert len(manifest["fallback_sections"]) == 8
    assert manifest["token_usage"] == {
        "prompt_tokens": 300,
        "output_tokens": 60,
        "thinking_tokens": 0,
        "total_tokens": 360,
    }

    # CLI --check-api success path
    monkeypatch.setattr(
        "cli.GeminiClient",
        lambda **kw: GeminiClient(
            api_key="k",
            model_id="gemini-2.5-flash",
            load_env=False,
            sdk_client=SimpleNamespace(models=_FakePartialModels()),
            **{k: v for k, v in kw.items() if k not in {"api_key", "model_id", "load_env", "sdk_client"}},
        ),
    )
    chk_ok = cli.main(["--check-api"])
    assert chk_ok == 0
    assert "Gemini API OK" in capsys.readouterr().out

    # CLI --check-api auth error path (exit != 0)
    class _FakeBadHealthModels:
        def get(self, *, model):
            raise genai_errors.APIError(401, {"error": {"message": "invalid api key"}})

    monkeypatch.setattr(
        "cli.GeminiClient",
        lambda **kw: GeminiClient(
            api_key="bad",
            model_id="gemini-2.5-flash",
            load_env=False,
            sdk_client=SimpleNamespace(models=_FakeBadHealthModels()),
            **{k: v for k, v in kw.items() if k not in {"api_key", "model_id", "load_env", "sdk_client"}},
        ),
    )
    chk_err = cli.main(["--check-api"])
    assert chk_err == 1
    assert "Lỗi kiểm tra Gemini API" in capsys.readouterr().err

    class _FakeBadGenModels:
        def generate_content(self, *, model, contents, config):
            raise genai_errors.APIError(401, {"error": {"message": "invalid api key"}})

    monkeypatch.setattr(
        "report_agent.orchestrator.GeminiClient",
        lambda **kw: GeminiClient(
            api_key="bad",
            model_id="gemini-2.5-flash",
            load_env=False,
            sdk_client=SimpleNamespace(models=_FakeBadGenModels()),
            **{k: v for k, v in kw.items() if k not in {"api_key", "model_id", "load_env", "sdk_client"}},
        ),
    )
    err_run = cli.main(["--site", "thanhnien", "--latest", "--skip-doc", "--out-dir", str(tmp_path / "auth_fail")])
    assert err_run == 1


def test_slice_context_prompt_guards_bullet_budget_and_lever_action(golden_bundle, site_cfg, deck_spec):
    _, prompt_weak = slice_context_for_section(
        "executive_summary", "tier_weak", golden_bundle, site_cfg, deck_spec
    )
    assert "Khung hẹp (max_chars=300)" in prompt_weak
    assert "tối đa 2 claims" in prompt_weak
    assert "free_commentary=null" in prompt_weak

    _, prompt_rec1 = slice_context_for_section(
        "executive_summary", "rec_priority_1", golden_bundle, site_cfg, deck_spec
    )
    assert "CHỈ chọn đúng 1 claim lever_action" in prompt_rec1
    assert "free_commentary=null" in prompt_rec1

    _, prompt_div = slice_context_for_section(
        "pc_mob_divergence", "insights_body", golden_bundle, site_cfg, deck_spec
    )
    assert "len(claims) + (1 nếu free_commentary khác null)" in prompt_div
    claim_line = next(line for line in prompt_div.splitlines() if line.startswith("claim_type phù hợp:"))
    assert "lever_action" not in claim_line


def test_analyst_circuit_breaker_stops_after_2_consecutive_rate_limits_or_timeouts(
    golden_bundle, site_cfg, deck_spec, monkeypatch
):
    for exc_factory in (
        lambda: genai_errors.APIError(429, {"error": {"message": "rate limit"}}),
        lambda: TimeoutError("timed out"),
    ):
        calls = 0
        sleeps: list[float] = []
        progress_events: list[tuple[int, int]] = []
        monkeypatch.setattr("report_agent.agents.analyst.time.sleep", lambda s: sleeps.append(s))

        class _FakeTransientModels:
            def generate_content(self, *, model, contents, config):
                nonlocal calls
                calls += 1
                raise exc_factory()

        analyst = NarrativeAnalyst(
            GeminiClient(api_key="k", load_env=False, sdk_client=SimpleNamespace(models=_FakeTransientModels())),
            max_retries=1,
            request_delay_sec=5.0,
            circuit_breaker_threshold=2,
        )
        res = analyst.generate_deck(
            golden_bundle,
            site_cfg,
            deck_spec,
            use_llm=True,
            progress_callback=lambda cur, tot, _msg: progress_events.append((cur, tot)),
        )
        # Stops after 2 consecutive sections fail with rate limit / timeout (instead of calling all 9)
        assert calls == 2
        # Sleeps only between section 1 -> 2, never for skipped sections
        assert len(sleeps) == 1
        assert res.llm_sections_total == len(LLM_TARGET_SECTIONS)
        assert res.llm_sections_succeeded == 0
        assert len(res.fallback_sections) == len(LLM_TARGET_SECTIONS)
        assert len(progress_events) == len(LLM_TARGET_SECTIONS)
        assert all(qa.passed for qa in res.qa_results.values())
