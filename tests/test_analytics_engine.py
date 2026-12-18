"""Day 2 & Day 3 tests: formatting, golden baseline, partition, classification, robustness, facts, salience & metamorphic."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from report_agent.analytics.engine import (
    classify_box,
    compute_box_kpi_rows,
    extract_user_click_audit,
    run_analytics,
    run_analytics_part1,
)
from report_agent.data.local_provider import DataQualityError, LocalDataProvider, load_site_config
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


# ---------------------------------------------------------------------------
# 5. Day 3: Robustness, Outliers, Context Metrics, Facts & Salience Quota
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def golden_full_bundle(golden_dataset, site_cfg):
    return run_analytics(golden_dataset, site_cfg)


def test_day3_robustness_and_sub_label_integration(golden_full_bundle):
    rob_map = {(r.device, r.box_id): r for r in golden_full_bundle.robustness}

    # foryou1 Mobile: +11.52%, days_up=3/7, dropping Thu 05/11-12/11 -> -4.1% => robust=False
    mob_fy1_rob = rob_map[("mob", "foryou1")]
    mob_fy1_kpi = _find_kpi_row(golden_full_bundle, "mob", "foryou1")
    assert mob_fy1_rob.click_wow_pct == pytest.approx(11.5243, abs=1e-3)
    assert mob_fy1_rob.days_up == 3
    assert mob_fy1_rob.days_down == 4
    assert mob_fy1_rob.leave_one_pair_out_wow_pct == pytest.approx(-4.1444, abs=1e-3)
    assert format_signed_pct(mob_fy1_rob.leave_one_pair_out_wow_pct, 1) == "-4.1%"
    assert mob_fy1_rob.dominant_weekday_vi == "Thứ 5"
    assert "05/11–12/11" in mob_fy1_rob.dominant_day_label
    assert mob_fy1_rob.robust is False
    assert mob_fy1_kpi.robust is False
    assert mob_fy1_kpi.sub_label is None  # Strictly forbid "tăng mạnh" / "tăng rõ"

    # related_alg Mobile: -16.53%, days_down=7/7 => robust=True & sub_label="suy giảm"
    mob_alg_rob = rob_map[("mob", "related_alg")]
    mob_alg_kpi = _find_kpi_row(golden_full_bundle, "mob", "related_alg")
    assert mob_alg_rob.click_wow_pct == pytest.approx(-16.5265, abs=1e-3)
    assert mob_alg_rob.days_down == 7
    assert mob_alg_rob.robust is True
    assert mob_alg_kpi.robust is True
    assert mob_alg_kpi.sub_label == "suy giảm"

    # All 5 intentional verdict / sub-label behaviors verified via run_analytics()
    assert _find_kpi_row(golden_full_bundle, "mob", "boxcate_1_13").sub_label == "ít click"
    assert _find_kpi_row(golden_full_bundle, "pc", "foryou1").verdict == "Trung tính (giữ chân)"
    assert _find_kpi_row(golden_full_bundle, "pc", "foryou1").robust is False
    assert _find_kpi_row(golden_full_bundle, "pc", "foryou1").sub_label is None
    assert _find_kpi_row(golden_full_bundle, "pc", "boxcate_1_13").sub_label == "lãng phí view"
    assert _find_kpi_row(golden_full_bundle, "mob", "foryou2").verdict == "Trung tính / Cần theo dõi"
    assert _find_kpi_row(golden_full_bundle, "mob", "related_btv").verdict == "Trung tính (CTR > 2%)"


def test_day3_context_waterfall_funnel_exposure_growth_outliers_and_facts(
    golden_full_bundle, golden_dataset, site_cfg
):
    # Waterfall reconciliation: sum(contrib_pp of all boxes + cross_device + unmapped) == Detail Click WoW (%)
    det_mob = next(r for r in golden_full_bundle.detail_overview if r.device == "mob")
    det_pc = next(r for r in golden_full_bundle.detail_overview if r.device == "pc")
    mob_movers = golden_full_bundle.movers["mob"]
    pc_movers = golden_full_bundle.movers["pc"]

    assert mob_movers.total_contrib_pp == pytest.approx(det_mob.click_wow_pct, abs=1e-6)
    assert pc_movers.total_contrib_pp == pytest.approx(det_pc.click_wow_pct, abs=1e-6)

    mob_contrib_map = {r.box_id: r.contrib_pp for r in golden_full_bundle.kpi_rows if r.device == "mob"}
    assert format_signed_pp(mob_contrib_map["foryou2"]) == "-2.93pp"
    assert format_signed_pp(mob_contrib_map["related_btv"]) == "-1.53pp"
    assert format_signed_pp(mob_contrib_map["stream"]) == "-1.05pp"
    assert format_signed_pp(mob_contrib_map["tindocnhieu"]) == "-0.88pp"
    assert format_signed_pp(mob_contrib_map["related_alg"]) == "-0.60pp"
    assert format_signed_pp(mob_contrib_map["foryou1"]) == "+1.65pp"

    # Mobile negative_movers salience ordering & PC empty negative_movers
    assert [e.box_id for e in mob_movers.negative_movers] == [
        "foryou2",
        "related_btv",
        "related_alg",
        "stream",
        "tindocnhieu",
    ]
    assert mob_movers.negative_movers[1].box_id == "related_btv"
    assert mob_movers.negative_movers[1].salience == pytest.approx(1.530, abs=0.01)
    assert pc_movers.negative_empty is True
    assert pc_movers.negative_movers == []

    # Funnel Retention: PC ONLY (-43.2%); Mobile UI unknown -> zero funnel rows or facts
    assert len(golden_full_bundle.funnel_retention) == 1
    pc_fn = golden_full_bundle.funnel_retention[0]
    assert pc_fn.device == "pc"
    assert pc_fn.upstream_box_id == "foryou2"
    assert pc_fn.downstream_box_id == "cothebanquantam"
    assert pc_fn.funnel_drop_pct == pytest.approx(-43.1805, abs=1e-3)
    assert format_signed_pct(pc_fn.funnel_drop_pct, 1) == "-43.2%"
    assert pc_fn.non_monotone is False
    assert not any(f.fact_id.startswith("funnel.mob") for f in golden_full_bundle.facts)

    # Exposure-matched BTV vs ALG: PC True (2.1%), Mobile False (18.0%)
    ba_map = {r.device: r for r in golden_full_bundle.btv_vs_alg}
    assert ba_map["pc"].exposure_matched is True
    assert ba_map["pc"].uv_diff_pct == pytest.approx(2.1018, abs=1e-2)
    assert ba_map["pc"].ctr_ratio == pytest.approx(5.7838, abs=1e-2)
    assert ba_map["pc"].ctp_ratio == pytest.approx(4.7632, abs=1e-2)
    assert ba_map["mob"].exposure_matched is False
    assert ba_map["mob"].uv_diff_pct == pytest.approx(18.0407, abs=1e-2)
    assert ba_map["mob"].ctr_ratio == pytest.approx(6.4711, abs=1e-2)
    assert ba_map["mob"].ctp_ratio == pytest.approx(5.7815, abs=1e-2)

    # Growth Ratio: PC suppressed (None because |PV WoW| < 1%), Mobile 2.16x
    assert golden_full_bundle.growth_ratio["pc"] is None
    assert golden_full_bundle.growth_ratio["mob"] == pytest.approx(2.1574, abs=1e-3)
    assert format_ratio_x(golden_full_bundle.growth_ratio["mob"]) == "2.16x"

    # Facts integrity, peak/trough Vietnamese weekdays, eligibility & caution_volume
    facts_map = {f.fact_id: f for f in golden_full_bundle.facts}
    assert len(facts_map) == len(golden_full_bundle.facts)
    assert facts_map["detail.pc.growth_ratio.wow"].eligible is False
    assert facts_map["detail.mob.growth_ratio.wow"].eligible is True
    assert facts_map["detail.mob.growth_ratio.wow"].formatted == "2.16x"
    assert facts_map["traffic.pc.peak_day"].weekday_vi == "Thứ 2"
    assert facts_map["traffic.pc.trough_day"].weekday_vi == "Chủ nhật"
    assert facts_map["traffic.mob.peak_day"].weekday_vi == "Thứ 5"
    assert facts_map["traffic.mob.trough_day"].weekday_vi == "Thứ 3"
    assert facts_map["box.mob.boxcate_1_13.click.wow"].eligible is False
    assert facts_map["box.mob.boxcate_1_13.click.wow"].formatted == "n/m"
    assert facts_map["box.pc.boxcate_1_13.click.wow"].caution_volume is True
    assert facts_map["box.pc.dongsukien.click.wow"].caution_volume is True
    assert facts_map["movers.pc.negative.empty"].metadata["allow_empty"] is True
    assert facts_map["box.mob.foryou1.leave_one_pair_out.wow"].weekday_vi == "Thứ 5"
    assert facts_map["box.mob.foryou1.leave_one_pair_out.wow"].raw_value == pytest.approx(-4.1444, abs=1e-3)

    # Box weekday outliers on golden: detects Thu 12/11 spike in foryou1 Mobile & PC
    outlier_keys = {(o.device, o.box_id, o.date) for o in golden_full_bundle.outliers}
    assert ("mob", "foryou1", "2026-11-12") in outlier_keys
    assert ("pc", "foryou1", "2026-11-12") in outlier_keys
    assert "outlier.mob.foryou1.20261112" in facts_map
    assert facts_map["outlier.mob.foryou1.20261112"].weekday_vi == "Thứ 5"

    # Slide 3 quota on top_findings: >=1 traffic_baseline, >=1 structural, plus top movers
    top_cats = [f.category for f in golden_full_bundle.top_findings]
    assert top_cats.count("traffic_baseline") >= 1
    assert top_cats.count("structural") >= 1
    assert top_cats.count("mover") >= 1
    assert len(golden_full_bundle.top_findings) <= 8

    # Clean period with uniform daily clicks -> outliers empty & explicit outlier.none fact emitted
    flat_box = golden_dataset.box_df.copy()
    flat_box["Total Click"] = 100.0
    flat_box["Total User Click"] = 80.0
    flat_ds = type(golden_dataset)(
        site_id=golden_dataset.site_id,
        web_df=golden_dataset.web_df.copy(),
        web_others_df=golden_dataset.web_others_df.copy(),
        box_df=flat_box,
        period=golden_dataset.period,
        quality_report=golden_dataset.quality_report,
    )
    clean_bundle = run_analytics(flat_ds, site_cfg)
    assert clean_bundle.outliers == []
    clean_facts = {f.fact_id: f for f in clean_bundle.facts}
    assert "outlier.none" in clean_facts
    assert clean_facts["outlier.none"].metadata["outlier_none"] is True
    assert clean_facts["outlier.none"].metadata["allow_empty"] is True


# ---------------------------------------------------------------------------
# 6. Day 3 Metamorphic Tests (W1<->W2 Swap, +7d Shift, 8% Unmapped Fail, Bit-Exact JSON)
# ---------------------------------------------------------------------------


def _write_temp_pair(tmp_path: Path, df_web: pd.DataFrame, df_box: pd.DataFrame) -> tuple[Path, Path]:
    w_path = tmp_path / "website_meta.xlsx"
    b_path = tmp_path / "box_rec_meta.xlsx"
    df_web.to_excel(w_path, index=False, sheet_name="Query result")
    df_box.to_excel(b_path, index=False, sheet_name="Query result")
    return w_path, b_path


def test_metamorphic_swap_w1_w2(golden_full_bundle, site_cfg, tmp_path):
    raw_web = pd.read_excel(GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx", engine="openpyxl")
    raw_box = pd.read_excel(GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx", engine="openpyxl")

    # Golden Excel serial dates: W1 = 46328..46334 (Nov 2-8), W2 = 46335..46341 (Nov 9-15)
    for df in (raw_web, raw_box):
        is_w1 = df["Date"] <= 46334
        df["Date"] = np.where(is_w1, df["Date"] + 7, df["Date"] - 7)
        if "Timestamp" in df.columns:
            ts = pd.to_datetime(df["Timestamp"])
            df["Timestamp"] = ts.where(~is_w1, ts + pd.Timedelta(days=7)).where(is_w1, ts - pd.Timedelta(days=7))

    w_path, b_path = _write_temp_pair(tmp_path, raw_web, raw_box)
    swapped_ds = LocalDataProvider(site_cfg, web_files=w_path, box_files=b_path).load(latest=True)
    swapped = run_analytics(swapped_ds, site_cfg)

    # Baseline state & traffic signs invert cleanly
    assert swapped.baseline_state == {"pc": "flat", "mob": "up"}
    tr_mob_orig = next(r for r in golden_full_bundle.traffic_summary if r.device == "mob")
    tr_mob_swap = next(r for r in swapped.traffic_summary if r.device == "mob")
    assert tr_mob_orig.pv_wow_pct < 0 and tr_mob_swap.pv_wow_pct > 0

    # Detail Click WoW signs invert
    det_mob_orig = next(r for r in golden_full_bundle.detail_overview if r.device == "mob")
    det_mob_swap = next(r for r in swapped.detail_overview if r.device == "mob")
    assert det_mob_orig.click_wow_pct < 0 and det_mob_swap.click_wow_pct > 0

    # Movers reverse polarity without any hardcoded golden story
    assert swapped.movers["pc"].positive_empty is True
    assert {e.box_id for e in swapped.movers["mob"].positive_movers} == {
        "foryou2",
        "related_btv",
        "tindocnhieu",
        "related_alg",
        "stream",
    }
    assert [e.box_id for e in swapped.movers["mob"].negative_movers] == ["foryou1"]

    # Contrib_pp sign reverses for all boxes with non-zero change
    orig_contrib = {(r.device, r.box_id): r.contrib_pp for r in golden_full_bundle.kpi_rows}
    for r in swapped.kpi_rows:
        if abs(orig_contrib[(r.device, r.box_id)]) > 0.05:
            assert r.contrib_pp * orig_contrib[(r.device, r.box_id)] < 0

    # Outlier date shifts from W2 Thu (2026-11-12) to W1 Thu (2026-11-05)
    assert ("mob", "foryou1", "2026-11-05") in {(o.device, o.box_id, o.date) for o in swapped.outliers}


def test_metamorphic_shift_plus_7_days(golden_full_bundle, site_cfg, tmp_path):
    raw_web = pd.read_excel(GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx", engine="openpyxl")
    raw_box = pd.read_excel(GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx", engine="openpyxl")

    for df in (raw_web, raw_box):
        df["Date"] = df["Date"] + 7
        if "Timestamp" in df.columns:
            df["Timestamp"] = pd.to_datetime(df["Timestamp"]) + pd.Timedelta(days=7)

    w_path, b_path = _write_temp_pair(tmp_path, raw_web, raw_box)
    shifted_ds = LocalDataProvider(site_cfg, web_files=w_path, box_files=b_path).load(latest=True)
    shifted = run_analytics(shifted_ds, site_cfg)

    assert shifted.period.start_date == golden_full_bundle.period.start_date + timedelta(days=7)
    assert shifted.period.end_date == golden_full_bundle.period.end_date + timedelta(days=7)
    assert shifted.baseline_state == golden_full_bundle.baseline_state

    orig_rows = {(r.device, r.box_id): r for r in golden_full_bundle.kpi_rows}
    for r in shifted.kpi_rows:
        o = orig_rows[(r.device, r.box_id)]
        assert r.view_per_day == pytest.approx(o.view_per_day, abs=1e-6)
        assert r.click_per_day == pytest.approx(o.click_per_day, abs=1e-6)
        assert r.ctr_pct == pytest.approx(o.ctr_pct, abs=1e-6)
        assert r.ctp_pct == pytest.approx(o.ctp_pct, abs=1e-6)
        assert r.exit_view_pct == pytest.approx(o.exit_view_pct, abs=1e-6)
        assert r.click_depth == pytest.approx(o.click_depth, abs=1e-6)
        assert r.contrib_pp == pytest.approx(o.contrib_pp, abs=1e-6)
        assert r.tier == o.tier
        assert r.verdict == o.verdict
        assert r.sub_label == o.sub_label
        assert r.robust == o.robust


def test_metamorphic_unmapped_detail_8pct_fails_gate8(site_cfg, tmp_path):
    raw_web = pd.read_excel(GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx", engine="openpyxl")
    raw_box = pd.read_excel(GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx", engine="openpyxl")

    # Inject an unregistered tn_detail_* box representing ~8% of Mobile Detail views
    mob_stream = raw_box[(raw_box["Type"] == "mob") & (raw_box["Box Name"] == "tn_detail_stream")].copy()
    mob_total_view = float(raw_box[(raw_box["Type"] == "mob") & raw_box["Box Name"].str.startswith("tn_detail_")]["Total View"].sum())
    per_day_view = round((mob_total_view * 0.088) / len(mob_stream))
    mob_stream["Box Name"] = "tn_detail_mystery_new_mob"
    mob_stream["Total View"] = per_day_view
    mob_stream["Total User View"] = round(per_day_view * 0.6)
    mob_stream["Total Click"] = 100.0
    mob_stream["Total User Click"] = 80.0
    raw_box = pd.concat([raw_box, mob_stream], ignore_index=True)

    w_path, b_path = _write_temp_pair(tmp_path, raw_web, raw_box)
    with pytest.raises(DataQualityError) as exc_info:
        LocalDataProvider(site_cfg, web_files=w_path, box_files=b_path).load(latest=True)
    assert any(i.gate == 8 and i.code == "UNMAPPED_DETAIL_EXCEEDED" for i in exc_info.value.report.issues)


def test_metamorphic_deterministic_json_reproducibility(golden_dataset, site_cfg):
    b1 = run_analytics(golden_dataset, site_cfg)
    b2 = run_analytics(golden_dataset, site_cfg)

    json1 = to_strict_json(b1)
    json2 = to_strict_json(b2)
    assert json1 == json2

    parsed = json.loads(json1)
    dumped = json.dumps(parsed, allow_nan=False, sort_keys=True, ensure_ascii=False)
    assert len(dumped) > 1000


# ---------------------------------------------------------------------------
# 7. Audit Regression Tests (A1, A3, A4, B4, B9)
# ---------------------------------------------------------------------------


def test_a1_box_missing_days_warns_and_disables_wow(site_cfg, tmp_path):
    raw_web = pd.read_excel(
        GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx",
        engine="openpyxl",
    )
    raw_box = pd.read_excel(
        GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx",
        engine="openpyxl",
    )

    # Delete 3 days (2026-11-11..13 = serials 46337..46339) of tn_detail_foryou2_pc_per (PC)
    drop_mask = (
        (raw_box["Type"] == "pc")
        & (raw_box["Box Name"] == "tn_detail_foryou2_pc_per")
        & (raw_box["Date"].isin([46337, 46338, 46339]))
    )
    assert int(drop_mask.sum()) == 3
    mod_box = raw_box[~drop_mask].copy()

    w_path, b_path = _write_temp_pair(tmp_path, raw_web, mod_box)
    ds = LocalDataProvider(site_cfg, web_files=w_path, box_files=b_path).load(latest=True)
    assert ds.quality_report.passed is True

    miss_warns = [
        iss
        for iss in ds.quality_report.issues
        if iss.code == "BOX_MISSING_DAYS" and iss.details.get("box_id") == "foryou2"
    ]
    assert len(miss_warns) == 1
    w = miss_warns[0]
    assert w.severity == "WARN"
    assert w.details["device"] == "pc"
    assert w.details["days_present"] == 11
    assert w.details["missing_dates"] == ["2026-11-11", "2026-11-12", "2026-11-13"]

    bundle = run_analytics(ds, site_cfg)
    pc_fy2 = _find_kpi_row(bundle, "pc", "foryou2")
    assert pc_fy2.days_present == 11
    assert pc_fy2.eligible_for_wow is False
    assert pc_fy2.click_wow_pct is None
    assert pc_fy2.ctp_wow_pct is None
    assert pc_fy2.sub_label == "thiếu ngày"

    fmap = {f.fact_id: f for f in bundle.facts}
    assert fmap["box.pc.foryou2.click.wow"].eligible is False
    assert fmap["box.pc.foryou2.click.wow"].formatted == "n/m"
    assert "foryou2" not in {e.box_id for e in bundle.movers["pc"].negative_movers}
    assert "foryou2" not in {e.box_id for e in bundle.movers["pc"].positive_movers}

    # Whitelisted conditional box (dongsukien allow_partial_days=True) must NOT trigger BOX_MISSING_DAYS
    dsk_drop = (
        (raw_box["Type"] == "pc")
        & (raw_box["Box Name"] == "tn_detail_dongsukien")
        & (raw_box["Date"].isin([46337, 46338, 46339]))
    )
    mod_box_dsk = raw_box[~dsk_drop].copy()
    dsk_dir = tmp_path / "dsk"
    dsk_dir.mkdir()
    w2, b2 = _write_temp_pair(dsk_dir, raw_web, mod_box_dsk)
    ds_dsk = LocalDataProvider(site_cfg, web_files=w2, box_files=b2).load(latest=True)
    assert not any(
        iss.code == "BOX_MISSING_DAYS" and iss.details.get("box_id") == "dongsukien"
        for iss in ds_dsk.quality_report.issues
    )


def test_a3_lever_direction_and_no_dead_finding_types(golden_dataset, site_cfg, tmp_path):
    from report_agent.analytics.engine import generate_findings_and_top_findings

    # 1. All finding_types in thanhnien.yaml lever_rules must be live engine finding types (no dead rules)
    live_finding_types = {
        "detail_vs_baseline",
        "btv_vs_alg_matched",
        "btv_vs_alg_unmatched",
        "waste_view",
        "pc_funnel_drop",
        "mover_contrib",
        "mover_single_day_dominated",
        "box_weekday_outlier",
    }
    for lr in site_cfg.lever_rules:
        assert set(lr.finding_types) <= live_finding_types, f"Dead finding_types in {lr.lever_id}: {lr.finding_types}"

    # 2. When Mobile Detail Click increases (swapped W1<->W2), mobile_alg_decline MUST NOT attach to baseline
    raw_web = pd.read_excel(
        GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx",
        engine="openpyxl",
    )
    raw_box = pd.read_excel(
        GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx",
        engine="openpyxl",
    )
    for df in (raw_web, raw_box):
        is_w1 = df["Date"] <= 46334
        df["Date"] = np.where(is_w1, df["Date"] + 7, df["Date"] - 7)
        if "Timestamp" in df.columns:
            ts = pd.to_datetime(df["Timestamp"])
            df["Timestamp"] = ts.where(~is_w1, ts + pd.Timedelta(days=7)).where(is_w1, ts - pd.Timedelta(days=7))
    wp, bp = _write_temp_pair(tmp_path, raw_web, raw_box)
    swapped = run_analytics(LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True), site_cfg)

    mob_bl = next(f for f in swapped.findings if f.finding_id == "finding.traffic_baseline.mob")
    assert mob_bl.lever_id is None

    # 3. When tindocnhieu is a positive mover, it MUST NOT receive tindocnhieu_weak
    tdn_finding = next(
        (f for f in swapped.findings if f.device == "mob" and f.box_id == "tindocnhieu" and f.category == "mover"),
        None,
    )
    assert tdn_finding is not None
    assert tdn_finding.metadata.get("group") == "positive"
    assert tdn_finding.lever_id != "tindocnhieu_weak"
    assert tdn_finding.lever_id is None

    # 4. A4 salience: when ALG outperforms BTV (ctr_ratio = 0.80), salience > 0
    bundle_orig = run_analytics(golden_dataset, site_cfg)
    ba_copy = [r.model_copy(deep=True) for r in bundle_orig.btv_vs_alg]
    for r in ba_copy:
        if r.device == "pc":
            r.ctr_ratio = 0.80
            r.ctp_ratio = 0.80
    findings_alg_wins, _ = generate_findings_and_top_findings(
        traffic_summary=bundle_orig.traffic_summary,
        baseline_state=bundle_orig.baseline_state,
        detail_overview=bundle_orig.detail_overview,
        kpi_rows=bundle_orig.kpi_rows,
        btv_vs_alg=ba_copy,
        funnel_retention=bundle_orig.funnel_retention,
        movers=bundle_orig.movers,
        outliers=bundle_orig.outliers,
        site_config=site_cfg,
    )
    pc_ba_finding = next(f for f in findings_alg_wins if f.finding_id == "finding.btv_vs_alg.pc")
    assert pc_ba_finding.salience > 0.0
    assert pc_ba_finding.salience == pytest.approx(
        ba_copy[0].alg_view_share_pct * abs(np.log(0.80)), abs=1e-4
    )


def test_b4_robustness_requires_lopo_magnitude_retention(golden_dataset, site_cfg):
    from report_agent.analytics.engine import compute_box_robustness

    # Force pc/stream to have 5 days_up, same positive sign, but LOPO retains < 50% of WoW
    box_df = golden_dataset.box_df.copy()
    mask = (box_df["Type"] == "pc") & (box_df["Box Name"] == "tn_detail_stream")
    w1_mask = mask & (box_df["week_index"] == 1)
    w2_mask = mask & (box_df["week_index"] == 2)
    box_df.loc[w1_mask, "Total Click"] = 100.0
    w2_idxs = list(box_df.index[w2_mask])
    assert len(w2_idxs) == 7
    # 4 days +1 (101), 1 huge spike day (+66 => 166), 2 days -1 (99):
    # w1=700, w2=768 => wow=+9.71%; removing spike => w1=600, w2=602 => lopo=+0.33% (< 0.5*9.71%), days_up=5
    for i, idx in enumerate(w2_idxs):
        if i == 0:
            box_df.loc[idx, "Total Click"] = 166.0
        elif i in (1, 2, 3, 4):
            box_df.loc[idx, "Total Click"] = 101.0
        else:
            box_df.loc[idx, "Total Click"] = 99.0

    robs = compute_box_robustness(box_df, golden_dataset.period, site_cfg)
    pc_stream = next(r for r in robs if r.device == "pc" and r.box_id == "stream")
    assert pc_stream.days_up == 5
    assert pc_stream.click_wow_pct > 0
    assert pc_stream.leave_one_pair_out_wow_pct > 0
    assert abs(pc_stream.leave_one_pair_out_wow_pct) < 0.5 * abs(pc_stream.click_wow_pct)
    assert pc_stream.robust is False


def test_b9_schema_validators_table_bucket_and_chart3_labels(site_cfg):
    from pydantic import ValidationError
    from report_agent.schemas import BoxRegistryEntry, Chart3PrefixRules

    bad_box = site_cfg.registry.boxes[0].model_dump()
    bad_box["table_bucket"] = "mismatch_bucket"
    with pytest.raises(ValidationError, match="table_bucket"):
        BoxRegistryEntry.model_validate(bad_box)

    bad_c3 = site_cfg.registry.chart3_prefixes.model_dump()
    del bad_c3["labels"]["other_site"]
    with pytest.raises(ValidationError, match="other_site"):
        Chart3PrefixRules.model_validate(bad_c3)

