"""Offline unit tests and stdio JSON-RPC subprocess smoke test for report_agent.mcp_server."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pandas as pd

from report_agent.llm.client import LlmAuthError
from report_agent.mcp_server import (
    check_api_health,
    generate_report,
    inspect_data_coverage,
    inspect_raw_boxes,
    list_reports,
    list_sites,
    query_report_facts,
    resource_sites,
    weekly_report_workflow,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
GOLDEN_WEB = GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx"
GOLDEN_BOX = GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx"
PERIOD_NOTES = ROOT / "context" / "period_notes.md"


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_list_sites_and_list_reports(tmp_path):
    res_sites = list_sites(out_dir=str(tmp_path))
    assert res_sites["status"] == "ok"
    tn = next((s for s in res_sites["sites"] if s["site_id"] == "thanhnien"), None)
    assert tn is not None
    assert tn["ui_pc_status"] == "verified"
    assert tn["ui_mob_status"] == "unknown"
    assert res_sites["recent_runs"] == []
    assert all(not Path(s["config_path"]).stem.startswith("_") for s in res_sites["sites"])
    assert all(s["site_id"] not in {"_template", "example_site"} for s in res_sites["sites"])

    # Create a minimal run manifest under tmp_path and verify list_reports picks it up
    run_dir = tmp_path / "thanhnien_20261102_20261115"
    (run_dir / "audit").mkdir(parents=True)
    (run_dir / "report.docx").write_bytes(b"dummy")
    (run_dir / "audit" / "run_manifest.json").write_text(
        json.dumps(
            {
                "site_id": "thanhnien",
                "dataset_tag": "REAL",
                "period": {"labels": {"full_label": "02/11 – 15/11/2026", "slug": "20261102_20261115"}},
                "narrative_source": "fallback",
                "model_id": None,
                "llm_sections_succeeded": 0,
                "llm_sections_total": 0,
                "fallback_sections": [],
                "token_usage": {},
                "run_timestamp_iso": "2026-12-15T10:00:00+00:00",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rep = list_reports(out_dir=str(tmp_path))
    assert rep["status"] == "ok"
    assert rep["count"] == 1
    assert rep["reports"][0]["run_id"] == "thanhnien_20261102_20261115"
    assert rep["reports"][0]["has_docx"] is True
    assert rep["reports"][0]["has_pptx"] is False

    # Resource & prompt sanity
    sites_res_txt = resource_sites()
    assert '"thanhnien"' in sites_res_txt
    assert "_template" not in sites_res_txt and "example_site" not in sites_res_txt
    wf_prompt = weekly_report_workflow(site_id="sample_news", data_dir="data/golden", period_notes="Test note")
    assert "inspect_data_coverage" in wf_prompt and "generate_report" in wf_prompt and "sample_news" in wf_prompt


def test_inspect_data_coverage_golden_and_incomplete_and_missing(tmp_path):
    # 1. Golden dataset (full 14 days Mon-Sun)
    cov_ok = asyncio.run(inspect_data_coverage(site_id="thanhnien", data_dir="data/golden"))
    assert cov_ok["status"] == "ok"
    assert cov_ok["web_min"] == "2026-11-02"
    assert cov_ok["box_max"] == "2026-11-15"
    assert cov_ok["common_days_count"] == 14
    assert cov_ok["suggested_latest_period"] is not None
    assert cov_ok["suggested_latest_period"]["slug"] == "20261102_20261115"
    assert cov_ok["period_issue"] is None

    # 2. Incomplete dataset (< 14 days) -> period_issue populated clearly
    inc_dir = tmp_path / "incomplete_data"
    inc_dir.mkdir()
    w_df = pd.read_excel(GOLDEN_WEB, engine="openpyxl")
    b_df = pd.read_excel(GOLDEN_BOX, engine="openpyxl")
    first_7_dates = sorted(w_df["Date"].unique())[:7]
    w_df[w_df["Date"].isin(first_7_dates)].to_excel(
        inc_dir / "website_overview_partial.xlsx", sheet_name="Query result", index=False
    )
    b_df[b_df["Date"].isin(first_7_dates)].to_excel(
        inc_dir / "box_rec_overview_partial.xlsx", sheet_name="Query result", index=False
    )

    cov_inc = asyncio.run(inspect_data_coverage(site_id="thanhnien", data_dir=str(inc_dir)))
    assert cov_inc["status"] == "ok"
    assert cov_inc["common_days_count"] == 7
    assert cov_inc["suggested_latest_period"] is None
    assert cov_inc["period_issue"] is not None
    assert cov_inc["period_issue"]["code"] == "MISSING_DATES_IN_WINDOW"

    # 3. Missing directory -> structured error with period_issue
    cov_missing = asyncio.run(
        inspect_data_coverage(site_id="thanhnien", data_dir=str(tmp_path / "missing_dir"))
    )
    assert cov_missing["status"] == "error"
    assert cov_missing["error_type"] == "FileNotFoundError"
    assert cov_missing["period_issue"] is not None


    # 4. Raw box inspection tool (no SiteConfig required)
    raw_info = asyncio.run(inspect_raw_boxes(data_dir="data/golden"))
    assert raw_info["status"] == "ok"
    assert raw_info["web_domains"] == ["thanhnien"]
    assert raw_info["box_domains"] == ["thanhnien"]
    assert raw_info["common_days_count"] == 14
    assert raw_info["unique_box_names"] == 113
    assert len(raw_info["boxes_summary"]) == 113
    assert raw_info["inferred_prefixes"]["detail_pattern"] == "^tn_detail_.*$"


def test_check_api_health_mock_ok_and_auth_error(monkeypatch):
    class _OkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def health_check(self):
            return {
                "ok": True,
                "model_id": self.kwargs.get("model_id", "gemini-2.5-flash"),
                "display_name": "Gemini 2.5 Flash",
                "vertexai": False,
                "latency_ms": 12.3,
            }

    monkeypatch.setattr("report_agent.mcp_server.GeminiClient", _OkClient)
    ok_res = asyncio.run(check_api_health(model="gemini-2.5-flash"))
    assert ok_res["status"] == "ok"
    assert ok_res["ok"] is True
    assert ok_res["model_id"] == "gemini-2.5-flash"

    class _AuthErrClient:
        def __init__(self, **kwargs):
            pass

        def health_check(self):
            raise LlmAuthError("Bad API key AIzaSyFakeSecretToken1234567890abcd rejected (HTTP 401)")

    monkeypatch.setattr("report_agent.mcp_server.GeminiClient", _AuthErrClient)
    err_res = asyncio.run(check_api_health())
    assert err_res["status"] == "error"
    assert err_res["ok"] is False
    assert err_res["error_type"] == "LlmAuthError"
    assert "AIzaSyFakeSecretToken" not in err_res["message"]
    assert "[REDACTED_API_KEY]" in err_res["message"]


def test_generate_report_docx_and_query_facts_without_mutating_period_notes(tmp_path):
    notes_before_hash = _sha256_bytes(PERIOD_NOTES)
    notes_before_text = PERIOD_NOTES.read_text(encoding="utf-8")

    gen_res = asyncio.run(
        generate_report(
            site_id="thanhnien",
            data_dir="data/golden",
            output_format="docx",
            use_llm=False,
            verify_strict=True,
            period_notes="Thử ghi chú MCP ngày 10/11",
            out_dir=str(tmp_path),
        )
    )
    assert gen_res["status"] == "ok"
    assert gen_res["run_id"] == "thanhnien_20261102_20261115"
    assert gen_res["period"]["slug"] == "20261102_20261115"

    docx_path = Path(gen_res["artifacts"]["docx_path"])
    assert docx_path.exists()
    assert gen_res["artifacts"]["pptx_path"] is None
    assert len(gen_res["artifacts"]["chart_files"]) == 5

    highlights = gen_res["executive_highlights"]
    assert "baseline_state" in highlights
    assert len(highlights["top_findings"]) >= 1
    assert "executive_summary_bullets" in highlights

    # context/period_notes.md must remain strictly untouched
    assert _sha256_bytes(PERIOD_NOTES) == notes_before_hash
    assert PERIOD_NOTES.read_text(encoding="utf-8") == notes_before_text

    # list_reports sees the generated run
    rep_list = list_reports(out_dir=str(tmp_path))
    assert rep_list["count"] == 1
    assert rep_list["reports"][0]["run_id"] == "thanhnien_20261102_20261115"

    # query_report_facts filters Mobile related_btv accurately
    q_res = query_report_facts(
        device="mob",
        box_id="related_btv",
        out_dir=str(tmp_path),
    )
    assert q_res["status"] == "ok"
    assert q_res["run_id"] == "thanhnien_20261102_20261115"
    assert q_res["total_matching_facts"] > 0
    assert any(f.get("fact_id") == "box.mob.related_btv.contrib_pp.wow" for f in q_res["facts"])
    assert any(r.get("box_id") == "related_btv" and r.get("device") == "mob" for r in q_res["kpi_rows"])
    assert len(q_res["findings"]) >= 1


def test_security_path_traversal_and_invalid_inputs(tmp_path):
    res_gen = asyncio.run(
        generate_report(site_id="../evil", use_llm=False, out_dir=str(tmp_path))
    )
    assert res_gen["status"] == "error"
    assert res_gen["error_type"] == "ValueError"

    res_cov = asyncio.run(inspect_data_coverage(site_id="../evil"))
    assert res_cov["status"] == "error"
    assert res_cov["error_type"] == "ValueError"

    res_tpl = asyncio.run(inspect_data_coverage(site_id="_template"))
    assert res_tpl["status"] == "error"
    assert res_tpl["error_type"] == "ValueError"

    res_q = query_report_facts(run_id="../evil", out_dir=str(tmp_path))
    assert res_q["status"] == "error"
    assert res_q["error_type"] == "ValueError"


def test_mcp_config_example_is_valid_json():
    cfg_path = ROOT / "mcp_config.example.json"
    assert cfg_path.exists()
    parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
    srv = parsed["mcpServers"]["thanhnien-report-agent"]
    assert srv["args"] == ["-m", "report_agent.mcp_server"]
    assert "PYTHONPATH" in srv["env"]


def test_stdio_subprocess_jsonrpc_smoke(tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.Popen(
        [sys.executable, "-m", "report_agent.mcp_server"],
        cwd=str(tmp_path),  # verify cwd-independence outside project root
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert proc.stdin is not None and proc.stdout is not None

    out_queue: queue.Queue[str] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            out_queue.put(line)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    try:
        # 1. initialize
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest-smoke", "version": "1.0"},
            },
        }
        proc.stdin.write(json.dumps(init_req) + "\n")
        proc.stdin.flush()

        init_line = out_queue.get(timeout=15)
        init_resp = json.loads(init_line)
        assert init_resp["id"] == 1
        assert "result" in init_resp

        # 2. notifications/initialized
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n"
        )
        proc.stdin.flush()

        # 3. tools/list
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        )
        proc.stdin.flush()

        tools_line = out_queue.get(timeout=15)
        tools_resp = json.loads(tools_line)
        assert tools_resp["id"] == 2
        tools = tools_resp["result"]["tools"]
        tool_names = {tool["name"] for tool in tools}
        assert tool_names == {
            "list_sites",
            "check_api_health",
            "inspect_raw_boxes",
            "inspect_data_coverage",
            "generate_report",
            "list_reports",
            "query_report_facts",
            "get_schema",
            "query_data",
            "compare_periods",
            "decompose_change",
            "calc",
            "get_site_context",
            "plot_chart",
            "save_memo",
        }
        # Context parameter must never leak into public MCP tool schemas
        for tool in tools:
            props = tool.get("inputSchema", {}).get("properties", {})
            assert "ctx" not in props, f"Internal Context parameter leaked into tool {tool['name']}"
            if tool["name"] == "plot_chart":
                assert len(props) == 16

        # 4. prompts/list must expose both weekly_report_workflow and weekly_analyst_memo
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "prompts/list", "params": {}}) + "\n"
        )
        proc.stdin.flush()
        prompts_line = out_queue.get(timeout=15)
        prompts_resp = json.loads(prompts_line)
        assert prompts_resp["id"] == 3
        prompt_names = {p["name"] for p in prompts_resp["result"]["prompts"]}
        assert {"weekly_report_workflow", "weekly_analyst_memo"}.issubset(prompt_names)
    finally:
        proc.stdin.close()
        proc.wait(timeout=15)

    # Confirm zero stray non-JSON lines on stdout
    while not out_queue.empty():
        extra_line = out_queue.get_nowait().strip()
        if extra_line:
            json.loads(extra_line)


def test_mcp_defaults_compact_payload_and_progress_reporting(tmp_path, monkeypatch):
    import inspect
    from types import SimpleNamespace
    from report_agent.llm.client import GeminiClient
    from report_agent.schemas import StructuredClaim, StructuredSlideDraft

    # A5: generate_report defaults must match CLI (use_llm=False, verify_strict=False)
    sig_gen = inspect.signature(generate_report)
    assert sig_gen.parameters["use_llm"].default is False
    assert sig_gen.parameters["verify_strict"].default is False

    # B11: query_report_facts defaults to limit=15 and strips *_legacy & warning details
    sig_q = inspect.signature(query_report_facts)
    assert sig_q.parameters["limit"].default == 15

    # Run default generate_report (no args other than out_dir)
    res_def = asyncio.run(generate_report(out_dir=str(tmp_path)))
    assert res_def["status"] == "ok"
    assert res_def["narrative"]["narrative_source"] == "fallback"
    assert res_def["narrative"]["qa_summary"]["sections_failed"] == 0
    assert res_def["narrative"]["qa_summary"]["sections_total"] > 0

    q_def = query_report_facts(out_dir=str(tmp_path))
    assert q_def["status"] == "ok"
    assert len(q_def["facts"]) <= 15
    assert q_def["kpi_rows"]
    assert "exit_view_pct_legacy" not in q_def["kpi_rows"][0]
    assert "click_depth_legacy" not in q_def["kpi_rows"][0]
    for w in q_def["quality_warnings"]:
        assert set(w.keys()) == {"gate", "code", "message"}

    # A5: progress callback reports per-section progress when use_llm=True
    progress_calls: list[tuple[float, float]] = []

    class _FakeCtx:
        async def info(self, msg: str) -> None:
            pass

        async def report_progress(self, progress: float, total: float | None = None, message: str | None = None) -> None:
            progress_calls.append((progress, float(total or 0)))

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            # Force fast parse/fallback or valid minimal draft
            d = StructuredSlideDraft(slide_id="site_traffic_overview", section_key="insights_body", claims=[])
            return SimpleNamespace(text=d.model_dump_json())

    monkeypatch.setattr(
        "report_agent.orchestrator.GeminiClient",
        lambda **kw: GeminiClient(
            api_key="dummy",
            load_env=False,
            sdk_client=SimpleNamespace(models=_FakeModels()),
            **{k: v for k, v in kw.items() if k not in {"api_key", "load_env", "sdk_client"}},
        ),
    )
    res_llm = asyncio.run(
        generate_report(
            out_dir=str(tmp_path / "llm_prog"),
            use_llm=True,
            skip_doc=True,
            llm_delay_sec=0.0,
            ctx=_FakeCtx(),  # type: ignore[arg-type]
        )
    )
    assert res_llm["status"] == "ok"
    assert len(progress_calls) == 9
    assert progress_calls[-1] == (9.0, 9.0)


def test_mcp_plot_chart_reset_ledger_security_and_e2e_memo_embed(tmp_path):
    from docx import Document
    from report_agent import mcp_server

    # 1. Seed old ledger entry, then verify get_schema(reset_ledger=True) resets to c-0001
    mcp_server.reset_session_ledger(session_id="pre-reset")
    old_calc = mcp_server.calc(expression="1 + 1")
    assert old_calc["status"] == "ok"
    assert old_calc["call_id"] == "c-0001"

    schema_res = mcp_server.get_schema(site_id="thanhnien", reset_ledger=True)
    assert schema_res["status"] == "ok"
    assert schema_res["call_id"] == "c-0001"

    # Bad site_id must NOT wipe existing ledger
    bad_schema = mcp_server.get_schema(site_id="../evil", reset_ledger=True)
    assert bad_schema["status"] == "error"
    assert mcp_server.get_session_ledger().get_entry("c-0001") is not None

    # 2. Path traversal blocked on plot_chart
    bad_site = mcp_server.plot_chart(
        chart_type="line_trend",
        site_id="../evil",
        sql="SELECT 1 AS a",
        title="Kiểm tra chặn path traversal trên site_id",
        out_dir=str(tmp_path),
    )
    assert bad_site["status"] == "error"
    assert bad_site["error_type"] == "ValueError"

    bad_run = mcp_server.plot_chart(
        chart_type="line_trend",
        site_id="thanhnien",
        run_id="../evil",
        sql="SELECT 1 AS a",
        title="Kiểm tra chặn path traversal trên run_id",
        out_dir=str(tmp_path),
    )
    assert bad_run["status"] == "error"
    assert bad_run["error_type"] == "ValueError"

    # 3. E2E: decompose_change -> plot_chart (default run_id) -> save_memo (different run_id)
    dec_res = mcp_server.decompose_change(
        site_id="thanhnien",
        a_from="2026-11-02",
        a_to="2026-11-08",
        b_from="2026-11-09",
        b_to="2026-11-15",
        device="mob",
    )
    assert dec_res["status"] == "ok"

    chart_res = mcp_server.plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec_res["call_id"],
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Mobile giảm 1,606 click/ngày (-5.60%): cả box ALG lẫn BTV đều kéo giảm",
        out_dir=str(tmp_path),
    )
    assert chart_res["status"] == "ok", chart_res
    embed = chart_res["data"]["markdown_embed"]
    assert "c-00" not in embed.lower()
    src_chart_path = Path(chart_res["data"]["chart_path"])
    assert src_chart_path.exists()

    memo_md = (
        "# Weekly Analyst Memo\n\n"
        f"Mobile giảm 1,606 click/ngày (-5.60%) trong kỳ ({dec_res['call_id']}).\n\n"
        f"{embed}\n"
    )
    save_res = mcp_server.save_memo(
        markdown=memo_md,
        site_id="thanhnien",
        run_id="custom_e2e_memo",
        export_docx=True,
        out_dir=str(tmp_path),
    )
    assert save_res["status"] == "ok"
    assert save_res["verify_numbers"]["ok"] is True

    # PNG auto-copied into custom_e2e_memo/charts/
    copied_png = tmp_path / "custom_e2e_memo" / "charts" / src_chart_path.name
    assert copied_png.exists()

    # Verify docx contains exactly 1 inline image and clean caption (no c-00)
    doc = Document(save_res["memo_docx_path"])
    assert len(doc.inline_shapes) == 1
    non_empty_texts = [p.text for p in doc.paragraphs if p.text.strip()]
    cap_text = non_empty_texts[-1]
    assert "Mobile giảm 1,606" in cap_text
    assert "c-00" not in cap_text.lower()

    # Prompt mentions get_schema(reset_ledger=True) and plot_chart
    prompt_txt = mcp_server.weekly_analyst_memo(site_id="thanhnien")
    assert "reset_ledger=True" in prompt_txt
    assert "plot_chart" in prompt_txt
