"""Step 3 (P1) tests: MCP session isolation, HTTP transport context enforcement, and core ingest path security."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from report_agent import mcp_server
from report_agent.agent.runner import _resolve_safe_ingest_dir
from report_agent.store.ingest import (
    _resolve_site_config,
    build_box_daily,
    build_site_daily,
    ingest_to_csv,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
GOLDEN_WEB = GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx"
GOLDEN_BOX = GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx"


def _make_fake_http_ctx(
    *,
    headers: dict[str, str] | None = None,
    meta: Any = None,
    session_obj: Any = None,
) -> SimpleNamespace:
    req = SimpleNamespace(headers=headers) if headers is not None else None
    req_ctx = SimpleNamespace(request=req, meta=meta, session=session_obj)
    return SimpleNamespace(request_context=req_ctx)


# ---------------------------------------------------------------------------
# 1. Removal of global mutable _ACTIVE_DEFAULT_SESSION_ID
# ---------------------------------------------------------------------------


def test_reset_session_ledger_does_not_mutate_default_session():
    assert not hasattr(mcp_server, "_ACTIVE_DEFAULT_SESSION_ID")

    # Seed default session
    default_ledger = mcp_server.reset_session_ledger()
    assert default_ledger.session_id == "default"
    c_default = mcp_server.calc(expression="10 + 5")
    assert c_default["status"] == "ok"
    assert c_default["call_id"] == "c-0001"

    # Resetting user_a must NOT redirect default session to user_a or wipe default
    user_a_ledger = mcp_server.reset_session_ledger("user_a")
    assert user_a_ledger.session_id == "user_a"

    resolved_default = mcp_server.get_session_ledger()
    assert resolved_default.session_id == "default"
    assert resolved_default is not user_a_ledger
    assert resolved_default.get_entry("c-0001") is not None
    assert user_a_ledger.get_entry("c-0001") is None


# ---------------------------------------------------------------------------
# 2. Concurrent multi-thread isolation (ToolLedger, chart_paths, save_attempts)
# ---------------------------------------------------------------------------


def test_concurrent_two_threads_have_fully_isolated_session_state(tmp_path: Path):
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []
    results: dict[str, dict[str, Any]] = {}

    def _worker(
        sid: str,
        device: str,
        chart_type: str,
        chart_title: str,
        failed_save_count: int,
    ) -> None:
        try:
            mcp_server.reset_session_ledger(session_id=sid)
            barrier.wait(timeout=10)

            dec = mcp_server.decompose_change(
                site_id="thanhnien",
                a_from="2026-11-02",
                a_to="2026-11-08",
                b_from="2026-11-09",
                b_to="2026-11-15",
                device=device,  # type: ignore[arg-type]
                session_id=sid,
            )
            assert dec["status"] == "ok", dec

            calc_expr = "100 + 1" if sid == "u1" else "200 + 2"
            c_res = mcp_server.calc(expression=calc_expr, session_id=sid)
            assert c_res["status"] == "ok", c_res

            chart = mcp_server.plot_chart(
                chart_type=chart_type,  # type: ignore[arg-type]
                site_id="thanhnien",
                source_call_id=dec["call_id"],
                y_fields=["click_per_day_delta"],
                top_n=5,
                title=chart_title,
                run_id=f"chart_{sid}",
                out_dir=str(tmp_path / sid),
                session_id=sid,
            )
            assert chart["status"] == "ok", chart

            # Use the exact same shared run_id across both threads to prove
            # save_attempts are isolated per (session_id, run_id)
            save_statuses: list[tuple[str, int]] = []
            for _ in range(failed_save_count):
                s_res = mcp_server.save_memo(
                    markdown=f"# Weekly Memo\n- Số bịa kiểm thử {sid}: 98.76%.\n",
                    site_id="thanhnien",
                    run_id="shared_run_id",
                    export_docx=False,
                    out_dir=str(tmp_path / f"memo_{sid}"),
                    session_id=sid,
                )
                save_statuses.append((s_res["status"], int(s_res["attempt"])))

            results[sid] = {
                "dec": dec,
                "calc": c_res,
                "chart_path": Path(chart["data"]["chart_path"]),
                "chart_name": Path(chart["data"]["chart_path"]).name,
                "save_statuses": save_statuses,
            }
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(
        target=_worker,
        args=(
            "u1",
            "mob",
            "waterfall_contrib",
            "Mobile giảm 1,606 click/ngày (-5.60%) trong kỳ u1",
            1,
        ),
    )
    t2 = threading.Thread(
        target=_worker,
        args=(
            "u2",
            "pc",
            "horizontal_bar",
            "PC tăng 3.77% trong kỳ u2",
            3,
        ),
    )
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    assert not errors, f"Worker thread raised exception: {errors}"
    assert set(results.keys()) == {"u1", "u2"}

    state_u1 = mcp_server.get_session_state("u1")
    state_u2 = mcp_server.get_session_state("u2")

    # ToolLedger isolation
    assert state_u1.ledger is not state_u2.ledger
    assert state_u1.ledger.session_id == "u1"
    assert state_u2.ledger.session_id == "u2"
    assert state_u1.ledger.contains_value(101.0)
    assert not state_u1.ledger.contains_value(202.0)
    assert state_u2.ledger.contains_value(202.0)
    assert not state_u2.ledger.contains_value(101.0)

    # chart_paths isolation
    c1 = results["u1"]["chart_name"]
    c2 = results["u2"]["chart_name"]
    assert c1 != c2
    assert c1 in state_u1.chart_paths
    assert c2 not in state_u1.chart_paths
    assert c2 in state_u2.chart_paths
    assert c1 not in state_u2.chart_paths
    assert state_u1.chart_paths[c1] == results["u1"]["chart_path"]
    assert state_u2.chart_paths[c2] == results["u2"]["chart_path"]

    # save_attempts isolation (same run_id="shared_run_id", independent attempt counters)
    assert state_u1.save_attempts == {"shared_run_id": 1}
    assert state_u2.save_attempts == {"shared_run_id": 3}
    assert results["u1"]["save_statuses"] == [("needs_revision", 1)]
    assert results["u2"]["save_statuses"] == [
        ("needs_revision", 1),
        ("needs_revision", 2),
        ("needs_human_review", 3),
    ]


# ---------------------------------------------------------------------------
# 3. HTTP transport mode enforcement & FastMCP Context session extraction
# ---------------------------------------------------------------------------


def test_http_transport_rejects_missing_session_and_extracts_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    prev_transport = mcp_server.get_transport_mode()
    try:
        mcp_server.set_transport_mode("streamable-http")

        # 3a. No session_id and no active MCP request context -> MUST fail (never fallback to "default")
        monkeypatch.setattr(mcp_server.mcp, "get_context", lambda: SimpleNamespace(request_context=None))

        for res in (
            mcp_server.get_schema(site_id="thanhnien"),
            mcp_server.query_data(site_id="thanhnien", sql="SELECT 1 AS x"),
            mcp_server.calc(expression="1 + 1"),
            mcp_server.get_recent_memos(site_id="thanhnien", out_dir=str(tmp_path)),
            mcp_server.plot_chart(
                chart_type="line_trend",
                title="Kiểm thử HTTP không session",
                site_id="thanhnien",
                sql="SELECT 1 AS a",
                out_dir=str(tmp_path),
            ),
            mcp_server.save_memo(
                markdown="# Memo\n- Test.\n",
                site_id="thanhnien",
                run_id="http_rejected_run",
                export_docx=False,
                out_dir=str(tmp_path),
            ),
        ):
            assert res["status"] == "error", res
            assert res["error_type"] == "ValueError"
            assert "session_id" in res["message"]

        # Rejected save_memo must NOT create any output directory on disk
        assert not (tmp_path / "http_rejected_run").exists()

        # 3b. Explicit session_id works on HTTP transport
        explicit_res = mcp_server.calc(expression="11 + 22", session_id="http-explicit")
        assert explicit_res["status"] == "ok"
        assert mcp_server.get_session_ledger("http-explicit").contains_value(33.0)

        # 3c. Transport header Mcp-Session-Id from FastMCP Context isolates HTTP users automatically
        mcp_server.reset_session_ledger("http-alice")
        mcp_server.reset_session_ledger("http-bob")

        monkeypatch.setattr(
            mcp_server.mcp,
            "get_context",
            lambda: _make_fake_http_ctx(headers={"Mcp-Session-Id": "http-alice"}),
        )
        alice_calc = mcp_server.calc(expression="300 + 1")
        assert alice_calc["status"] == "ok"
        alice_save = mcp_server.save_memo(
            markdown="# Memo\n- Số ảo 77.77%.\n",
            site_id="thanhnien",
            run_id="http_same_run",
            export_docx=False,
            out_dir=str(tmp_path / "alice_out"),
        )
        assert alice_save["status"] == "needs_revision"
        assert alice_save["attempt"] == 1

        monkeypatch.setattr(
            mcp_server.mcp,
            "get_context",
            lambda: _make_fake_http_ctx(headers={"mcp-session-id": "http-bob"}),
        )
        bob_calc = mcp_server.calc(expression="400 + 2")
        assert bob_calc["status"] == "ok"
        bob_save = mcp_server.save_memo(
            markdown="# Memo\n- Số ảo 88.88%.\n",
            site_id="thanhnien",
            run_id="http_same_run",
            export_docx=False,
            out_dir=str(tmp_path / "bob_out"),
        )
        assert bob_save["status"] == "needs_revision"
        assert bob_save["attempt"] == 1  # NOT 2 -> isolated from http-alice!

        alice_state = mcp_server.get_session_state("http-alice")
        bob_state = mcp_server.get_session_state("http-bob")
        assert alice_state.ledger.contains_value(301.0)
        assert not alice_state.ledger.contains_value(402.0)
        assert bob_state.ledger.contains_value(402.0)
        assert not bob_state.ledger.contains_value(301.0)
        assert alice_state.save_attempts == {"http_same_run": 1}
        assert bob_state.save_attempts == {"http_same_run": 1}

        # 3d. Verify internal `ctx` parameter never leaks into any MCP tool inputSchema
        for tool in mcp_server.mcp._tool_manager.list_tools():
            props = tool.parameters.get("properties", {})
            assert "ctx" not in props, f"Internal ctx leaked into {tool.name}"
    finally:
        mcp_server.set_transport_mode(prev_transport)


# ---------------------------------------------------------------------------
# 4. Core store/ingest.py site_id & Path Traversal defense (Defense in Depth)
# ---------------------------------------------------------------------------


def test_store_ingest_blocks_malicious_site_id_and_path_traversal(tmp_path: Path):
    # 4a. Malicious / invalid site_id blocked directly at store/ingest.py
    for bad_site in ("../etc", "..\\etc", "thanhnien/../../evil", "BadUpper", "-leading", "", "   "):
        with pytest.raises(ValueError, match="site_id"):
            ingest_to_csv(bad_site, data_dir=GOLDEN_DIR, store_root=tmp_path)
        with pytest.raises(ValueError, match="site_id"):
            _resolve_site_config(bad_site)
        with pytest.raises(ValueError, match="site_id"):
            build_box_daily(bad_site, [GOLDEN_BOX])
        with pytest.raises(ValueError, match="site_id"):
            build_site_daily(bad_site, [GOLDEN_WEB])

    # 4b. data_dir traversal / outside ROOT_DIR/data blocked directly at ingest_to_csv
    with pytest.raises(ValueError, match="nằm ngoài"):
        ingest_to_csv("thanhnien", data_dir="../outside", store_root=tmp_path)

    with pytest.raises(ValueError, match="nằm ngoài"):
        ingest_to_csv("thanhnien", data_dir="data/../../Windows", store_root=tmp_path)

    with pytest.raises(ValueError, match="nằm ngoài"):
        ingest_to_csv("thanhnien", data_dir=tmp_path, store_root=tmp_path)

    # 4c. web_files / box_files outside allowed_data_root blocked directly at ingest_to_csv & builders
    outside_csv = tmp_path / "outside.csv"
    outside_csv.write_text("col\n1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="nằm ngoài"):
        ingest_to_csv("thanhnien", web_files=["../outside/web.csv"], store_root=tmp_path)

    with pytest.raises(ValueError, match="nằm ngoài"):
        ingest_to_csv("thanhnien", box_files=[outside_csv], store_root=tmp_path)

    with pytest.raises(ValueError, match="nằm ngoài"):
        build_box_daily("thanhnien", [outside_csv])

    with pytest.raises(ValueError, match="nằm ngoài"):
        build_site_daily("thanhnien", [outside_csv])

    # 4d. Explicit allowed_data_root allows files strictly within that root, still blocks escaping it
    sandbox_in = tmp_path / "sandbox_data"
    sandbox_in.mkdir()
    sample_box = pd.read_excel(GOLDEN_BOX, engine="openpyxl").head(3)
    in_csv = sandbox_in / "sample_box.csv"
    sample_box.to_csv(in_csv, index=False, encoding="utf-8-sig")

    rep = ingest_to_csv(
        "thanhnien",
        box_files=[in_csv],
        store_root=tmp_path / "sandbox_store",
        allowed_data_root=sandbox_in,
    )
    assert rep.site_id == "thanhnien"
    assert rep.box_rows_total > 0

    with pytest.raises(ValueError, match="nằm ngoài"):
        ingest_to_csv(
            "thanhnien",
            box_files=[outside_csv],
            store_root=tmp_path / "sandbox_store",
            allowed_data_root=sandbox_in,
        )

    # 4e. Defense in Depth: boundary layers in mcp_server and runner still reject traversal
    mcp_bad = mcp_server.ingest_data(site_id="thanhnien", data_dir="../outside")
    assert mcp_bad["status"] == "error"
    assert mcp_bad["error_type"] == "ValueError"

    with pytest.raises(ValueError, match="nằm ngoài"):
        _resolve_safe_ingest_dir("../outside", ROOT)
