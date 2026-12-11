"""Day 2 tests: formatting, golden baseline (against .ipynb), partition/reconciliation, and 2-tier classification."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from report_agent.analytics.engine import (
    classify_box,
    compute_box_kpi_rows,
    extract_user_click_audit,
    run_analytics_part1,
)
from report_agent.data.local_provider import LocalDataProvider, load_site_config
from report_agent.formatting import (
    compute_direction,
    format_abs_pct,
    format_abs_pp,
    format_decimal,
    format_duration_sec,
    format_int,
    format_pct,
    format_ratio_x,
    format_signed_pct,
    format_signed_pp,
    pct_change,
    round_half_even,
    safe_div,
    to_py_float,
    to_py_int,
)
from report_agent.schemas import RatingOverride, to_strict_json

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"


@pytest.fixture(scope="module")
def site_cfg():
    return load_site_config(SITE_YAML)


@pytest.fixture(scope="module")
def golden_dataset(site_cfg):
    return LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(latest=True)


@pytest.fixture(scope="module")
def golden_bundle(golden_dataset, site_cfg):
    return run_analytics_part1(golden_dataset, site_cfg)


def _find_kpi_row(bundle, device: str, box_id: str):
    return next(r for r in bundle.kpi_rows if r.device == device and r.box_id == box_id)


# ---------------------------------------------------------------------------
# 1. Formatting & Numeric Safety Tests
# ---------------------------------------------------------------------------


def test_formatting_half_even_signs_and_numpy_guards():
    # Python half-even rounding
    assert round_half_even(2.5, 0) == 2
    assert round_half_even(3.5, 0) == 4
    assert round_half_even(-0.0001, 2) == 0.0

    # Integer & decimal formatting
    assert format_int(407201.8571) == "407,202"
    assert format_int(None) == "n/m"
    assert format_decimal(2.775976, 2) == "2.78"
    assert format_decimal(None) == "n/m"
    assert format_duration_sec(139.8571) == "139.9s"
    assert format_duration_sec(None) == "n/a"

    # Signed (tables/charts) vs unsigned (prose after tăng/giảm)
    assert format_pct(13.427639) == "13.43%"
    assert format_signed_pct(3.7658) == "+3.77%"
    assert format_signed_pct(-5.5952) == "-5.60%"
    assert format_signed_pct(-0.0004) == "0.00%"
    assert format_abs_pct(-5.5952) == "5.60%"
    assert format_abs_pct(3.7658) == "3.77%"
    assert format_signed_pp(-1.531) == "-1.53pp"
    assert format_signed_pp(1.651) == "+1.65pp"
    assert format_abs_pp(-1.531) == "1.53pp"
    assert format_ratio_x(0.084) == "0.08x"
    assert format_ratio_x(None) == "n/a"

    # Native Python coercion & NaN/Inf rejection
    py_f = to_py_float(np.float64(12.5))
    assert type(py_f) is float and py_f == 12.5
    py_i = to_py_int(np.int64(7))
    assert type(py_i) is int and py_i == 7
    assert safe_div(10.0, 0.0) is None
    assert pct_change(0.0, 5.0) is None
    assert compute_direction(0.0) == "flat"
    assert compute_direction(-1.28) == "down"

    with pytest.raises(ValueError):
        to_py_float(float("nan"))
    with pytest.raises(ValueError):
        to_py_float(np.nan)
    with pytest.raises(ValueError):
        to_py_float(float("inf"))


# ---------------------------------------------------------------------------
# 2. Golden Baseline Tests (Matched to .ipynb Output + 4 Intentional Diffs)
# ---------------------------------------------------------------------------


def test_golden_traffic_detail_chart3_and_clean_alg_baseline(golden_bundle):
    # Traffic baseline (PC flat, Mob down)
    tr_pc = next(r for r in golden_bundle.traffic_summary if r.device == "pc")
    tr_mob = next(r for r in golden_bundle.traffic_summary if r.device == "mob")

    assert golden_bundle.baseline_state == {"pc": "flat", "mob": "down"}
    assert tr_pc.pv_per_day_w1 == pytest.approx(407201.8571, abs=1e-4)
    assert tr_pc.pv_per_day_w2 == pytest.approx(407472.1429, abs=1e-4)
    assert format_int(tr_pc.pv_per_day_w1) == "407,202"
    assert format_int(tr_pc.pv_per_day_w2) == "407,472"
    assert format_signed_pct(tr_pc.pv_wow_pct) == "+0.07%"
    assert format_signed_pct(tr_pc.user_wow_pct) == "-1.30%"
    assert format_duration_sec(tr_pc.duration_w1_sec) == "139.9s"
    assert format_duration_sec(tr_pc.duration_w2_sec) == "138.4s"

    assert format_int(tr_mob.pv_per_day_w1) == "1,011,719"
    assert format_int(tr_mob.pv_per_day_w2) == "985,481"
    assert format_signed_pct(tr_mob.pv_wow_pct) == "-2.59%"
    assert format_signed_pct(tr_mob.user_wow_pct) == "-2.20%"
    assert format_duration_sec(tr_mob.duration_w1_sec) == "73.4s"
    assert format_duration_sec(tr_mob.duration_w2_sec) == "72.7s"

    # Detail overview: Mobile View WoW is -1.28% (-1.2841%), NOT -1.29% from the sample PDF
    det_pc = next(r for r in golden_bundle.detail_overview if r.device == "pc")
    det_mob = next(r for r in golden_bundle.detail_overview if r.device == "mob")

    assert format_signed_pct(det_pc.view_wow_pct) == "+1.22%"
    assert format_int(det_pc.click_per_day_w1) == "14,795"
    assert format_int(det_pc.click_per_day_w2) == "15,352"
    assert format_signed_pct(det_pc.click_wow_pct) == "+3.77%"
    assert format_pct(det_pc.ctr_w1_pct) == "1.58%"
    assert format_pct(det_pc.ctr_w2_pct) == "1.62%"
    assert format_signed_pct(det_pc.ctr_wow_pct) == "+2.51%"

    assert det_mob.view_wow_pct == pytest.approx(-1.2841, abs=1e-4)
    assert format_signed_pct(det_mob.view_wow_pct) == "-1.28%"
    assert format_int(det_mob.click_per_day_w1) == "28,706"
    assert format_int(det_mob.click_per_day_w2) == "27,100"
    assert format_signed_pct(det_mob.click_wow_pct) == "-5.60%"
    assert format_pct(det_mob.ctr_w1_pct) == "1.24%"
    assert format_pct(det_mob.ctr_w2_pct) == "1.19%"
    assert format_signed_pct(det_mob.ctr_wow_pct) == "-4.37%"

    # Chart 3 (cols_4 denominator, Other_Site excluded)
    mob_c3 = {r.chart3_group: r for r in golden_bundle.internal_share if r.device == "mob"}
    pc_c3 = {r.chart3_group: r for r in golden_bundle.internal_share if r.device == "pc"}

    assert sum(r.click_share_pct for r in mob_c3.values()) == pytest.approx(100.0, abs=1e-4)
    assert sum(r.click_share_pct for r in pc_c3.values()) == pytest.approx(100.0, abs=1e-4)
    assert "Other_Site" not in mob_c3 and "Other_Site" not in pc_c3

    assert format_pct(mob_c3["Home"].click_share_pct) == "59.21%"
    assert format_pct(mob_c3["Box rec ở Detail"].click_share_pct) == "32.47%"
    assert mob_c3["Box rec ở Detail"].total_click_14d == pytest.approx(384746.0, abs=1e-4)
    assert format_int(mob_c3["Box rec ở Detail"].click_per_day) == "27,482"
    assert format_pct(mob_c3["Category"].click_share_pct) == "7.82%"
    assert format_pct(mob_c3["Box phụ ở Detail (boxcate & dòng sự kiện)"].click_share_pct) == "0.50%"
    assert mob_c3["Box phụ ở Detail (boxcate & dòng sự kiện)"].total_click_14d == pytest.approx(5891.0, abs=1e-4)

    assert format_pct(pc_c3["Home"].click_share_pct) == "60.59%"
    assert format_pct(pc_c3["Box rec ở Detail"].click_share_pct) == "25.14%"
    assert pc_c3["Box rec ở Detail"].total_click_14d == pytest.approx(208021.0, abs=1e-4)
    assert format_int(pc_c3["Box rec ở Detail"].click_per_day) == "14,859"
    assert format_pct(pc_c3["Category"].click_share_pct) == "13.91%"
    assert format_pct(pc_c3["Box phụ ở Detail (boxcate & dòng sự kiện)"].click_share_pct) == "0.36%"
    assert pc_c3["Box phụ ở Detail (boxcate & dòng sự kiện)"].total_click_14d == pytest.approx(3007.0, abs=1e-4)

    # Clean ALG vs Legacy ALG + renamed non-ALG label
    mob_alg = next(r for r in golden_bundle.alg_comparison if r.device == "mob" and r.group_key == "alg")
    mob_non = next(r for r in golden_bundle.alg_comparison if r.device == "mob" and r.group_key == "non_alg")
    pc_alg = next(r for r in golden_bundle.alg_comparison if r.device == "pc" and r.group_key == "alg")

    assert mob_non.group_label == "Phi-thuật toán (Stream + BTV + Khác)"
    assert mob_alg.click_wow_pct == pytest.approx(-5.0316, abs=1e-4)
    assert format_signed_pct(mob_alg.click_wow_pct) == "-5.03%"
    assert mob_alg.click_wow_pct_legacy == pytest.approx(-5.1035, abs=1e-4)
    assert format_signed_pct(mob_alg.click_wow_pct_legacy) == "-5.10%"

    assert pc_alg.ctp_wow_pct == pytest.approx(5.4187, abs=1e-4)
    assert format_signed_pct(pc_alg.ctp_wow_pct) == "+5.42%"
    assert pc_alg.ctp_wow_pct_legacy == pytest.approx(5.3879, abs=1e-4)
    assert format_signed_pct(pc_alg.ctp_wow_pct_legacy) == "+5.39%"

    # Strict JSON output (zero NaN/Inf/NumPy types)
    serialized = to_strict_json(golden_bundle)
    parsed = json.loads(serialized)
    assert parsed["site_id"] == "thanhnien"
    assert parsed["facts"] == [] and parsed["findings"] == []


def test_golden_four_intentional_weighted_exit_depth_diffs_and_min_clicks(
    golden_bundle, golden_dataset, site_cfg
):
    # 1. Mob boxcate_1_13 Depth: 1.46 -> 2.78
    mob_boxcate = _find_kpi_row(golden_bundle, "mob", "boxcate_1_13")
    assert mob_boxcate.click_depth_legacy == pytest.approx(1.4604, abs=1e-4)
    assert format_decimal(mob_boxcate.click_depth_legacy) == "1.46"
    assert mob_boxcate.click_depth == pytest.approx(2.7760, abs=1e-4)
    assert format_decimal(mob_boxcate.click_depth) == "2.78"

    # 2. Mob boxcate_1_13 Exit: 12.11% -> 13.43%
    assert mob_boxcate.exit_view_pct_legacy == pytest.approx(12.1063, abs=1e-4)
    assert format_pct(mob_boxcate.exit_view_pct_legacy) == "12.11%"
    assert mob_boxcate.exit_view_pct == pytest.approx(13.4276, abs=1e-4)
    assert format_pct(mob_boxcate.exit_view_pct) == "13.43%"

    # 3. PC boxcate_1_13 Depth: 5.31 -> 5.62
    pc_boxcate = _find_kpi_row(golden_bundle, "pc", "boxcate_1_13")
    assert pc_boxcate.click_depth_legacy == pytest.approx(5.3056, abs=1e-4)
    assert format_decimal(pc_boxcate.click_depth_legacy) == "5.31"
    assert pc_boxcate.click_depth == pytest.approx(5.6168, abs=1e-4)
    assert format_decimal(pc_boxcate.click_depth) == "5.62"

    # 4. Mob dongsukien Exit: 43.86% -> 45.11%
    mob_dsk = _find_kpi_row(golden_bundle, "mob", "dongsukien")
    assert mob_dsk.exit_view_pct_legacy == pytest.approx(43.8571, abs=1e-4)
    assert format_pct(mob_dsk.exit_view_pct_legacy) == "43.86%"
    assert mob_dsk.exit_view_pct == pytest.approx(45.1097, abs=1e-4)
    assert format_pct(mob_dsk.exit_view_pct) == "45.11%"

    # Also verify key box metrics (PC boxcate waste view + Mob BTV -1.53pp)
    assert pc_boxcate.view_share_pct == pytest.approx(6.7829, abs=1e-4)
    assert pc_boxcate.efficiency_ratio == pytest.approx(0.0844, abs=1e-4)
    assert format_ratio_x(pc_boxcate.efficiency_ratio) == "0.08x"
    mob_btv = _find_kpi_row(golden_bundle, "mob", "related_btv")
    assert format_signed_pp(mob_btv.contrib_pp) == "-1.53pp"

    # Depth returns None ("n/m") when 14d Total Click < min_clicks_for_depth (30)
    small_box_df = golden_dataset.box_df.copy()
    mask_mob_boxcate = (small_box_df["Type"] == "mob") & (small_box_df["table_bucket"] == "boxcate_1_13")
    small_box_df.loc[mask_mob_boxcate, "Total Click"] = 0.0
    first_five = small_box_df.index[mask_mob_boxcate][:5]
    small_box_df.loc[first_five, "Total Click"] = 1.0  # 14d total = 5 < 30
    small_rows, _ = compute_box_kpi_rows(small_box_df, site_cfg)
    small_mob_boxcate = next(r for r in small_rows if r.device == "mob" and r.box_id == "boxcate_1_13")
    assert small_mob_boxcate.total_click_14d < site_cfg.thresholds.min_clicks_for_depth
    assert small_mob_boxcate.click_depth is None
    assert format_decimal(small_mob_boxcate.click_depth) == "n/m"
    assert small_mob_boxcate.click_depth_legacy is not None


# ---------------------------------------------------------------------------
# 3. Partition, Independent Reconciliation & User Click Any Rec Audit Tests
# ---------------------------------------------------------------------------


def test_partition_reconciliation_cross_device_visibility_and_user_click_any_rec(
    golden_bundle, golden_dataset
):
    rec = golden_bundle.reconciliation
    assert rec["passed"] is True
    assert rec["partition_rows"] == 2753
    assert rec["unique_box_names"] == 113

    for dev in ("pc", "mob"):
        d_rec = rec["devices"][dev]
        assert d_rec["detail_view_diff"] == 0.0
        assert d_rec["detail_click_diff"] == 0.0
        assert d_rec["chart3_vs_kpi"]["rec_diff_14d"] == 0.0
        assert d_rec["chart3_vs_kpi"]["aux_diff_14d"] == 0.0

    # Mobile Chart 3 <-> KPI table reconciliation: 27,245 + 238 = 27,482/day
    mob_c3_rec = rec["devices"]["mob"]["chart3_vs_kpi"]
    assert mob_c3_rec["rec7_click_14d"] == pytest.approx(381415.0)
    assert mob_c3_rec["cross_device_click_14d"] == pytest.approx(3331.0)
    assert mob_c3_rec["chart3_detail_rec_click_14d"] == pytest.approx(384746.0)
    assert mob_c3_rec["rec7_rounded_sum_per_day"] == 27245
    assert mob_c3_rec["cross_device_rounded_per_day"] == 238
    assert mob_c3_rec["chart3_detail_rec_rounded_per_day"] == 27482

    # PC Chart 3 <-> KPI table reconciliation: 207,865 + 156 = 208,021
    pc_c3_rec = rec["devices"]["pc"]["chart3_vs_kpi"]
    assert pc_c3_rec["rec7_click_14d"] == pytest.approx(207865.0)
    assert pc_c3_rec["cross_device_click_14d"] == pytest.approx(156.0)
    assert pc_c3_rec["chart3_detail_rec_click_14d"] == pytest.approx(208021.0)

    # Cross-device row visibility rule (>= 0.5% view share)
    mob_cd = _find_kpi_row(golden_bundle, "mob", "cross_device_known")
    pc_cd = _find_kpi_row(golden_bundle, "pc", "cross_device_known")
    assert mob_cd.view_share_pct == pytest.approx(1.89, abs=0.01)
    assert mob_cd.show_in_kpi_table is True
    assert mob_cd.tier == "Ngoài bảng chính"
    assert pc_cd.view_share_pct == pytest.approx(0.11, abs=0.01)
    assert pc_cd.show_in_kpi_table is False

    # User Click Any Rec MUST NOT be summed across boxes
    audit_pc = next(r for r in golden_bundle.user_click_audit if r.device == "pc")
    audit_mob = next(r for r in golden_bundle.user_click_audit if r.device == "mob")
    naive_sum_pc = float(golden_dataset.box_df[golden_dataset.box_df["Type"] == "pc"]["User Click Any Rec"].sum())
    assert audit_pc.box_user_click_any_rec_total_14d == pytest.approx(140260.0)
    assert audit_pc.box_user_click_any_rec_total_14d < naive_sum_pc / 50.0
    assert audit_mob.box_user_click_any_rec_total_14d == pytest.approx(210427.0)

    day_0211 = next(d for d in audit_pc.daily_records if d["date"] == "2026-11-02")
    assert day_0211["web_user_click"] == pytest.approx(22195.0)
    assert day_0211["box_user_click_any_rec"] == pytest.approx(10636.0)

    # Corrupting one row's User Click Any Rec within same (Date, Type) must raise ValueError
    corrupted_box = golden_dataset.box_df.copy()
    first_pc_idx = corrupted_box.index[corrupted_box["Type"] == "pc"][0]
    corrupted_box.loc[first_pc_idx, "User Click Any Rec"] += 1
    with pytest.raises(ValueError, match="User Click Any Rec"):
        extract_user_click_audit(golden_dataset.web_df, corrupted_box)


# ---------------------------------------------------------------------------
# 4. Two-Tier Classification, Near-Threshold, Overrides & Sub-Label Tests
# ---------------------------------------------------------------------------


def test_classification_two_tier_near_threshold_overrides_and_sub_labels(
    golden_bundle, golden_dataset, site_cfg
):
    # 3 symmetric near-threshold cases (±3% on unrounded float)
    pc_cbqt = _find_kpi_row(golden_bundle, "pc", "cothebanquantam")
    pc_btv = _find_kpi_row(golden_bundle, "pc", "related_btv")
    mob_cbqt = _find_kpi_row(golden_bundle, "mob", "cothebanquantam")

    assert pc_cbqt.ctr_pct == pytest.approx(2.000250, abs=1e-4)
    assert pc_cbqt.tier == "Đạt ngưỡng"
    assert pc_cbqt.verdict == "Tốt"
    assert pc_cbqt.margin_to_threshold_pct == pytest.approx(0.012507, abs=1e-4)
    assert pc_cbqt.near_threshold is True

    assert pc_btv.ctp_pct == pytest.approx(9.939216, abs=1e-4)
    assert pc_btv.tier == "Chưa đạt ngưỡng"
    assert pc_btv.margin_to_threshold_pct == pytest.approx(-0.607843, abs=1e-4)
    assert pc_btv.near_threshold is True
    assert pc_btv.verdict == "Tốt (gần ngưỡng)"

    assert mob_cbqt.ctp_pct == pytest.approx(10.023864, abs=1e-4)
    assert mob_cbqt.tier == "Đạt ngưỡng"
    assert mob_cbqt.verdict == "Tốt"
    assert mob_cbqt.margin_to_threshold_pct == pytest.approx(0.238643, abs=1e-4)
    assert mob_cbqt.near_threshold is True

    near_boxes = {(r.device, r.box_id) for r in golden_bundle.kpi_rows if r.near_threshold}
    assert near_boxes == {("pc", "cothebanquantam"), ("pc", "related_btv"), ("mob", "cothebanquantam")}

    # All 5 golden rating_overrides applied with reasons
    applied_pairs = {(o["device"], o["box_id"]): o for o in golden_bundle.applied_overrides}
    assert set(applied_pairs.keys()) == {
        ("pc", "related_btv"),
        ("mob", "foryou2"),
        ("mob", "related_btv"),
        ("pc", "dongsukien"),
        ("mob", "dongsukien"),
    }
    assert all(o["reason"] and o["applies_when"] for o in applied_pairs.values())

    # 5 intentional verdict / sub-label behaviors
    mob_fy1 = _find_kpi_row(golden_bundle, "mob", "foryou1")
    mob_fy2 = _find_kpi_row(golden_bundle, "mob", "foryou2")
    mob_btv = _find_kpi_row(golden_bundle, "mob", "related_btv")
    mob_boxcate = _find_kpi_row(golden_bundle, "mob", "boxcate_1_13")
    pc_fy1 = _find_kpi_row(golden_bundle, "pc", "foryou1")
    pc_boxcate = _find_kpi_row(golden_bundle, "pc", "boxcate_1_13")
    mob_alg_rel = _find_kpi_row(golden_bundle, "mob", "related_alg")

    # (1) Mob foryou1 (+11.52%): never labeled "tăng mạnh" / "tăng rõ" when robust is None or False
    assert mob_fy1.verdict == "Trung tính (giữ chân)"
    assert mob_fy1.sub_label is None
    _, _, fy1_sub_unrobust, _, _, _ = classify_box(
        device="mob",
        box_id="foryou1",
        ctr_pct=mob_fy1.ctr_pct,
        ctp_pct=mob_fy1.ctp_pct,
        view_share_pct=mob_fy1.view_share_pct,
        efficiency_ratio=mob_fy1.efficiency_ratio,
        click_wow_pct=mob_fy1.click_wow_pct,
        eligible_for_wow=mob_fy1.eligible_for_wow,
        exit_semantics="retention_proxy",
        site_config=site_cfg,
        is_robust=False,
    )
    assert fy1_sub_unrobust is None

    # (2) Mob related_alg (-16.53%): Day 3 robustness hook enables "suy giảm" only when is_robust=True
    assert mob_alg_rel.sub_label is None
    hook_bundle = run_analytics_part1(
        golden_dataset,
        site_cfg,
        robustness_map={("mob", "related_alg"): True, ("mob", "foryou1"): False, ("pc", "boxcate_1_13"): True},
    )
    assert _find_kpi_row(hook_bundle, "mob", "related_alg").sub_label == "suy giảm"
    assert _find_kpi_row(hook_bundle, "mob", "foryou1").sub_label is None
    # "lãng phí view" takes priority over "tăng rõ" even when is_robust=True
    assert _find_kpi_row(hook_bundle, "pc", "boxcate_1_13").sub_label == "lãng phí view"

    # (3) Mob boxcate_1_13: ineligible -> n/m WoW & sub_label "ít click"
    assert mob_boxcate.eligible_for_wow is False
    assert mob_boxcate.click_wow_pct is None
    assert mob_boxcate.ctp_wow_pct is None
    assert format_signed_pct(mob_boxcate.click_wow_pct) == "n/m"
    assert mob_boxcate.sub_label == "ít click"

    # (4) PC foryou1: retention_proxy protects from "lãng phí view", while PC boxcate gets "lãng phí view"
    assert pc_fy1.verdict == "Trung tính (giữ chân)"
    assert pc_fy1.sub_label is None
    assert pc_boxcate.sub_label == "lãng phí view"

    # (5) Mob foryou2 & Mob related_btv overrides
    assert mob_fy2.verdict == "Trung tính / Cần theo dõi"
    assert mob_btv.verdict == "Trung tính (CTR > 2%)"


def test_classification_forbids_overriding_passing_tier_and_invalid_rules(site_cfg):
    # Attempting to configure an override targeting tier=="Đạt ngưỡng" must fail
    bad_cfg = site_cfg.model_copy(deep=True)
    bad_cfg.rating_overrides.append(
        RatingOverride(
            box_id="stream",
            device="pc",
            verdict_label="Ghi đè sai",
            applies_when={"tier": "Đạt ngưỡng"},
            reason="Test invalid override on passing tier.",
        )
    )
    with pytest.raises(ValueError, match="Đạt ngưỡng"):
        classify_box(
            device="pc",
            box_id="stream",
            ctr_pct=2.84,
            ctp_pct=31.78,
            view_share_pct=18.19,
            efficiency_ratio=1.78,
            click_wow_pct=4.09,
            eligible_for_wow=True,
            exit_semantics="terminal",
            site_config=bad_cfg,
        )

    # Even without tier in applies_when, a passing box must NEVER be overridden
    cfg_no_tier_cond = site_cfg.model_copy(deep=True)
    cfg_no_tier_cond.rating_overrides.append(
        RatingOverride(
            box_id="stream",
            device="pc",
            verdict_label="Không được áp dụng",
            applies_when={"min_ctr_pct": 2.0},
            reason="Should never apply to a box that already passes CTR & CTP.",
        )
    )
    tier, verdict, _, _, _, applied = classify_box(
        device="pc",
        box_id="stream",
        ctr_pct=2.84,
        ctp_pct=31.78,
        view_share_pct=18.19,
        efficiency_ratio=1.78,
        click_wow_pct=4.09,
        eligible_for_wow=True,
        exit_semantics="terminal",
        site_config=cfg_no_tier_cond,
    )
    assert tier == "Đạt ngưỡng"
    assert verdict == "Tốt"
    assert applied is None
