"""Phase 1 Hardening acceptance tests: Session isolation, Hard Gate save_memo,
anti-reward-hacking calc + threshold whitelist, semantic table row check, and multi-site de-hardcoding."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from report_agent import mcp_server
from report_agent.data.local_provider import load_site_config
from report_agent.memo import verify_numbers, verify_table_rows
from report_agent.render.memo_docx import render_memo_docx
from report_agent.session import SessionManager
from report_agent.toolkit import (
    ToolLedger,
    ToolResult,
    calc,
    compare_periods,
    decompose_change,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_STORE_ROOT = ROOT / "data" / "store"
THANHNIEN_CFG_PATH = ROOT / "knowledge" / "sites" / "thanhnien.yaml"


# ---------------------------------------------------------------------------
# 1. Session State Isolation & TTL Expiration
# ---------------------------------------------------------------------------


def test_phase1_session_isolation_and_ttl_cleanup(tmp_path: Path):
    # Part A: Concurrent/interleaved MCP sessions with reset_ledger=True do not clobber each other
    mcp_server.get_schema(site_id="thanhnien", reset_ledger=True, session_id="client-a")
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
    chart_a = mcp_server.plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec_a["call_id"],
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Mobile giảm 1,606 click/ngày (-5.60%) trong kỳ kiểm định",
        out_dir=str(tmp_path / "client_a_out"),
        session_id="client-a",
    )
    assert chart_a["status"] == "ok", chart_a
    chart_a_name = Path(chart_a["data"]["chart_path"]).name

    # Client B starts and calls reset_ledger=True -> must NOT wipe Client A's ledger or chart_paths
    mcp_server.get_schema(site_id="thanhnien", reset_ledger=True, session_id="client-b")
    state_a = mcp_server.get_session_state("client-a")
    state_b = mcp_server.get_session_state("client-b")
    assert state_a.ledger.get_entry(dec_a["call_id"]) is not None
    assert chart_a_name in state_a.chart_paths
    assert state_b.ledger.get_entry(dec_a["call_id"]) is None
    assert chart_a_name not in state_b.chart_paths

    # Part B: SessionManager TTL automatically evicts expired sessions on access
    now_box = [1000.0]
    mgr = SessionManager(ttl_seconds=7200, clock=lambda: now_box[0])
    s_old = mgr.get_or_create("old-session")
    s_old.plan_state["step"] = "investigate"

    now_box[0] = 5000.0
    s_fresh = mgr.get_or_create("fresh-session")
    s_fresh.plan_state["step"] = "synthesize"
    assert mgr.active_session_ids() == ["fresh-session", "old-session"]

    # Advance past old-session's 7200s TTL (1000 + 7200 = 8200), while fresh-session (5000 + 7200 = 12200) is still valid
    now_box[0] = 9000.0
    removed = mgr.cleanup_expired()
    assert removed == 1
    assert mgr.active_session_ids() == ["fresh-session"]
    assert mgr.get("old-session") is None
    assert mgr.get("fresh-session") is s_fresh


# ---------------------------------------------------------------------------
# 2. Hard Gate save_memo (draft_v1..v3, needs_human_review, force_export, verified)
# ---------------------------------------------------------------------------


def test_phase1_save_memo_hard_gate_and_escalation(tmp_path: Path):
    sid = "phase1-hard-gate"
    mcp_server.get_schema(site_id="thanhnien", reset_ledger=True, session_id=sid)
    dec = mcp_server.decompose_change(
        site_id="thanhnien",
        a_from="2026-11-02",
        a_to="2026-11-08",
        b_from="2026-11-09",
        b_to="2026-11-15",
        device="mob",
        session_id=sid,
    )
    assert dec["status"] == "ok"

    run_id = "gate_run_test"
    run_dir = tmp_path / run_id

    # Attempt 1: Fabricated number -> needs_revision, draft_v1.md only, NO memo.md / memo.docx
    res1 = mcp_server.save_memo(
        markdown="# Weekly Memo\n- Click tăng ảo 88.88%.\n",
        site_id="thanhnien",
        run_id=run_id,
        export_docx=True,
        out_dir=str(tmp_path),
        session_id=sid,
    )
    assert res1["status"] == "needs_revision"
    assert res1["attempt"] == 1
    assert res1["max_attempts"] == 2
    assert res1["needs_revision"] is True
    assert res1["memo_md_path"] is None
    assert res1["memo_docx_path"] is None
    assert Path(res1["draft_md_path"]) == run_dir / "audit" / "draft_v1.md"
    assert Path(res1["draft_md_path"]).exists()
    assert not (run_dir / "memo.md").exists()
    assert not (run_dir / "memo.docx").exists()
    assert "88.88%" in res1["revision_hint"]

    # Attempt 2: Valid number, but lint_executive violation (raw box_id foryou2) -> still blocked
    res2 = mcp_server.save_memo(
        markdown="# Weekly Memo\n- Box foryou2 trên Mobile giảm 1,606 click/ngày (-5.60%).\n",
        site_id="thanhnien",
        run_id=run_id,
        export_docx=True,
        out_dir=str(tmp_path),
        session_id=sid,
    )
    assert res2["status"] == "needs_revision"
    assert res2["attempt"] == 2
    assert res2["needs_revision"] is False
    assert res2["needs_style_polish"] is True
    assert res2["memo_md_path"] is None
    assert res2["memo_docx_path"] is None
    assert Path(res2["draft_md_path"]) == run_dir / "audit" / "draft_v2.md"
    assert Path(res2["draft_md_path"]).exists()
    assert not (run_dir / "memo.md").exists()
    assert not (run_dir / "memo.docx").exists()

    # Attempt 3 (> max_attempts=2): Escalates to needs_human_review, still NO memo.md / memo.docx
    res3 = mcp_server.save_memo(
        markdown="# Weekly Memo\n- Vẫn còn số bịa 99.99%.\n",
        site_id="thanhnien",
        run_id=run_id,
        export_docx=True,
        out_dir=str(tmp_path),
        session_id=sid,
    )
    assert res3["status"] == "needs_human_review"
    assert res3["attempt"] == 3
    assert res3["memo_md_path"] is None
    assert res3["memo_docx_path"] is None
    assert Path(res3["draft_md_path"]) == run_dir / "audit" / "draft_v3.md"
    assert not (run_dir / "memo.md").exists()
    assert not (run_dir / "memo.docx").exists()

    # Force export on dirty draft -> exports with UNVERIFIED_DRAFT flag
    res_force = mcp_server.save_memo(
        markdown="# Weekly Memo\n- Bản nháp ép xuất có số bịa 99.99%.\n",
        site_id="thanhnien",
        run_id="gate_force_run",
        export_docx=True,
        out_dir=str(tmp_path),
        force_export=True,
        session_id=sid,
    )
    assert res_force["status"] == "ok"
    assert res_force["export_quality_flag"] == "UNVERIFIED_DRAFT"
    assert Path(res_force["memo_md_path"]).exists()
    assert Path(res_force["memo_docx_path"]).exists()
    pub_force = json.loads(Path(res_force["publication_status_path"]).read_text(encoding="utf-8"))
    assert pub_force["status"] == "UNVERIFIED_DRAFT"

    # Clean memo -> passes Hard Gate, creates memo.md & memo.docx with VERIFIED status
    res_clean = mcp_server.save_memo(
        markdown="# Weekly Memo\n- Tổng click Mobile giảm 1,606 click/ngày (-5.60%) trong kỳ.\n",
        site_id="thanhnien",
        run_id=run_id,
        export_docx=True,
        out_dir=str(tmp_path),
        session_id=sid,
    )
    assert res_clean["status"] == "ok"
    assert res_clean["export_quality_flag"] == "VERIFIED"
    assert Path(res_clean["memo_md_path"]).exists()
    assert Path(res_clean["memo_docx_path"]).exists()
    pub_clean = json.loads(Path(res_clean["publication_status_path"]).read_text(encoding="utf-8"))
    assert pub_clean["status"] == "VERIFIED"


# ---------------------------------------------------------------------------
# 3. Anti-Reward-Hacking in calc() & Threshold Whitelist in verify_numbers()
# ---------------------------------------------------------------------------


def test_phase1_calc_anti_reward_hacking_and_threshold_whitelist():
    site_cfg = load_site_config(THANHNIEN_CFG_PATH)
    ledger = ToolLedger(session_id="phase1-calc-guard")

    seed = ToolResult(
        status="ok",
        call_id=ledger.next_call_id(),
        tool="compare_periods",
        params={"site_id": "thanhnien"},
        data={"clicks_per_day": 344.86, "exit_view_pct": 14.20},
        row_count=1,
    )
    ledger.record(seed)

    # Reward-hacking attempts must still return status="ok" (no AST breakage)
    # but be tagged origin="constant_only" and rejected by verify_numbers()
    c_const = calc("round(10.0, 2)", ledger=ledger)
    assert c_const.status == "ok"
    assert c_const.data["origin"] == "constant_only"

    c_div_const = calc("round(350 / 7)", inputs=[seed.call_id], ledger=ledger)
    assert c_div_const.status == "ok"
    assert c_div_const.data["origin"] == "constant_only"

    c_self_cancel = calc("round(344.86 / 344.86, 2)", inputs=[seed.call_id], ledger=ledger)
    assert c_self_cancel.status == "ok"
    assert c_self_cancel.data["origin"] == "constant_only"

    c_zero_trick = calc("344.86 - 344.86 + 77.77", inputs=[seed.call_id], ledger=ledger)
    assert c_zero_trick.status == "ok"
    assert c_zero_trick.data["origin"] == "constant_only"

    # Chaining from a constant_only calc must also stay constant_only
    c_chained = calc("77.77 + 1", inputs=[c_zero_trick.call_id], ledger=ledger)
    assert c_chained.status == "ok"
    assert c_chained.data["origin"] == "constant_only"

    # None of those injected numbers (77.77, 78.77, 1.00) can pass verify_numbers!
    rep_hack = verify_numbers(
        "Thử bơm số 77.77% và 78.77 và 1.00%.",
        ledger,
        site_cfg=site_cfg,
    )
    assert rep_hack["ok"] is False
    unmatched_tokens = [u["token"] for u in rep_hack["unmatched"]]
    assert "77.77%" in unmatched_tokens
    assert "78.77" in unmatched_tokens

    # Genuine data-backed derivation passes with origin="derived_from_ledger"
    c_real = calc("round(100 - 14.20, 2)", inputs=[seed.call_id], ledger=ledger)
    assert c_real.status == "ok"
    assert c_real.data["origin"] == "derived_from_ledger"
    assert c_real.data["result"] == 85.8

    # Static thresholds from site_cfg.thresholds pass WITHOUT any calc() call
    memo_thresholds = (
        "Ngưỡng tham chiếu: tối thiểu 50 click/ngày (350 click/tuần), "
        "CTR ≥ 2.00%, CTP ≥ 10.00%, độ sâu đọc cần ít nhất 30 click, "
        "tỷ lệ tiếp tục cuộn đạt 85.80%."
    )
    rep_ok = verify_numbers(memo_thresholds, ledger, site_cfg=site_cfg)
    assert rep_ok["ok"] is True, rep_ok
    assert rep_ok["unmatched"] == []


# ---------------------------------------------------------------------------
# 4. Semantic Table Cross-Check (verify_table_rows)
# ---------------------------------------------------------------------------


def test_phase1_verify_table_rows_catches_box_and_device_swaps():
    site_cfg = load_site_config(THANHNIEN_CFG_PATH)
    ledger = ToolLedger(session_id="phase1-semantic-table")

    cmp_res = compare_periods(
        "thanhnien",
        "2026-11-02",
        "2026-11-08",
        "2026-11-09",
        "2026-11-15",
        group_by="box",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
        site_config_path=THANHNIEN_CFG_PATH,
    )
    assert cmp_res.status == "ok"
    dec_mob = decompose_change(
        "thanhnien",
        "2026-11-02",
        "2026-11-08",
        "2026-11-09",
        "2026-11-15",
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
        site_config_path=THANHNIEN_CFG_PATH,
    )
    assert dec_mob.status == "ok"

    rows_mob = {r["box_id"]: r for r in cmp_res.data["rows"] if r["device"] == "mob"}
    rows_pc = {r["box_id"]: r for r in cmp_res.data["rows"] if r["device"] == "pc"}
    mob_contrib = {m["box_id"]: m["contrib_pp"] for m in dec_mob.data["movers"]}

    btv_m = rows_mob["related_btv"]
    alg_m = rows_mob["related_alg"]
    fy2_m = rows_mob["foryou2"]
    fy2_p = rows_pc["foryou2"]

    # 4a. Valid Mobile KPI table passes both bag-of-numbers and semantic table check
    good_table = (
        "### Phụ lục A — Mobile Web\n\n"
        "| Box | Click/ngày | CTR (%) | CTP (%) | Đóng góp (pp) |\n"
        "| :--- | ---: | ---: | ---: | ---: |\n"
        f"| Tin liên quan (BTV) | {btv_m['combined']['clicks_per_day']:,.0f} | {btv_m['ctr_pct']:.2f}% | {btv_m['ctp_pct']:.2f}% | {mob_contrib['related_btv']:+.2f}pp |\n"
        f"| Tin liên quan (ALG) | {alg_m['combined']['clicks_per_day']:,.0f} | {alg_m['ctr_pct']:.2f}% | {alg_m['ctp_pct']:.2f}% | {mob_contrib['related_alg']:+.2f}pp |\n"
        f"| Dành cho bạn - bot | {fy2_m['combined']['clicks_per_day']:,.0f} | {fy2_m['ctr_pct']:.2f}% | {fy2_m['ctp_pct']:.2f}% | {mob_contrib['foryou2']:+.2f}pp |\n"
    )
    assert verify_table_rows(good_table, ledger, site_cfg=site_cfg) == []
    rep_good = verify_numbers(good_table, ledger, site_cfg=site_cfg)
    assert rep_good["ok"] is True, rep_good

    # 4b. Swap CTR between Tin liên quan (BTV) and Tin liên quan (ALG) — BOTH numbers exist in ToolLedger!
    swapped_boxes_table = (
        "### Phụ lục A — Mobile Web\n\n"
        "| Box | Click/ngày | CTR (%) | CTP (%) |\n"
        "| :--- | ---: | ---: | ---: |\n"
        f"| Tin liên quan (BTV) | {btv_m['combined']['clicks_per_day']:,.0f} | {alg_m['ctr_pct']:.2f}% | {btv_m['ctp_pct']:.2f}% |\n"
        f"| Tin liên quan (ALG) | {alg_m['combined']['clicks_per_day']:,.0f} | {btv_m['ctr_pct']:.2f}% | {alg_m['ctp_pct']:.2f}% |\n"
    )
    rep_swap_box = verify_numbers(swapped_boxes_table, ledger, site_cfg=site_cfg)
    assert rep_swap_box["unmatched"] == []  # All numbers exist in bag-of-numbers...
    assert rep_swap_box["ok"] is False  # ...yet semantic check catches the swap!
    assert len(rep_swap_box["semantic_mismatches"]) == 2
    assert {m["box_id"] for m in rep_swap_box["semantic_mismatches"]} == {"related_btv", "related_alg"}

    # 4c. Copy PC foryou2 Click/ngày into Mobile table — number exists in ToolLedger under PC!
    swapped_device_table = (
        "### Phụ lục A — Mobile Web\n\n"
        "| Box | Click/ngày | CTR (%) |\n"
        "| :--- | ---: | ---: |\n"
        f"| Dành cho bạn - bot | {fy2_p['combined']['clicks_per_day']:,.0f} | {fy2_m['ctr_pct']:.2f}% |\n"
    )
    rep_swap_dev = verify_numbers(swapped_device_table, ledger, site_cfg=site_cfg)
    assert rep_swap_dev["unmatched"] == []
    assert rep_swap_dev["ok"] is False
    assert len(rep_swap_dev["semantic_mismatches"]) == 1
    assert rep_swap_dev["semantic_mismatches"][0]["device"] == "mob"
    assert rep_swap_dev["semantic_mismatches"][0]["box_id"] == "foryou2"
    assert rep_swap_dev["semantic_mismatches"][0]["metric"] == "clicks_per_day"


# ---------------------------------------------------------------------------
# 5. Multi-Site De-Hardcoding (.docx footer, playbook, dynamic prompt)
# ---------------------------------------------------------------------------


def test_phase1_multi_site_dehardcoding_docx_footer_and_playbook(tmp_path: Path):
    memo_md = (
        "# Weekly Analyst Memo — Báo Điện Tử Demo\n\n"
        "## Headline\n"
        "- `[SỐ LIỆU]` Tổng click toàn trang tăng 4.20% trong tuần.\n\n"
        "## Phụ lục\n\n"
        "| Box | View/ngày | Tỷ trọng View (%) | Click/ngày | Click WoW | CTR (%) | CTP (%) | CTP WoW | Exit View (%) | Đóng góp (pp) | Độ bền |\n"
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |\n"
        "| Box Demo 1 | 100,000 | 50.00% | 2,500 | +4.20% | 2.50% | 12.00% | +1.10% | 15.00% | +4.20pp | Bền (tăng 6/7) |\n"
    )

    # Custom site_display_name -> footer on BOTH Portrait & Landscape sections uses custom site name
    demo_docx = render_memo_docx(
        memo_md,
        tmp_path / "demo.docx",
        base_dir=tmp_path,
        site_display_name="Báo Điện Tử Demo",
    )
    doc = Document(str(demo_docx))
    assert len(doc.sections) == 2
    for sec in doc.sections:
        footer_xml = sec.footer._element.xml
        assert "Báo cáo nội bộ · Báo Điện Tử Demo" in footer_xml
        assert "Báo Thanh Niên" not in footer_xml
        assert "Thanh Niên" not in footer_xml
        header_xml = sec.header._element.xml
        assert "Thanh Niên" not in header_xml

    # Default (no site_display_name) -> neutral generic footer, no "Báo Thanh Niên"
    default_docx = render_memo_docx(
        "# Weekly Analyst Memo\n\nNội dung ngắn.\n",
        tmp_path / "default.docx",
        base_dir=tmp_path,
    )
    doc_default = Document(str(default_docx))
    default_footer_xml = doc_default.sections[0].footer._element.xml
    assert "Báo cáo phân tích nội bộ · Weekly Analyst Memo" in default_footer_xml
    assert "Báo Thanh Niên" not in default_footer_xml

    # Playbook no longer hardcodes Thanh Niên-specific box IDs or banner counts
    pb_text = (ROOT / "knowledge" / "analyst_playbook.md").read_text(encoding="utf-8")
    for site_specific in ("foryou1", "foryou2", "boxcate_1_13", "Cụm 13 box chuyên mục", "3 banner"):
        assert site_specific not in pb_text

    # weekly_analyst_memo dynamically renders box mapping table from site_cfg.registry.boxes
    prompt_txt = mcp_server.weekly_analyst_memo(site_id="thanhnien")
    assert "Bảng ánh xạ tên box cho `Báo Thanh Niên`" in prompt_txt
    assert "`foryou2`" in prompt_txt
    assert "Dành cho bạn - bot" in prompt_txt
