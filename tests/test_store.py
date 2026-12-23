"""Unit tests for Pivot A Phase 1-Lite CSV Data Store (report_agent.store)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from report_agent.analytics.engine import compute_detail_overview, compute_traffic_summary
from report_agent.data.local_provider import LocalDataProvider, build_detail_mask, load_site_config


def _raw_date_iso(df: pd.DataFrame) -> pd.Series:
    return df["Date"].map(lambda v: LocalDataProvider._parse_single_date(v).isoformat())
from report_agent.store import (
    BOX_DAILY_COLUMNS,
    BOX_DAILY_DEDUP_KEY,
    SITE_DAILY_COLUMNS,
    SITE_DAILY_DEDUP_KEY,
    get_coverage,
    ingest_to_csv,
    load_box_daily,
    load_site_daily,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
GOLDEN_WEB = GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx"
GOLDEN_BOX = GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
GOLDEN_HASHES_JSON = ROOT / "tests" / "fixtures" / "golden_hashes.json"
GOLDEN_STORE_ROOT = ROOT / "data" / "store"


@pytest.fixture(scope="module")
def site_cfg():
    return load_site_config(SITE_YAML)


@pytest.fixture(scope="module")
def golden_raw_frames():
    df_web = pd.read_excel(GOLDEN_WEB, engine="openpyxl")
    df_box = pd.read_excel(GOLDEN_BOX, engine="openpyxl")
    return df_web, df_box


def test_ingest_golden_idempotent(tmp_path: Path):
    rep1 = ingest_to_csv("thanhnien", data_dir=GOLDEN_DIR, store_root=tmp_path)
    assert rep1.box_rows_ingested == 2753
    assert rep1.box_rows_total == 2753
    assert rep1.box_rows_deduped == 0
    assert rep1.site_rows_ingested == 42
    assert rep1.site_rows_total == 42
    assert rep1.site_rows_deduped == 0
    assert rep1.date_min == "2026-11-02"
    assert rep1.date_max == "2026-11-15"

    # Re-ingest same golden files -> row counts stay identical (idempotent)
    rep2 = ingest_to_csv("thanhnien", data_dir=GOLDEN_DIR, store_root=tmp_path)
    assert rep2.box_rows_ingested == 2753
    assert rep2.box_rows_total == 2753
    assert rep2.box_rows_deduped == 2753
    assert rep2.site_rows_ingested == 42
    assert rep2.site_rows_total == 42
    assert rep2.site_rows_deduped == 42

    box_df = load_box_daily("thanhnien", store_root=tmp_path)
    site_df = load_site_daily("thanhnien", store_root=tmp_path)
    assert tuple(box_df.columns) == BOX_DAILY_COLUMNS
    assert tuple(site_df.columns) == SITE_DAILY_COLUMNS
    assert not box_df.duplicated(subset=list(BOX_DAILY_DEDUP_KEY)).any()
    assert not site_df.duplicated(subset=list(SITE_DAILY_DEDUP_KEY)).any()


def test_box_daily_reconciles_zero_error_with_compute_detail_overview(site_cfg, tmp_path: Path):
    ingest_to_csv("thanhnien", data_dir=GOLDEN_DIR, store_root=tmp_path)

    ds = LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(latest=True, verify_strict=True)
    traffic_rows, _ = compute_traffic_summary(ds.web_df, site_cfg)
    overview_rows = compute_detail_overview(ds.box_df, traffic_rows, site_cfg)

    store_detail = load_box_daily("thanhnien", detail_only=True, store_root=tmp_path)
    store_site_kpi = load_site_daily("thanhnien", include_others=False, store_root=tmp_path)
    store_site_others = load_site_daily("thanhnien", devices=["others"], store_root=tmp_path)

    # 1. Exact daily x device reconciliation against ds.box_df detail slice
    det_mask = build_detail_mask(ds.box_df, site_cfg)
    ref_daily = (
        ds.box_df.loc[det_mask]
        .assign(date=ds.box_df.loc[det_mask, "date_dt"].map(lambda d: d.isoformat()))
        .groupby(["date", "Type"], as_index=False)[["Total View", "Total Click"]]
        .sum()
        .rename(columns={"Type": "device", "Total View": "views", "Total Click": "clicks"})
        .sort_values(["date", "device"])
        .reset_index(drop=True)
    )
    store_daily = (
        store_detail.groupby(["date", "device"], as_index=False)[["views", "clicks"]]
        .sum()
        .sort_values(["date", "device"])
        .reset_index(drop=True)
    )
    assert len(store_daily) == len(ref_daily) == 28
    assert (store_daily["date"].astype(str) == ref_daily["date"].astype(str)).all()
    assert (store_daily["device"].astype(str) == ref_daily["device"].astype(str)).all()
    assert (store_daily["views"] - ref_daily["views"]).abs().max() == 0.0
    assert (store_daily["clicks"] - ref_daily["clicks"]).abs().max() == 0.0

    # 2. Exact W1, W2, and full 14d reconciliation against compute_detail_overview
    w1_end = ds.period.w1_end.isoformat()
    for row in overview_rows:
        dev_df = store_detail[store_detail["device"] == row.device]
        w1 = dev_df[dev_df["date"] <= w1_end]
        w2 = dev_df[dev_df["date"] > w1_end]
        assert w1["views"].sum() / 7.0 == pytest.approx(row.view_per_day_w1, abs=1e-9)
        assert w2["views"].sum() / 7.0 == pytest.approx(row.view_per_day_w2, abs=1e-9)
        assert dev_df["views"].sum() / 14.0 == pytest.approx(row.view_per_day_full, abs=1e-9)
        assert w1["clicks"].sum() / 7.0 == pytest.approx(row.click_per_day_w1, abs=1e-9)
        assert w2["clicks"].sum() / 7.0 == pytest.approx(row.click_per_day_w2, abs=1e-9)
        assert dev_df["clicks"].sum() / 14.0 == pytest.approx(row.click_per_day_full, abs=1e-9)

    # 3. Exact reconciliation of site_daily against compute_traffic_summary and web_others_df
    for tr in traffic_rows:
        s_dev = store_site_kpi[store_site_kpi["device"] == tr.device]
        assert s_dev["pageviews"].sum() / 14.0 == pytest.approx(tr.pv_per_day_full, abs=1e-9)
        assert s_dev["users"].sum() / 14.0 == pytest.approx(tr.user_per_day_full, abs=1e-9)
        assert s_dev["duration_sec"].mean() == pytest.approx(tr.duration_full_sec, abs=1e-9)

    assert len(store_site_others) == len(ds.web_others_df) == 14


def test_unmapped_boxes_preserved_and_labeled(golden_raw_frames, tmp_path: Path):
    _, df_box = golden_raw_frames

    # Golden store preserves every single row including unmapped/home/cate/cross-device/non-detail
    golden_store = tmp_path / "golden_store"
    ingest_to_csv("thanhnien", data_dir=GOLDEN_DIR, store_root=golden_store)
    box_df = load_box_daily("thanhnien", store_root=golden_store)
    assert len(box_df) == 2753

    # Verify known non-main-9 golden boxes are kept as box_id='unmapped'
    react_rows = box_df[box_df["box_name_raw"] == "tn_detail_react_relate"]
    assert not react_rows.empty
    assert (react_rows["box_id"] == "unmapped").all()
    assert (react_rows["table_bucket"] == "unmapped_detail").all()
    assert (react_rows["chart3_group"] == "Box phụ ở Detail (boxcate & dòng sự kiện)").all()
    assert react_rows["is_detail"].all()

    h1_rows = box_df[box_df["box_name_raw"] == "18_-9891-h1"]
    assert len(h1_rows) == 1
    assert h1_rows["box_id"].iloc[0] == "unmapped"
    assert h1_rows["table_bucket"].iloc[0] == "non_detail_other"
    assert not bool(h1_rows["is_detail"].iloc[0])

    fyp1_rows = box_df[box_df["box_name_raw"] == "tn_detail_foryou1"]
    assert not fyp1_rows.empty
    assert (fyp1_rows["box_id"] == "unmapped").all()
    assert (fyp1_rows["table_bucket"] == "unmapped_detail").all()

    # Cross-device row is kept with box_id='unmapped' and distinct table_bucket
    cd_rows = box_df[box_df["table_bucket"] == "cross_device_known"]
    assert not cd_rows.empty
    assert (cd_rows["box_id"] == "unmapped").all()

    # Synthetic unknown boxes must also be preserved intact
    sample = df_box.head(2).copy()
    sample.iloc[0, sample.columns.get_loc("Box Name")] = "tn_detail_new_experiment_x"
    sample.iloc[0, sample.columns.get_loc("Total View")] = 1234.0
    sample.iloc[0, sample.columns.get_loc("Total Click")] = 56.0
    sample.iloc[0, sample.columns.get_loc("Type")] = "pc"
    sample.iloc[1, sample.columns.get_loc("Box Name")] = "unknown_widget_z"
    sample.iloc[1, sample.columns.get_loc("Total View")] = 789.0
    sample.iloc[1, sample.columns.get_loc("Total Click")] = 12.0
    sample.iloc[1, sample.columns.get_loc("Type")] = "mob"

    syn_csv = tmp_path / "synthetic_unmapped.csv"
    sample.to_csv(syn_csv, index=False, encoding="utf-8-sig")

    syn_store = tmp_path / "syn_store"
    ingest_to_csv("thanhnien", box_files=[syn_csv], store_root=syn_store, allowed_data_root=tmp_path)
    syn_df = load_box_daily("thanhnien", store_root=syn_store)
    assert len(syn_df) == 2
    assert set(syn_df["box_id"].tolist()) == {"unmapped"}

    row_x = syn_df[syn_df["box_name_raw"] == "tn_detail_new_experiment_x"].iloc[0]
    assert row_x["views"] == pytest.approx(1234.0)
    assert row_x["clicks"] == pytest.approx(56.0)
    assert bool(row_x["is_detail"]) is True

    row_z = syn_df[syn_df["box_name_raw"] == "unknown_widget_z"].iloc[0]
    assert row_z["views"] == pytest.approx(789.0)
    assert row_z["clicks"] == pytest.approx(12.0)
    assert bool(row_z["is_detail"]) is False


def test_partial_history_under_14_days_and_missing_date_coverage(golden_raw_frames, tmp_path: Path):
    df_web, df_box = golden_raw_frames

    # Slice 3 non-Mon-Sun days: 2026-11-04..2026-11-06
    target_dates = {"2026-11-04", "2026-11-05", "2026-11-06"}
    w_sub = df_web[_raw_date_iso(df_web).isin(target_dates)].copy()
    b_sub = df_box[_raw_date_iso(df_box).isin(target_dates)].copy()

    w_file = tmp_path / "web_3d.xlsx"
    b_file = tmp_path / "box_3d.csv"
    w_sub.to_excel(w_file, index=False)
    b_sub.to_csv(b_file, index=False, encoding="utf-8-sig")

    store_3d = tmp_path / "store_3d"
    ingest_to_csv(
        "thanhnien",
        web_files=[w_file],
        box_files=[b_file],
        store_root=store_3d,
        allowed_data_root=tmp_path,
    )
    cov_3d = get_coverage("thanhnien", store_root=store_3d)
    assert cov_3d.has_box_daily is True
    assert cov_3d.has_site_daily is True
    assert cov_3d.box_min_date == "2026-11-04"
    assert cov_3d.box_max_date == "2026-11-06"
    assert cov_3d.box_days == 3
    assert cov_3d.box_missing_dates == []
    assert cov_3d.site_days == 3
    assert cov_3d.site_missing_dates == []

    # Gap test: 2026-11-02, 2026-11-03, 2026-11-05 (missing 2026-11-04)
    gap_dates = {"2026-11-02", "2026-11-03", "2026-11-05"}
    b_gap = df_box[_raw_date_iso(df_box).isin(gap_dates)].copy()
    b_gap_file = tmp_path / "box_gap.csv"
    b_gap.to_csv(b_gap_file, index=False, encoding="utf-8-sig")

    store_gap = tmp_path / "store_gap"
    ingest_to_csv("thanhnien", box_files=[b_gap_file], store_root=store_gap, allowed_data_root=tmp_path)
    cov_gap = get_coverage("thanhnien", store_root=store_gap)
    assert cov_gap.box_min_date == "2026-11-02"
    assert cov_gap.box_max_date == "2026-11-05"
    assert cov_gap.box_days == 3
    assert cov_gap.box_missing_dates == ["2026-11-04"]
    assert cov_gap.has_site_daily is False


def test_repository_filters_dtypes_and_partial_day_flag(golden_raw_frames, tmp_path: Path):
    df_web, df_box = golden_raw_frames
    ingest_to_csv("thanhnien", data_dir=GOLDEN_DIR, store_root=tmp_path)

    # Filtering & PC tier checks
    pc_foryou1 = load_box_daily(
        "thanhnien",
        date_from="2026-11-09",
        date_to="2026-11-15",
        devices=["pc"],
        box_ids=["foryou1"],
        store_root=tmp_path,
    )
    assert len(pc_foryou1) == 7
    assert (pc_foryou1["device"] == "pc").all()
    assert (pc_foryou1["box_id"] == "foryou1").all()
    assert str(pc_foryou1["tier"].dtype) == "Int64"
    assert (pc_foryou1["tier"] == 1).all()

    pc_dongsukien = load_box_daily("thanhnien", devices=["pc"], box_ids=["dongsukien"], store_root=tmp_path)
    assert pc_dongsukien["tier"].isna().all()

    mob_all = load_box_daily("thanhnien", devices=["mob"], store_root=tmp_path)
    assert mob_all["tier"].isna().all()

    unmapped_all = load_box_daily("thanhnien", box_ids=["unmapped"], store_root=tmp_path)
    assert unmapped_all["tier"].isna().all()

    # Partial day detection: drop 2026-11-15 to 20% of normal views/pageviews (< 50% threshold vs 2026-11-08)
    w_partial = df_web.copy()
    w_mask = _raw_date_iso(w_partial) == "2026-11-15"
    w_partial.loc[w_mask, "Pageview"] = (w_partial.loc[w_mask, "Pageview"] * 0.2).astype(int)
    b_partial = df_box.copy()
    b_mask = _raw_date_iso(b_partial) == "2026-11-15"
    b_partial.loc[b_mask, "Total View"] = b_partial.loc[b_mask, "Total View"] * 0.2

    pw_file = tmp_path / "web_partial.csv"
    pb_file = tmp_path / "box_partial.csv"
    w_partial.to_csv(pw_file, index=False, encoding="utf-8-sig")
    b_partial.to_csv(pb_file, index=False, encoding="utf-8-sig")

    partial_store = tmp_path / "partial_store"
    ingest_to_csv(
        "thanhnien",
        web_files=[pw_file],
        box_files=[pb_file],
        store_root=partial_store,
        allowed_data_root=tmp_path,
    )

    b_p = load_box_daily("thanhnien", store_root=partial_store)
    w_p = load_site_daily("thanhnien", include_others=False, store_root=partial_store)
    assert b_p.loc[b_p["date"] == "2026-11-15", "is_partial_day"].all()
    assert not b_p.loc[b_p["date"] != "2026-11-15", "is_partial_day"].any()
    assert w_p.loc[w_p["date"] == "2026-11-15", "is_partial_day"].all()
    assert not w_p.loc[w_p["date"] != "2026-11-15", "is_partial_day"].any()

    # Re-ingest full golden data -> keep='last' overwrites partial day and clears flag
    ingest_to_csv("thanhnien", data_dir=GOLDEN_DIR, store_root=partial_store)
    b_fixed = load_box_daily("thanhnien", store_root=partial_store)
    w_fixed = load_site_daily("thanhnien", store_root=partial_store)
    assert not b_fixed["is_partial_day"].any()
    assert not w_fixed["is_partial_day"].any()


def test_golden_store_and_hashes_present():
    assert GOLDEN_HASHES_JSON.exists()
    hashes = json.loads(GOLDEN_HASHES_JSON.read_text(encoding="utf-8"))
    assert hashes["site_id"] == "thanhnien"
    assert hashes["period_slug"] == "20261102_20261115"
    assert "audit/facts.json" in hashes["files"]
    assert "audit/findings.json" in hashes["files"]
    assert len(hashes["files"]["audit/facts.json"]["sha256"]) == 64
    assert len(hashes["files"]["audit/findings.json"]["sha256"]) == 64

    cov = get_coverage("thanhnien", store_root=GOLDEN_STORE_ROOT)
    assert cov.has_box_daily is True
    assert cov.has_site_daily is True
    assert cov.box_row_count == 2753
    assert cov.site_row_count == 42
    assert cov.box_days == 14
    assert cov.site_days == 14
    assert cov.box_missing_dates == []
    assert cov.site_missing_dates == []
