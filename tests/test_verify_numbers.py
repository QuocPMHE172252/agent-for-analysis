"""Unit tests for memo.verify_numbers against ToolLedger."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from report_agent.memo import MemoVerificationError, verify_numbers
from report_agent.toolkit import ToolLedger, ToolResult, build_number_variants, calc


def _make_sample_ledger() -> ToolLedger:
    ledger = ToolLedger(session_id="test-verify-ledger")
    res = ToolResult(
        status="ok",
        call_id=ledger.next_call_id(),
        tool="compare_periods",
        params={"site_id": "thanhnien"},
        data={
            "click_wow_pct": -8.29926,
            "contrib_pp": -1.52533,
            "clicks_per_day": 5056.9285,
            "ctr_pct": 2.91431,
            "exit_view_rate": 0.44753,
            "pc_click_wow_pct": 3.76578,
        },
        row_count=1,
    )
    ledger.record(res)
    return ledger


def test_verify_numbers_matches_ledger_and_writes_json(tmp_path: Path):
    ledger = _make_sample_ledger()
    memo = (
        "# Weekly Memo\n"
        "- Mobile click giảm 8.30% (`-1.53pp`) (c-0001).\n"
        "- Trung bình đạt 5,057 click/ngày, CTR 2.91%, Exit View 44.75%.\n"
        "- PC click tăng 3.77% (`+3.77%`).\n"
    )
    out_file = tmp_path / "memo_numbers_check.json"
    rep = verify_numbers(memo, ledger, output_path=out_file)
    assert rep["ok"] is True
    assert rep["unmatched"] == []
    assert rep["coverage"]["total_tokens"] == 7
    assert rep["coverage"]["matched_tokens"] == 7
    assert rep["coverage"]["match_rate_pct"] == 100.0

    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["ok"] is True
    assert saved["coverage"]["ledger_entries"] == 1


def test_verify_numbers_rounding_half_ulp_and_vn_sign_conventions():
    ledger = _make_sample_ledger()
    # Slightly rounded within ±0.5 ULP of the last shown digit + VN comma decimals
    memo = (
        "Click giảm 8,3% (tương đương -8.30%, -1,5pp, 5,057 click/ngày, CTR 2,9%, Exit View 44,8%).\n"
    )
    rep = verify_numbers(memo, ledger)
    assert rep["ok"] is True
    assert rep["unmatched"] == []


def test_verify_numbers_catches_fabricated_numbers_and_strict_raises():
    ledger = _make_sample_ledger()
    memo = (
        "- Đã đo: Mobile giảm 8.30% (c-0001).\n"
        "- Số bịa: tỷ lệ tăng 19.99% và mất 999 click/ngày.\n"
    )
    rep = verify_numbers(memo, ledger, strict=False)
    assert rep["ok"] is False
    bad_tokens = [item["token"] for item in rep["unmatched"]]
    assert bad_tokens == ["19.99%", "999"]
    assert rep["unmatched"][0]["line"] == 2
    assert "19.99%" in rep["unmatched"][0]["context"]

    with pytest.raises(MemoVerificationError) as exc_info:
        verify_numbers(memo, ledger, strict=True)
    assert exc_info.value.report["ok"] is False


def test_verify_numbers_ignores_dates_years_headings_call_ids_and_box_names():
    ledger = _make_sample_ledger()
    memo = (
        "# 1. Báo cáo tuần 2 (02–08/11 vs 09–15/11/2026)\n"
        "## 2.1 Phân tích chi tiết\n"
        "1. Giai đoạn từ 2026-11-02 đến 2026-11-15: `foryou1`, `foryou2`, `boxcate_1_13`.\n"
        "2. Ở Tầng 3, Mục 2, Bước 4, Thứ 5, Hình 3, Bảng 2 và Slide 9 (c-0001, c-0012): ![](charts/fig1_traffic.png)\n"
        "- Xem https://example.com/report/2026/12345\n"
        "- Số liệu thật duy nhất: CTR 2.91%.\n"
    )
    rep = verify_numbers(memo, ledger)
    assert rep["ok"] is True
    assert rep["unmatched"] == []
    assert rep["coverage"]["total_tokens"] == 1


def test_verify_numbers_derived_calc_vs_uncalculated():
    ledger = _make_sample_ledger()
    # Seed source values in ledger so derived calc is backed by real ToolLedger data
    src_res = ToolResult(
        status="ok",
        call_id=ledger.next_call_id(),
        tool="query_data",
        params={"site_id": "thanhnien"},
        data={"rows": [{"clicks_w2": 27099.57, "clicks_w1": 28705.71}]},
        row_count=1,
    )
    ledger.record(src_res)

    # Before calling calc(), derived value -229.45 must be flagged as unmatched
    memo = "Chênh lệch ước tính là -229.45 click/ngày."
    rep_before = verify_numbers(memo, ledger)
    assert rep_before["ok"] is False
    assert [u["token"] for u in rep_before["unmatched"]] == ["-229.45"]

    # Constant-only calc without valid backing input cannot smuggle numbers into verify_numbers
    r_fake = calc("round(77.77, 2)", ledger=ledger)
    assert r_fake.status == "ok"
    assert r_fake.data["origin"] == "constant_only"
    assert verify_numbers("Tăng 77.77%.", ledger)["ok"] is False

    # After calling data-backed calc(), derived value enters ToolLedger and passes
    r_calc = calc("round((27099.57 - 28705.71) / 7, 2)", inputs=[src_res.call_id], ledger=ledger)
    assert r_calc.status == "ok"
    assert r_calc.data["origin"] == "derived_from_ledger"
    rep_after = verify_numbers(memo, ledger)
    assert rep_after["ok"] is True
    assert rep_after["unmatched"] == []


def test_verify_numbers_scans_image_alt_text_but_ignores_image_path():
    ledger = _make_sample_ledger()

    # Fabricated number inside alt text MUST be caught
    rep_bad = verify_numbers("![alt có 77.77%](charts/a.png)", ledger)
    assert rep_bad["ok"] is False
    assert [item["token"] for item in rep_bad["unmatched"]] == ["77.77%"]

    # Empty alt text with numbers inside file path MUST remain ignored
    rep_path = verify_numbers("![](charts/fig1_1234.png)", ledger)
    assert rep_path["ok"] is True
    assert rep_path["coverage"]["total_tokens"] == 0

    # Verified number inside alt text passes while numbers in path are ignored
    rep_ok = verify_numbers("![Mobile giảm 8.30%](charts/c0005_20261115.png)", ledger)
    assert rep_ok["ok"] is True
    assert rep_ok["coverage"]["total_tokens"] == 1


def test_build_number_variants_positive_signed_comma_integer_and_verify():
    assert "+1,606" in build_number_variants(1606.14)
    assert "+1,606" in build_number_variants(1606.0)
    assert "+472" in build_number_variants(472.3)

    neg_variants = build_number_variants(-1606.14)
    assert "-1,606" in neg_variants
    assert "+1,606" not in neg_variants

    ledger = ToolLedger(session_id="test-signed-comma-ledger")
    ledger.record(
        ToolResult(
            status="ok",
            call_id=ledger.next_call_id(),
            tool="compare_periods",
            params={"site_id": "thanhnien"},
            data={"click_per_day_delta": 1606.14},
            row_count=1,
        )
    )
    assert ledger.contains_token("+1,606") is True
    rep = verify_numbers("Tăng +1,606 click/ngày.", ledger)
    assert rep["ok"] is True
    assert rep["unmatched"] == []


# ---------------------------------------------------------------------------
# Step 4 (P1): Scorecard 2x7 semantic binding, snapshot movers, Hard Gate parity
# ---------------------------------------------------------------------------


def test_verify_scorecard_rows_catches_mobile_pc_swaps():
    from report_agent.data.local_provider import load_site_config
    from report_agent.memo import verify_scorecard_rows
    from report_agent.toolkit import build_weekly_snapshot

    root = Path(__file__).resolve().parents[1]
    store_root = root / "data" / "store"
    cfg_path = root / "knowledge" / "sites" / "thanhnien.yaml"
    site_cfg = load_site_config(cfg_path)

    ledger = ToolLedger(session_id="test-scorecard-swap")
    snap = build_weekly_snapshot(
        "thanhnien",
        "2026-11-02",
        "2026-11-08",
        "2026-11-09",
        "2026-11-15",
        ledger=ledger,
        store_root=store_root,
        site_config_path=cfg_path,
    )
    assert snap.status == "ok", snap.error

    sc_md = snap.data["baseline_scorecard"]["scorecard_markdown"]
    assert verify_scorecard_rows(sc_md, ledger) == []
    rep_ok = verify_numbers(sc_md, ledger, site_cfg=site_cfg)
    assert rep_ok["ok"] is True
    assert rep_ok["semantic_mismatches"] == []

    lines = sc_md.splitlines()
    assert len(lines) == 4  # header, sep, Mobile Web, PC Desktop
    mob_cells = [c.strip() for c in lines[2].strip("|").split("|")]
    pc_cells = [c.strip() for c in lines[3].strip("|").split("|")]

    def _rebuild(m_cells: list[str], p_cells: list[str]) -> str:
        return "\n".join(
            [
                lines[0],
                lines[1],
                "| " + " | ".join(m_cells) + " |",
                "| " + " | ".join(p_cells) + " |",
            ]
        )

    # 1. Swap PV nền W2/ngày (WoW) between Mobile and PC (2 tokens per cell)
    m_pv, p_pv = list(mob_cells), list(pc_cells)
    m_pv[1], p_pv[1] = p_pv[1], m_pv[1]
    rep_pv = verify_numbers(_rebuild(m_pv, p_pv), ledger, site_cfg=site_cfg)
    assert rep_pv["unmatched"] == []
    assert rep_pv["ok"] is False
    assert len(rep_pv["semantic_mismatches"]) >= 2
    assert {m["device"] for m in rep_pv["semantic_mismatches"]} == {"mob", "pc"}
    assert any(m["metric"] == "pv_w2_per_day" for m in rep_pv["semantic_mismatches"])

    # 2. Swap Click Detail/ngày (W1 -> W2 · WoW) between Mobile and PC (3 tokens per cell)
    m_clk, p_clk = list(mob_cells), list(pc_cells)
    m_clk[4], p_clk[4] = p_clk[4], m_clk[4]
    rep_clk = verify_numbers(_rebuild(m_clk, p_clk), ledger, site_cfg=site_cfg)
    assert rep_clk["unmatched"] == []
    assert rep_clk["ok"] is False
    assert {m["device"] for m in rep_clk["semantic_mismatches"]} == {"mob", "pc"}
    assert any(m["metric"] == "detail_clicks_w2_per_day" for m in rep_clk["semantic_mismatches"])
    assert any(m["metric"] == "detail_clicks_wow_pct" for m in rep_clk["semantic_mismatches"])

    # 3. Swap CTR chung Detail (W1 -> W2) between Mobile and PC (3 tokens per cell)
    m_ctr, p_ctr = list(mob_cells), list(pc_cells)
    m_ctr[5], p_ctr[5] = p_ctr[5], m_ctr[5]
    rep_ctr = verify_numbers(_rebuild(m_ctr, p_ctr), ledger, site_cfg=site_cfg)
    assert rep_ctr["unmatched"] == []
    assert rep_ctr["ok"] is False
    assert {m["device"] for m in rep_ctr["semantic_mismatches"]} == {"mob", "pc"}
    assert any(m["metric"] == "detail_ctr_w2_pct" for m in rep_ctr["semantic_mismatches"])


def test_verify_numbers_reads_snapshot_positive_and_negative_movers():
    """Verify build_weekly_snapshot positive_movers / negative_movers are indexed by verify_numbers."""
    ledger = ToolLedger(session_id="test-snapshot-movers")
    snap_res = ToolResult(
        status="ok",
        call_id=ledger.next_call_id(),
        tool="build_weekly_snapshot",
        params={"site_id": "thanhnien"},
        data={
            "decomposition": {
                "mob": {
                    "positive_movers": [
                        {
                            "box_id": "foryou1",
                            "display_label": "Dành cho bạn - top",
                            "contrib_pp": 2.45,
                            "click_wow_pct": 11.20,
                            "robust": True,
                        }
                    ],
                    "negative_movers": [
                        {
                            "box_id": "related_alg",
                            "display_label": "Tin liên quan (ALG)",
                            "contrib_pp": -3.80,
                            "click_wow_pct": -14.50,
                            "robust": True,
                        }
                    ],
                },
                "pc": {
                    "positive_movers": [],
                    "negative_movers": [],
                },
            }
        },
        row_count=2,
    )
    ledger.record(snap_res)

    valid_table = (
        "### Mobile Web\n\n"
        "| Box | Click WoW | Đóng góp (pp) |\n"
        "| :--- | ---: | ---: |\n"
        "| Dành cho bạn - top | +11.20% | +2.45pp |\n"
        "| Tin liên quan (ALG) | -14.50% | -3.80pp |\n"
    )
    rep_ok = verify_numbers(valid_table, ledger)
    assert rep_ok["ok"] is True
    assert rep_ok["semantic_mismatches"] == []

    # Swap contrib_pp & click_wow_pct between positive_mover and negative_mover
    swapped_table = (
        "### Mobile Web\n\n"
        "| Box | Click WoW | Đóng góp (pp) |\n"
        "| :--- | ---: | ---: |\n"
        "| Dành cho bạn - top | -14.50% | -3.80pp |\n"
        "| Tin liên quan (ALG) | +11.20% | +2.45pp |\n"
    )
    rep_bad = verify_numbers(swapped_table, ledger)
    assert rep_bad["unmatched"] == []
    assert rep_bad["ok"] is False
    assert len(rep_bad["semantic_mismatches"]) == 4
    assert {m["box_id"] for m in rep_bad["semantic_mismatches"]} == {"foryou1", "related_alg"}
    assert {m["metric"] for m in rep_bad["semantic_mismatches"]} == {"click_wow_pct", "contrib_pp"}


def test_hard_gate_parity_between_mcp_save_memo_and_agent_runner(tmp_path: Path):
    """Same dirty draft passes through mcp_server.save_memo() and AnalystAgentRunner.run() with identical Hard Gate blocks."""
    from report_agent import mcp_server
    from report_agent.agent import AnalystAgentRunner, LLMResponse, MockLLMClient, ToolCallRequest

    root = Path(__file__).resolve().parents[1]
    store_root = root / "data" / "store"
    w1_from, w1_to = "2026-11-02", "2026-11-08"
    w2_from, w2_to = "2026-11-09", "2026-11-15"

    # 1. Run via MCP save_memo with build_weekly_snapshot in an isolated session
    sid = "parity-mcp-session"
    mcp_server.reset_session_ledger(sid)
    snap_mcp = mcp_server.build_weekly_snapshot(
        site_id="thanhnien",
        a_from=w1_from,
        a_to=w1_to,
        b_from=w2_from,
        b_to=w2_to,
        session_id=sid,
    )
    assert snap_mcp["status"] == "ok"

    # Build a dirty draft with 3 distinct violations:
    # (a) fabricated number 88.88%, (b) Mobile<->PC PV swap in Scorecard 2x7, (c) raw box_id + call_id lint warnings
    sc_lines = snap_mcp["data"]["baseline_scorecard"]["scorecard_markdown"].splitlines()
    mob_cells = [c.strip() for c in sc_lines[2].strip("|").split("|")]
    pc_cells = [c.strip() for c in sc_lines[3].strip("|").split("|")]
    mob_cells[1], pc_cells[1] = pc_cells[1], mob_cells[1]
    swapped_scorecard = "\n".join(
        [
            sc_lines[0],
            sc_lines[1],
            "| " + " | ".join(mob_cells) + " |",
            "| " + " | ".join(pc_cells) + " |",
        ]
    )

    dirty_draft = (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "## Headline\n"
        "- Box foryou2 tăng ảo 88.88% trong kỳ (c-0001).\n\n"
        "## Mốc neo tổng quan 60 giây\n\n"
        f"{swapped_scorecard}\n\n"
        "### Phát hiện 1: Tóm tắt biến động chính\n"
        "- Cần đối chiếu số liệu chi tiết trước khi xuất bản.\n\n"
        "## Bảng giao việc tuần\n\n"
        "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
        "| :---: | :--- | :--- | :---: | :---: | :--- |\n"
        "| P0 | Đối chiếu dữ liệu báo cáo | BI / Tracking | `___` | Thứ Ba | Hoàn tất kiểm tra |\n\n"
        "## Câu hỏi cần người trả lời\n"
        "- `[CẦN XÁC NHẬN]` Có thay đổi cấu hình nào trong tuần không?\n\n"
        "## Phụ lục\n"
        "User View/Click cấp box là user-box-days, không phải người dùng độc nhất.\n"
    )

    mcp_out = tmp_path / "mcp_out"
    mcp_res = mcp_server.save_memo(
        markdown=dirty_draft,
        site_id="thanhnien",
        run_id="parity_mcp_run",
        export_docx=True,
        out_dir=str(mcp_out),
        session_id=sid,
    )
    assert mcp_res["status"] == "needs_revision"
    assert mcp_res["memo_md_path"] is None
    assert mcp_res["memo_docx_path"] is None
    assert Path(mcp_res["draft_md_path"]).exists()
    assert not (mcp_out / "parity_mcp_run" / "memo.md").exists()
    assert not (mcp_out / "parity_mcp_run" / "memo.docx").exists()

    # 2. Run exact same dirty draft via AnalystAgentRunner (same snapshot, 0 revisions -> immediate escalation)
    def _finish_immediately(messages, tools, system_prompt):
        user_txt = str(messages[0]["content"])
        payload = json.loads(user_txt[user_txt.find("{") :])
        aids = [a["anomaly_id"] for a in payload.get("anomalies_queue", [])]
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Test parity.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "dismissed", "notes": "test"}
                            for aid in aids
                        ],
                    },
                )
            ],
        )

    mock_llm = MockLLMClient(
        [
            _finish_immediately,
            LLMResponse(content=dirty_draft),
        ]
    )
    runner_out = tmp_path / "runner_out"
    runner = AnalystAgentRunner(mock_llm, store_root=store_root)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=w1_from,
        a_to=w1_to,
        b_from=w2_from,
        b_to=w2_to,
        run_id="parity_runner_run",
        out_dir=runner_out,
        max_revisions=0,
        export_docx=True,
    )
    assert outcome.status == "needs_human_review"
    assert outcome.exit_code == 2
    assert outcome.memo_md_path is None
    assert outcome.memo_docx_path is None
    assert len(outcome.draft_paths) == 1
    assert Path(outcome.draft_paths[0]).exists()
    assert not (runner_out / "parity_runner_run" / "memo.md").exists()
    assert not (runner_out / "parity_runner_run" / "memo.docx").exists()

    # 3. Verify identical verify_numbers & style_warnings results across both entrypoints
    runner_audit = runner_out / "parity_runner_run" / "audit"
    runner_num_check = json.loads((runner_audit / "memo_numbers_check.json").read_text(encoding="utf-8"))
    runner_style_check = json.loads((runner_audit / "memo_style_check.json").read_text(encoding="utf-8"))

    assert mcp_res["verify_numbers"] == runner_num_check
    assert mcp_res["style_warnings"] == runner_style_check["warnings"]
    assert mcp_res["verify_numbers"]["ok"] is False
    assert [u["token"] for u in mcp_res["verify_numbers"]["unmatched"]] == ["88.88%"]
    assert len(mcp_res["verify_numbers"]["semantic_mismatches"]) >= 2
    assert {w["rule"] for w in mcp_res["style_warnings"]} == {"raw_box_id", "raw_call_id"}
