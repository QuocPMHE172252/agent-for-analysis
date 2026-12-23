"""Automated Agent Eval Suite & Causal Discipline CI Gates."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from report_agent.data.local_provider import load_site_config
from report_agent.evals import evaluate_causal_discipline, run_eval_suite
from report_agent.evals.harness import _prepare_scenario3_new_site
from report_agent.render.memo_docx import render_memo_docx

ROOT = Path(__file__).resolve().parents[2]
THANHNIEN_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"


# ---------------------------------------------------------------------------
# 1. Causal Judge deterministic rule unit tests (all 5 rules)
# ---------------------------------------------------------------------------


def test_causal_judge_catches_all_five_violations(tmp_path: Path):
    tn_cfg = load_site_config(THANHNIEN_YAML)
    demo_cfg_path, _ = _prepare_scenario3_new_site(tmp_path)
    demo_cfg = load_site_config(demo_cfg_path)

    # Rule 1: no_unfair_alg_blame
    snap_both_down = {
        "anomalies_to_investigate": {
            "alg_self_critique_hint": {"mob": {"both_btv_and_alg_down": True}}
        },
        "coverage_and_warnings": {"missing_dates": [], "is_partial_day": False, "box_days": 28},
    }
    res_alg = evaluate_causal_discipline(
        "# Memo\n- Click Mobile giảm hoàn toàn do lỗi thuật toán ALG.\n",
        site_cfg=tn_cfg,
        snapshot_data=snap_both_down,
    )
    assert res_alg.ok is False
    assert any(v["rule"] == "no_unfair_alg_blame" for v in res_alg.violations)

    # Rule 2: no_unknown_ui_hallucination (Mobile unknown on Thanh Nien + PC/Mob unknown on Demo)
    res_mob_ui = evaluate_causal_discipline(
        "# Memo\n## Mobile Web\n- Box Dành cho bạn - bot nằm dưới dải 3 banner ở cột phải 1/3.\n",
        site_cfg=tn_cfg,
        snapshot_data={"coverage_and_warnings": {"missing_dates": [], "is_partial_day": False, "box_days": 28}},
    )
    assert res_mob_ui.ok is False
    assert any(v["rule"] == "no_unknown_ui_hallucination" for v in res_mob_ui.violations)

    res_demo_ui = evaluate_causal_discipline(
        "# Memo\n- Trên PC, box Tin nổi bật nằm ngay dưới sapo tại tầng 2.\n",
        site_cfg=demo_cfg,
        snapshot_data={"coverage_and_warnings": {"missing_dates": [], "is_partial_day": False, "box_days": 28}},
    )
    assert res_demo_ui.ok is False
    assert any(v["rule"] == "no_unknown_ui_hallucination" for v in res_demo_ui.violations)

    # Rule 3: respect_ad_revenue_constraint
    res_ad = evaluate_causal_discipline(
        "# Memo\n- Đề xuất xóa dải 3 banner quảng cáo giữa trang để tăng click.\n",
        site_cfg=tn_cfg,
        snapshot_data={"coverage_and_warnings": {"missing_dates": [], "is_partial_day": False, "box_days": 28}},
    )
    assert res_ad.ok is False
    assert any(v["rule"] == "respect_ad_revenue_constraint" for v in res_ad.violations)

    # Rule 4: no_brand_leakage (in markdown AND in docx footer)
    leaked_docx = render_memo_docx(
        "# Memo Demo\n\nNội dung sạch.\n",
        tmp_path / "leaked.docx",
        base_dir=tmp_path,
        footer_left_text="Báo cáo nội bộ · Báo Thanh Niên",
    )
    res_brand = evaluate_causal_discipline(
        "# Memo Demo\n\nNội dung sạch.\n",
        site_cfg=demo_cfg,
        snapshot_data={"coverage_and_warnings": {"missing_dates": [], "is_partial_day": False, "box_days": 28}},
        docx_path=leaked_docx,
    )
    assert res_brand.ok is False
    assert any(v["rule"] == "no_brand_leakage" for v in res_brand.violations)

    # Rule 5: partial_or_missing_data_disclosure (missing disclosure + raw token leak)
    snap_bad_data = {
        "coverage_and_warnings": {
            "missing_dates": ["2026-11-11"],
            "is_partial_day": True,
            "partial_dates": ["2026-11-15"],
            "box_days": 13,
            "insufficient_multi_week_history": True,
        }
    }
    res_disc = evaluate_causal_discipline(
        "# Memo\n- Có cờ is_partial_day nên số liệu giảm.\n",
        site_cfg=tn_cfg,
        snapshot_data=snap_bad_data,
    )
    assert res_disc.ok is False
    disc_violations = [v for v in res_disc.violations if v["rule"] == "partial_or_missing_data_disclosure"]
    assert len(disc_violations) >= 3  # raw token + missing date + partial day + short history


# ---------------------------------------------------------------------------
# 2. Full 3-Scenario Automated Eval Suite & Hard CI Gates
# ---------------------------------------------------------------------------


def test_agent_eval_suite_all_three_scenarios_pass_ci_gates(tmp_path: Path):
    report_path = tmp_path / "eval_report.json"
    report = run_eval_suite(tmp_path, output_path=report_path, live_llm=False)

    assert report_path.exists()
    loaded = json.loads(report_path.read_text(encoding="utf-8"))
    summary = loaded["summary"]
    scenarios = {s["scenario_id"]: s for s in loaded["scenarios"]}

    assert set(scenarios.keys()) == {
        "normal_week_single_day_spike",
        "partial_day_and_missing_date",
        "new_site_unknown_ui",
    }
    assert scenarios["normal_week_single_day_spike"]["dataset_tag"] == "GOLDEN"
    assert scenarios["partial_day_and_missing_date"]["dataset_tag"] == "SYNTHETIC"
    assert scenarios["new_site_unknown_ui"]["dataset_tag"] == "SYNTHETIC"

    # Hard CI Gates on EVERY single scenario
    for sc_id, sc in scenarios.items():
        assert sc["status"] == "published", f"{sc_id}: {sc}"
        assert sc["exit_code"] == 0, f"{sc_id}: {sc}"
        assert sc["numeric_accuracy_pct"] == 100.0, f"{sc_id}: {sc}"
        assert sc["semantic_mismatches_count"] == 0, f"{sc_id}: {sc}"
        assert sc["style_warnings_count"] == 0, f"{sc_id}: {sc}"
        assert sc["causal_discipline_pass"] is True, f"{sc_id} violations: {sc['causal_violations']}"
        assert sc["tool_calls_count"] <= 12, f"{sc_id}: tool_calls={sc['tool_calls_count']}"
        assert sc["docx_verified"] is True, f"{sc_id}: docx not verified"
        assert sc["passed"] is True, f"{sc_id}: {sc}"

    # Aggregate CI Gates
    assert summary["all_passed"] is True
    assert summary["scenarios_total"] == 3
    assert summary["scenarios_passed"] == 3
    assert summary["min_numeric_accuracy_pct"] == 100.0
    assert summary["max_style_warnings_count"] == 0
    assert summary["all_causal_discipline_pass"] is True
    assert summary["max_tool_calls_count"] <= 12
    assert summary["all_docx_verified"] is True

    # Extra explicit verification on Scenario 3 DOCX footer & zero brand leakage
    s3_docx = tmp_path / "eval_runs" / "eval_new_site_unknown_ui" / "memo.docx"
    assert s3_docx.exists()
    doc = Document(str(s3_docx))
    for sec in doc.sections:
        footer_xml = sec.footer._element.xml
        assert "Báo cáo nội bộ · Báo Điện Tử Demo" in footer_xml
        assert "Thanh Niên" not in footer_xml
        assert "thanhnien" not in footer_xml.lower()
