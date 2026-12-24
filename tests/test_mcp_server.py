"""Offline unit tests and stdio JSON-RPC subprocess smoke test for report_agent.mcp_server."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from report_agent.mcp_server import list_sites, resource_sites

ROOT = Path(__file__).resolve().parents[1]


def test_list_sites_and_resource(tmp_path: Path):
    res_sites = list_sites(out_dir=str(tmp_path))
    assert res_sites["status"] == "ok"
    tn = next((s for s in res_sites["sites"] if s["site_id"] == "thanhnien"), None)
    assert tn is not None
    assert tn["ui_pc_status"] == "verified"
    assert tn["ui_mob_status"] == "unknown"
    assert res_sites["recent_runs"] == []
    assert all(not Path(s["config_path"]).stem.startswith("_") for s in res_sites["sites"])
    assert all(s["site_id"] not in {"_template", "example_site"} for s in res_sites["sites"])

    # Create a minimal memo run under tmp_path and verify list_sites picks it up
    run_dir = tmp_path / "thanhnien_memo_20261102_20261115"
    (run_dir / "audit").mkdir(parents=True)
    (run_dir / "memo.md").write_text("# Memo\n", encoding="utf-8")
    (run_dir / "memo.docx").write_bytes(b"dummy")
    (run_dir / "audit" / "memo_numbers_check.json").write_text(
        json.dumps({"ok": True, "coverage": {"match_rate_pct": 100.0}}),
        encoding="utf-8",
    )
    (run_dir / "audit" / "memo_style_check.json").write_text(
        json.dumps({"ok": True, "warning_count": 0}),
        encoding="utf-8",
    )

    rep = list_sites(out_dir=str(tmp_path))
    assert rep["status"] == "ok"
    assert len(rep["recent_runs"]) == 1
    run_info = rep["recent_runs"][0]
    assert run_info["run_id"] == "thanhnien_memo_20261102_20261115"
    assert run_info["has_md"] is True
    assert run_info["has_docx"] is True
    assert run_info["numbers_ok"] is True
    assert run_info["style_ok"] is True

    # Resource sanity
    sites_res_txt = resource_sites()
    assert '"thanhnien"' in sites_res_txt
    assert "_template" not in sites_res_txt and "example_site" not in sites_res_txt


def test_mcp_config_example_is_valid_json():
    cfg_path = ROOT / "mcp_config.example.json"
    assert cfg_path.exists()
    parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "thanhnien-report-agent" not in parsed["mcpServers"]
    srv = parsed["mcpServers"]["report-agent"]
    assert srv["args"] == ["-m", "report_agent.mcp_server"]
    assert "PYTHONPATH" in srv["env"]


def test_stdio_subprocess_jsonrpc_smoke(tmp_path: Path):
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
        assert init_resp["result"]["serverInfo"]["name"] == "report-agent"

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
            "get_schema",
            "query_data",
            "compare_periods",
            "decompose_change",
            "calc",
            "build_weekly_snapshot",
            "ingest_data",
            "inspect_raw_files",
            "preview_raw_transform",
            "apply_raw_transform",
            "get_recent_memos",
            "get_site_context",
            "plot_chart",
            "save_memo",
        }
        assert len(tool_names) == 15
        # Context parameter must never leak into public MCP tool schemas
        for tool in tools:
            props = tool.get("inputSchema", {}).get("properties", {})
            assert "ctx" not in props, f"Internal Context parameter leaked into tool {tool['name']}"
            if tool["name"] == "plot_chart":
                assert len(props) == 17
            if tool["name"] == "apply_raw_transform":
                assert "overwrite_site_yaml" not in props

        # 4. prompts/list must expose weekly_analyst_memo and transform_raw_data
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "prompts/list", "params": {}}) + "\n"
        )
        proc.stdin.flush()
        prompts_line = out_queue.get(timeout=15)
        prompts_resp = json.loads(prompts_line)
        assert prompts_resp["id"] == 3
        prompt_names = {p["name"] for p in prompts_resp["result"]["prompts"]}
        assert prompt_names == {"weekly_analyst_memo", "transform_raw_data"}
        assert len(prompt_names) == 2
    finally:
        proc.stdin.close()
        proc.wait(timeout=15)

    # Confirm zero stray non-JSON lines on stdout
    while not out_queue.empty():
        extra_line = out_queue.get_nowait().strip()
        if extra_line:
            json.loads(extra_line)


def test_mcp_plot_chart_reset_ledger_security_and_e2e_memo_embed(tmp_path: Path):
    from docx import Document
    from report_agent import mcp_server

    # 1. Seed old ledger entry, then verify get_schema(reset_ledger=True) resets to c-0001
    mcp_server.reset_session_ledger()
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

    # Dirty memo with raw call_id is blocked by Hard Gate (draft_v1.md only, no memo.docx)
    dirty_memo_md = (
        "# Weekly Analyst Memo\n\n"
        f"Mobile giảm 1,606 click/ngày (-5.60%) trong kỳ ({dec_res['call_id']}).\n\n"
        f"{embed}\n"
    )
    blocked_res = mcp_server.save_memo(
        markdown=dirty_memo_md,
        site_id="thanhnien",
        run_id="custom_e2e_memo",
        export_docx=True,
        out_dir=str(tmp_path),
    )
    assert blocked_res["status"] == "needs_revision"
    assert blocked_res["memo_md_path"] is None
    assert blocked_res["memo_docx_path"] is None
    assert Path(blocked_res["draft_md_path"]).exists()
    assert not (tmp_path / "custom_e2e_memo" / "memo.docx").exists()

    # Clean memo passes Hard Gate and exports memo.md + memo.docx
    memo_md = (
        "# Weekly Analyst Memo\n\n"
        "Mobile giảm 1,606 click/ngày (-5.60%) trong kỳ.\n\n"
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
    assert save_res["export_quality_flag"] == "VERIFIED"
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


def test_mcp_multi_session_isolation_reset_ledger(tmp_path: Path):
    from report_agent import mcp_server

    # Client A initializes its session, runs decompose_change, and creates a chart
    res_a0 = mcp_server.get_schema(site_id="thanhnien", reset_ledger=True, session_id="client-a")
    assert res_a0["status"] == "ok"
    assert res_a0["call_id"] == "c-0001"
    dec_a = mcp_server.decompose_change(
        site_id="thanhnien",
        a_from="2026-11-02",
        a_to="2026-11-08",
        b_from="2026-11-09",
        b_to="2026-11-15",
        device="mob",
        session_id="client-a",
    )
    assert dec_a["status"] == "ok"
    assert dec_a["call_id"] == "c-0002"

    # Client B resets ONLY client-b
    res_b0 = mcp_server.get_schema(site_id="thanhnien", reset_ledger=True, session_id="client-b")
    assert res_b0["status"] == "ok"
    assert res_b0["call_id"] == "c-0001"

    # Client A's ledger must remain completely intact (still has c-0001 and c-0002)
    ledger_a = mcp_server.get_session_ledger(session_id="client-a")
    ledger_b = mcp_server.get_session_ledger(session_id="client-b")
    assert ledger_a is not ledger_b
    assert ledger_a.get_entry("c-0002") is not None
    assert ledger_b.get_entry("c-0002") is None


def test_mcp_no_hardcoded_site_id_and_env_default_override(monkeypatch, tmp_path: Path):
    import pytest
    from report_agent import mcp_server

    assert mcp_server.mcp.name == "report-agent"
    monkeypatch.delenv("REPORT_AGENT_DEFAULT_SITE", raising=False)

    # Without site_id and without REPORT_AGENT_DEFAULT_SITE, all site-scoped tools return a clear error
    missing_calls = [
        mcp_server.get_schema(),
        mcp_server.query_data(sql="SELECT 1 AS a"),
        mcp_server.compare_periods(
            a_from="2026-11-02", a_to="2026-11-08", b_from="2026-11-09", b_to="2026-11-15"
        ),
        mcp_server.decompose_change(
            a_from="2026-11-02", a_to="2026-11-08", b_from="2026-11-09", b_to="2026-11-15"
        ),
        mcp_server.build_weekly_snapshot(
            a_from="2026-11-02", a_to="2026-11-08", b_from="2026-11-09", b_to="2026-11-15"
        ),
        mcp_server.ingest_data(data_dir="data/golden"),
        mcp_server.preview_raw_transform(spec_dict={"site_id": ""}),
        mcp_server.apply_raw_transform(spec_dict={}),
        mcp_server.get_recent_memos(out_dir=str(tmp_path)),
        mcp_server.get_site_context(),
        mcp_server.plot_chart(
            chart_type="line_trend",
            title="Thiếu site_id sẽ báo lỗi rõ ràng",
            sql="SELECT 1 AS a",
            out_dir=str(tmp_path),
        ),
        mcp_server.save_memo(markdown="# Memo\n", out_dir=str(tmp_path)),
    ]
    for res in missing_calls:
        assert res["status"] == "error", res
        assert res["error_type"] == "ValueError", res
        assert "site_id" in res["message"]
        assert "REPORT_AGENT_DEFAULT_SITE" in res["message"]

    with pytest.raises(ValueError, match="site_id"):
        mcp_server.weekly_analyst_memo()

    # Controlled backward compatibility via REPORT_AGENT_DEFAULT_SITE env var
    monkeypatch.setenv("REPORT_AGENT_DEFAULT_SITE", "thanhnien")
    sid = "pytest-env-default-site"
    schema_res = mcp_server.get_schema(reset_ledger=True, session_id=sid)
    assert schema_res["status"] == "ok"
    assert schema_res["data"]["site_id"] == "thanhnien"

    ctx_res = mcp_server.get_site_context(session_id=sid)
    assert ctx_res["status"] == "ok"

    prompt_txt = mcp_server.weekly_analyst_memo()
    assert "thanhnien" in prompt_txt

    # New raw-transform tools/prompt also honor REPORT_AGENT_DEFAULT_SITE
    prev_res = mcp_server.preview_raw_transform(spec_dict={})
    assert prev_res["status"] == "fail"
    assert prev_res["site_id"] == "thanhnien"
    apply_res = mcp_server.apply_raw_transform(spec_dict={})
    assert apply_res["status"] == "error"
    assert apply_res["details"]["site_id"] == "thanhnien"
    assert "thanhnien" in mcp_server.transform_raw_data()

    # Explicit site_id still takes precedence (and validates) over env var
    bad_override = mcp_server.get_schema(site_id="nonexistent_site_xyz", session_id=sid)
    assert bad_override["status"] == "error"
    assert bad_override["error_type"] == "FileNotFoundError"
