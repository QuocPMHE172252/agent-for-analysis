"""Comprehensive tests for Day 1: Golden loading, Knowledge/Spec validation, Date hardening, Period rules, and 8 Quality Gates."""

from __future__ import annotations

import json
import math
import os
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

import pandas as pd
import pytest

from report_agent.data.local_provider import (
    BoxRegistryClassifier,
    DataQualityError,
    LocalDataProvider,
    load_site_config,
    load_slide_spec,
)
from report_agent.data.metabase_provider import MetabaseProvider
from report_agent.period import PeriodValidationError, infer_date_coverage, resolve_period
from report_agent.schemas import to_strict_json

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
GOLDEN_WEB = GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx"
GOLDEN_BOX = GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
SLIDE_SPEC_YAML = ROOT / "knowledge" / "slide_spec.yaml"


@pytest.fixture(scope="module")
def site_cfg():
    return load_site_config(SITE_YAML)


@pytest.fixture(scope="module")
def golden_frames():
    df_web = pd.read_excel(GOLDEN_WEB, engine="openpyxl")
    df_box = pd.read_excel(GOLDEN_BOX, engine="openpyxl")
    return df_web, df_box


def _write_pair_xlsx(
    tmp_path: Path,
    df_web: pd.DataFrame,
    df_box: pd.DataFrame,
    web_name: str = "website_test.xlsx",
    box_name: str = "box_rec_test.xlsx",
) -> tuple[Path, Path]:
    w_path = tmp_path / web_name
    b_path = tmp_path / box_name
    df_web.to_excel(w_path, index=False, sheet_name="Query result")
    df_box.to_excel(b_path, index=False, sheet_name="Query result")
    return w_path, b_path


def _make_1904_xlsx(src_xlsx: Path, dst_xlsx: Path) -> None:
    """Copy an .xlsx file and set workbookPr date1904='1' in xl/workbook.xml."""
    with zipfile.ZipFile(src_xlsx, "r") as zin, zipfile.ZipFile(dst_xlsx, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                ns_uri = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                ET.register_namespace("", ns_uri)
                root = ET.fromstring(data)
                wb_pr = root.find(f".//{{{ns_uri}}}workbookPr")
                if wb_pr is None:
                    wb_pr = ET.SubElement(root, f"{{{ns_uri}}}workbookPr")
                wb_pr.set("date1904", "1")
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            zout.writestr(item, data)


# ---------------------------------------------------------------------------
# 1. Knowledge, Slide Spec & Stub Tests
# ---------------------------------------------------------------------------


def test_knowledge_and_slide_spec_contracts(site_cfg):
    # Ensure zero golden historical figures or dates leaked into static site YAML
    yaml_text = SITE_YAML.read_text(encoding="utf-8")
    for forbidden_literal in ("46328", "606716", "146090", "2026-11-02", "2026-11-15", "02/11"):
        assert forbidden_literal not in yaml_text

    assert site_cfg.metadata.site_id == "thanhnien"
    assert site_cfg.ui_layout.pc.status == "verified"
    assert len(site_cfg.ui_layout.pc.tiers) == 5
    assert site_cfg.ui_layout.mob.status == "unknown"
    assert site_cfg.ui_layout.mob.allow_layout_claims is False
    assert site_cfg.ui_layout.mob.allow_funnel_claims is False
    assert site_cfg.ui_layout.mob.allow_ad_band_claims is False
    assert len(site_cfg.registry.boxes) == 9

    # Slide spec: 14 slides, 16:9, Segoe UI, Slide 3 budget ~1450-1600, Slide 9-10 buffer >= 0.25"
    deck = load_slide_spec(SLIDE_SPEC_YAML)
    assert deck.slide_width_in == pytest.approx(13.333)
    assert deck.slide_height_in == pytest.approx(7.5)
    assert deck.font_family == "Segoe UI"
    assert len(deck.slides) == 14

    s3 = next(s for s in deck.slides if s.slide_number == 3)
    s3_budget = sum(tb.max_chars for tb in s3.text_boxes)
    assert 1450 <= s3_budget <= 1600

    for s_num in (9, 10):
        slide = next(s for s in deck.slides if s.slide_number == s_num)
        tbl = slide.tables[0]
        summary = next(tb for tb in slide.text_boxes if tb.name == "summary_box")
        assert len(tbl.columns) == 12
        assert tbl.min_summary_buffer_in >= 0.25
        assert summary.top_in - (tbl.top_in + tbl.height_in) >= 0.25

    # Context period notes default template has empty non-comment content
    notes_raw = (ROOT / "context" / "period_notes.md").read_text(encoding="utf-8")
    stripped = "\n".join(line for line in notes_raw.splitlines() if not line.strip().startswith("<!--")).strip()
    assert stripped == ""


def test_metabase_provider_stub_raises():
    mb = MetabaseProvider(url="https://metabase.example.com", api_key="secret", web_card_id=1, box_card_id=2)
    with pytest.raises(NotImplementedError):
        mb.get_date_coverage()
    with pytest.raises(NotImplementedError):
        mb.load(latest=True)


# ---------------------------------------------------------------------------
# 2. Golden Dataset Happy Path & 1-to-1 Partition
# ---------------------------------------------------------------------------


def test_golden_xlsx_loads_cleanly_and_partitions_all_113_boxes(site_cfg):
    provider = LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR)
    cov = provider.get_date_coverage()
    assert cov.web_min == date(2026, 11, 2)
    assert cov.web_max == date(2026, 11, 15)
    assert len(cov.common_dates) == 14

    ds = provider.load(latest=True)
    rep = ds.quality_report
    assert rep.passed is True
    assert rep.raw_web_rows == 42
    assert rep.raw_box_rows == 2753
    assert rep.filtered_web_rows == 28
    assert rep.web_others_rows == 14
    assert rep.filtered_box_rows == 2753
    assert rep.unique_box_names == 113
    assert ds.period.labels.w1_label == "Tuần 1 (02–08/11)"
    assert ds.period.labels.w2_label == "Tuần 2 (09–15/11)"
    assert ds.period.labels.full_label == "02/11 – 15/11/2026"

    # 18_-9891-h1 isolated and placed in non_detail_other / Other_Site
    assert len(rep.isolated_rows) == 1
    assert rep.isolated_rows[0]["box_name"] == "18_-9891-h1"
    h1_rows = ds.box_df[ds.box_df["Box Name"] == "18_-9891-h1"]
    assert len(h1_rows) == 1
    assert h1_rows["table_bucket"].iloc[0] == "non_detail_other"
    assert h1_rows["chart3_group"].iloc[0] == "Other_Site"

    # Cross-device known exact golden counts
    mob_cd = ds.box_df[(ds.box_df["Type"] == "mob") & (ds.box_df["table_bucket"] == "cross_device_known")]
    pc_cd = ds.box_df[(ds.box_df["Type"] == "pc") & (ds.box_df["table_bucket"] == "cross_device_known")]
    assert mob_cd["Total View"].sum() == pytest.approx(606716.0)
    assert mob_cd["Total Click"].sum() == pytest.approx(3331.0)
    assert pc_cd["Total View"].sum() == pytest.approx(14777.0)
    assert pc_cd["Total Click"].sum() == pytest.approx(156.0)

    # unmapped_detail contains tn_detail_react_relate (Box phụ ở Detail) and tn_detail_foryou1
    unmapped = ds.box_df[ds.box_df["table_bucket"] == "unmapped_detail"]
    assert set(unmapped["Box Name"].unique()) == {"tn_detail_react_relate", "tn_detail_foryou1"}
    react = unmapped[unmapped["Box Name"] == "tn_detail_react_relate"]
    assert set(react["chart3_group"].unique()) == {"Box phụ ở Detail (boxcate & dòng sự kiện)"}

    # Quality warnings expected on golden: others anomaly (02/11 146,090 user, 24s), null_total_view, boxcate NaN-click
    codes = {iss.code for iss in rep.issues}
    assert "WEB_OTHERS_ANOMALY" in codes
    assert "NULL_TOTAL_VIEW" in codes
    assert "NAN_CLICK_LOW_CTR_BOX" in codes

    # Strict JSON serialization succeeds with allow_nan=False
    parsed_json = json.loads(to_strict_json(rep))
    assert parsed_json["passed"] is True


def test_csv_with_utf8_bom_and_thousands_commas(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames
    w_csv = tmp_path / "web_bom.csv"
    b_csv = tmp_path / "box_bom.csv"

    w_mod = df_web.copy()
    w_mod["Pageview"] = w_mod["Pageview"].map(lambda v: f"{int(v):,}")
    w_mod.to_csv(w_csv, index=False, encoding="utf-8-sig")

    b_mod = df_box.copy()
    b_mod["Total View"] = b_mod["Total View"].map(lambda v: "" if pd.isna(v) else f"{int(v):,}")
    b_mod.to_csv(b_csv, index=False, encoding="utf-8-sig")

    ds = LocalDataProvider(site_cfg, web_files=w_csv, box_files=b_csv).load(latest=True)
    assert ds.quality_report.filtered_web_rows == 28
    assert ds.quality_report.filtered_box_rows == 2753


# ---------------------------------------------------------------------------
# 3. Date Hardening & Period Validation
# ---------------------------------------------------------------------------


def test_date_formats_and_absent_timestamp(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames
    base_origin = pd.Timestamp("1899-12-30")

    # Case A: YYYYMMDD integers & absent Timestamp column
    w_ymd = df_web.copy()
    b_ymd = df_box.drop(columns=["Timestamp"]).copy()
    w_ymd["Date"] = pd.to_datetime(w_ymd["Date"], unit="D", origin=base_origin).dt.strftime("%Y%m%d").astype(int)
    b_ymd["Date"] = pd.to_datetime(b_ymd["Date"], unit="D", origin=base_origin).dt.strftime("%Y%m%d").astype(int)
    wp, bp = _write_pair_xlsx(tmp_path, w_ymd, b_ymd, "w_ymd.xlsx", "b_ymd.xlsx")
    ds_ymd = LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert ds_ymd.period.start_date == date(2026, 11, 2)

    # Case B: ISO strings with +07:00 timezone and dd/mm/yyyy strings
    w_iso = df_web.copy()
    b_ddmm = df_box.drop(columns=["Timestamp"]).copy()
    w_iso["Date"] = pd.to_datetime(w_iso["Date"], unit="D", origin=base_origin).dt.strftime("%Y-%m-%dT08:30:00+07:00")
    b_ddmm["Date"] = pd.to_datetime(b_ddmm["Date"], unit="D", origin=base_origin).dt.strftime("%d/%m/%Y")
    wp2, bp2 = _write_pair_xlsx(tmp_path, w_iso, b_ddmm, "w_iso.xlsx", "b_ddmm.xlsx")
    ds_iso = LocalDataProvider(site_cfg, web_files=wp2, box_files=bp2).load(latest=True)
    assert ds_iso.period.end_date == date(2026, 11, 15)


def test_reject_excel_1904_system_and_timestamp_mismatch(site_cfg, golden_frames, tmp_path):
    # Direct workbook date1904="1" flag is rejected
    bad_1904 = tmp_path / "web_1904.xlsx"
    _make_1904_xlsx(GOLDEN_WEB, bad_1904)
    with pytest.raises(DataQualityError) as exc_info:
        LocalDataProvider(site_cfg, web_files=bad_1904, box_files=GOLDEN_BOX).load(latest=True)
    assert any(i.code == "FILE_READ_OR_1904_ERROR" for i in exc_info.value.report.issues)

    # Serial shifted by 1462 days (1904 epoch) vs Timestamp fails Gate #2
    df_web, df_box = golden_frames
    w_shift = df_web.copy()
    b_shift = df_box.copy()
    w_shift["Date"] = w_shift["Date"] - 1462
    b_shift["Date"] = b_shift["Date"] - 1462
    wp, bp = _write_pair_xlsx(tmp_path, w_shift, b_shift, "w_shift.xlsx", "b_shift.xlsx")
    with pytest.raises(DataQualityError) as exc2:
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert any(i.code == "DATE_TIMESTAMP_MISMATCH" for i in exc2.value.report.issues)


def test_date_out_of_range_fails(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames
    w_bad = df_web.copy()
    w_bad.loc[0, "Date"] = 20180101  # outside [2020..2035]
    wp, bp = _write_pair_xlsx(tmp_path, w_bad, df_box, "w_bad_yr.xlsx", "b_ok.xlsx")
    with pytest.raises(DataQualityError) as exc:
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert any(i.code in {"DATE_PARSE_ERROR", "DATE_OUT_OF_RANGE"} for i in exc.value.report.issues)


def test_period_ignores_filename_and_latest_rolls_back_to_sunday(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames
    # Deliberately misleading filename dates (01/01/2099)
    wp, bp = _write_pair_xlsx(tmp_path, df_web, df_box, "web_01012099_99999999.xlsx", "box_01012099_99999999.xlsx")
    ds = LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert ds.period.start_date == date(2026, 11, 2)
    assert ds.period.end_date == date(2026, 11, 15)

    # Extend dataset through Wednesday 2026-11-18 -> --latest must roll back to Sunday 2026-11-15
    extra_days = [46342, 46343, 46344]  # Mon 16, Tue 17, Wed 18 Nov 2026
    w_ext = [df_web]
    b_ext = [df_box]
    for offset, ser in enumerate(extra_days, start=1):
        w_slice = df_web[df_web["Date"] == 46341].copy()
        w_slice["Date"] = ser
        w_ext.append(w_slice)
        b_slice = df_box[df_box["Date"] == 46341].copy()
        b_slice["Date"] = ser
        b_slice["Timestamp"] = pd.Timestamp("2026-11-15") + pd.Timedelta(days=offset)
        b_ext.append(b_slice)

    wp2, bp2 = _write_pair_xlsx(
        tmp_path, pd.concat(w_ext, ignore_index=True), pd.concat(b_ext, ignore_index=True), "w_wed.xlsx", "b_wed.xlsx"
    )
    ds_wed = LocalDataProvider(site_cfg, web_files=wp2, box_files=bp2).load(latest=True)
    assert ds_wed.period.start_date == date(2026, 11, 2)
    assert ds_wed.period.end_date == date(2026, 11, 15)


def test_period_rejects_invalid_span_non_monday_missing_day_and_out_of_coverage(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames
    # < 14 days
    w_short = df_web[df_web["Date"] <= 46339].copy()
    b_short = df_box[df_box["Date"] <= 46339].copy()
    wp, bp = _write_pair_xlsx(tmp_path, w_short, b_short, "w_short.xlsx", "b_short.xlsx")
    with pytest.raises(PeriodValidationError):
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)

    # Explicit non-14-day span
    with pytest.raises(PeriodValidationError) as e_span:
        LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(date_from="2026-11-02", date_to="2026-11-14")
    assert e_span.value.code == "INVALID_SPAN_DAYS"

    # Explicit 14 days starting Tuesday (not Monday)
    with pytest.raises(PeriodValidationError) as e_tue:
        LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(date_from="2026-11-03", date_to="2026-11-16")
    assert e_tue.value.code == "NOT_MON_TO_SUN"

    # Out-of-coverage requested window
    with pytest.raises(PeriodValidationError) as e_cov:
        LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(date_from="2026-10-19", date_to="2026-11-01")
    assert e_cov.value.code == "MISSING_DATES_IN_WINDOW"
    assert "2026-11-02" in str(e_cov.value)

    # Missing 1 day in the middle (Wednesday 2026-11-04 = 46330)
    w_gap = df_web[df_web["Date"] != 46330].copy()
    b_gap = df_box[df_box["Date"] != 46330].copy()
    wp_g, bp_g = _write_pair_xlsx(tmp_path, w_gap, b_gap, "w_gap.xlsx", "b_gap.xlsx")
    with pytest.raises(PeriodValidationError) as e_gap:
        LocalDataProvider(site_cfg, web_files=wp_g, box_files=bp_g).load(latest=True)
    assert "2026-11-04" in str(e_gap.value)


# ---------------------------------------------------------------------------
# 4. Schema, Aliases, Duplicates & Multi-file Merging
# ---------------------------------------------------------------------------


def test_schema_missing_column_suggests_close_match_and_aliases_work(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames

    # Missing column with typo suggests closest name
    b_typo = df_box.rename(columns={"Total View": "Totl Vew"}).copy()
    wp, bp = _write_pair_xlsx(tmp_path, df_web, b_typo, "w_ok.xlsx", "b_typo.xlsx")
    with pytest.raises(DataQualityError) as exc:
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert exc.value.report.issues[0].code == "MISSING_REQUIRED_COLUMNS"
    assert "Totl Vew" in exc.value.report.issues[0].message

    # Valid aliases + leading/trailing whitespace normalize cleanly
    w_alias = df_web.rename(columns={"Pageview": "  Pageviews  "}).copy()
    b_alias = df_box.rename(columns={"Box Name": " box_name ", "Total View": "Views"}).copy()
    wp2, bp2 = _write_pair_xlsx(tmp_path, w_alias, b_alias, "w_alias.xlsx", "b_alias.xlsx")
    ds = LocalDataProvider(site_cfg, web_files=wp2, box_files=bp2).load(latest=True)
    assert ds.quality_report.filtered_box_rows == 2753


def test_duplicate_key_in_single_file_fails_and_overlapping_files_merge(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames

    # Duplicate key inside one file -> FAIL Gate #3
    w_dup = pd.concat([df_web, df_web.iloc[[0]]], ignore_index=True)
    wp, bp = _write_pair_xlsx(tmp_path, w_dup, df_box, "w_dup.xlsx", "b_ok.xlsx")
    with pytest.raises(DataQualityError) as exc:
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert any(i.code == "DUPLICATE_KEY_IN_FILE" for i in exc.value.report.issues)

    # Overlapping files: W1 + overlap day in file1, W2 + overlap day (updated Pageview) in file2
    w_p1 = df_web[df_web["Date"] <= 46335].copy()
    w_p2 = df_web[df_web["Date"] >= 46335].copy()
    w_p2.loc[w_p2["Type"] == "pc", "Pageview"] = 999999
    p1 = tmp_path / "web_part1.xlsx"
    p2 = tmp_path / "web_part2.xlsx"
    w_p1.to_excel(p1, index=False)
    w_p2.to_excel(p2, index=False)

    ds = LocalDataProvider(site_cfg, web_files=[p1, p2], box_files=GOLDEN_BOX).load(latest=True)
    pc_day_overlap = ds.web_df[(ds.web_df["Type"] == "pc") & (ds.web_df["date_dt"] == date(2026, 11, 9))]
    assert int(pc_day_overlap["Pageview"].iloc[0]) == 999999
    web_infos = [sf for sf in ds.quality_report.source_files if sf.table == "web"]
    assert web_infos[0].overwritten_rows == 3  # 3 Types (pc, mob, others) overwritten for 2026-11-09


# ---------------------------------------------------------------------------
# 5. Gates #4-#8: Sanity, NaN-click, Last Day, Foreign Domain/Type, Other_Site, Unmapped
# ---------------------------------------------------------------------------


def test_gate4_row_sanity_failures_and_warnings(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames

    # Negative Pageview -> FAIL
    w_neg = df_web.copy()
    w_neg.loc[0, "Pageview"] = -10
    wp, bp = _write_pair_xlsx(tmp_path, w_neg, df_box, "w_neg.xlsx", "b_ok.xlsx")
    with pytest.raises(DataQualityError) as exc_neg:
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert any(i.code == "NEGATIVE_WEB_VALUE" for i in exc_neg.value.report.issues)

    # Exit View Rate > 1 -> FAIL
    b_evr = df_box.copy()
    b_evr.loc[0, "Exit View Rate"] = 1.5
    wp2, bp2 = _write_pair_xlsx(tmp_path, df_web, b_evr, "w_ok.xlsx", "b_evr.xlsx")
    with pytest.raises(DataQualityError) as exc_evr:
        LocalDataProvider(site_cfg, web_files=wp2, box_files=bp2).load(latest=True)
    assert any(i.code == "EXIT_VIEW_RATE_GT_1" for i in exc_evr.value.report.issues)

    # Total User Click > Total Click (row 1) & Total Click > Total View (row 2) -> WARN
    b_ineq = df_box.copy()
    pc_stream_idxs = b_ineq.index[(b_ineq["Box Name"] == "tn_detail_stream") & (b_ineq["Type"] == "pc")]
    idx1, idx2 = pc_stream_idxs[0], pc_stream_idxs[1]
    b_ineq.loc[idx1, "Total User Click"] = b_ineq.loc[idx1, "Total Click"] + 100
    b_ineq.loc[idx2, "Total Click"] = b_ineq.loc[idx2, "Total View"] + 50
    wp3, bp3 = _write_pair_xlsx(tmp_path, df_web, b_ineq, "w_ok2.xlsx", "b_ineq.xlsx")
    ds_ineq = LocalDataProvider(site_cfg, web_files=wp3, box_files=bp3).load(latest=True)
    ineq_msgs = [i.message for i in ds_ineq.quality_report.issues if i.code == "ROW_INEQUALITY_WARNING"]
    assert any("Total User Click > Total Click" in m for m in ineq_msgs)
    assert any("Total Click > Total View" in m for m in ineq_msgs)


def test_gate5_nan_click_on_large_box_fails(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames

    # Large core box with Total View >= 1,000 and Total Click = NaN -> FAIL
    b_nan = df_box.copy()
    idx = b_nan.index[(b_nan["Box Name"] == "tn_detail_foryou2_mob_per") & (b_nan["Type"] == "mob")][0]
    b_nan.loc[idx, "Total Click"] = float("nan")
    b_nan.loc[idx, "Total User Click"] = float("nan")
    wp, bp = _write_pair_xlsx(tmp_path, df_web, b_nan, "w_ok.xlsx", "b_nan_big.xlsx")
    with pytest.raises(DataQualityError) as exc:
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert any(i.code == "NAN_CLICK_LARGE_BOX" for i in exc.value.report.issues)


def test_gate6_incomplete_last_day_warn_and_strict_fail(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames
    w_drop = df_web.copy()
    b_drop = df_box.copy()
    # Cut Sunday W2 (46341) PC/Mob Pageview and Detail views to 20% of normal
    w_drop.loc[w_drop["Date"] == 46341, "Pageview"] = (w_drop.loc[w_drop["Date"] == 46341, "Pageview"] * 0.2).astype(int)
    b_drop.loc[b_drop["Date"] == 46341, "Total View"] = b_drop.loc[b_drop["Date"] == 46341, "Total View"] * 0.2
    wp, bp = _write_pair_xlsx(tmp_path, w_drop, b_drop, "w_drop.xlsx", "b_drop.xlsx")

    provider = LocalDataProvider(site_cfg, web_files=wp, box_files=bp)
    ds_warn = provider.load(latest=True, verify_strict=False)
    assert any(i.code == "INCOMPLETE_LAST_DAY" and i.severity == "WARN" for i in ds_warn.quality_report.issues)

    with pytest.raises(DataQualityError) as exc_strict:
        provider.load(latest=True, verify_strict=True)
    assert any(i.code == "INCOMPLETE_LAST_DAY" and i.severity == "FAIL" for i in exc_strict.value.report.issues)


def test_gate7_foreign_domain_unknown_type_and_other_site_warn(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames
    w_mod = df_web.copy()
    b_mod = df_box.copy()

    # Add foreign domain row + unknown device type ('tablet') + large Other_Site prefix ('tn_video_top')
    extra_w = w_mod.iloc[[0, 1]].copy()
    extra_w.iloc[0, w_mod.columns.get_loc("Domain")] = "othernews"
    extra_w.iloc[1, w_mod.columns.get_loc("Type")] = "tablet"
    w_mod = pd.concat([w_mod, extra_w], ignore_index=True)

    extra_b = b_mod.iloc[[0, 1, 2]].copy()
    extra_b.iloc[0, b_mod.columns.get_loc("Domain")] = "othernews"
    extra_b.iloc[1, b_mod.columns.get_loc("Type")] = "tablet"
    extra_b.iloc[2, b_mod.columns.get_loc("Box Name")] = "tn_video_top"
    extra_b.iloc[2, b_mod.columns.get_loc("Type")] = "pc"
    extra_b.iloc[2, b_mod.columns.get_loc("Total View")] = 500000.0
    extra_b.iloc[2, b_mod.columns.get_loc("Total Click")] = 30000.0  # > 2% of PC site clicks
    b_mod = pd.concat([b_mod, extra_b], ignore_index=True)

    wp, bp = _write_pair_xlsx(tmp_path, w_mod, b_mod, "w_g7.xlsx", "b_g7.xlsx")
    ds = LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    codes = {i.code for i in ds.quality_report.issues}
    assert {"FOREIGN_DOMAIN_WEB", "FOREIGN_DOMAIN_BOX", "UNKNOWN_TYPE_WEB", "UNKNOWN_TYPE_BOX", "OTHER_SITE_CLICK_HIGH"} <= codes
    assert "othernews" not in ds.box_df["Domain"].unique()
    assert "tablet" not in ds.box_df["Type"].unique()


def test_gate8_unmapped_detail_warn_and_fail_thresholds(site_cfg, golden_frames, tmp_path):
    df_web, df_box = golden_frames

    # Case 1: unmapped_detail > 3% view on PC -> FAIL
    b_fail_v = df_box.copy()
    extra = b_fail_v[(b_fail_v["Type"] == "pc") & (b_fail_v["Box Name"] == "tn_detail_stream")].iloc[[0]].copy()
    extra["Box Name"] = "tn_detail_foryou3_pc_per"
    extra["Total View"] = 1000000.0  # ~7% of PC detail views
    extra["Total Click"] = 100.0
    b_fail_v = pd.concat([b_fail_v, extra], ignore_index=True)
    wp, bp = _write_pair_xlsx(tmp_path, df_web, b_fail_v, "w_ok.xlsx", "b_unmap_v.xlsx")
    with pytest.raises(DataQualityError) as exc_v:
        LocalDataProvider(site_cfg, web_files=wp, box_files=bp).load(latest=True)
    assert any(i.code == "UNMAPPED_DETAIL_EXCEEDED" for i in exc_v.value.report.issues)

    # Case 2: unmapped_detail <= 3% view (e.g., 0.1% view) but > 2% click on PC -> FAIL
    b_fail_c = df_box.copy()
    extra_c = b_fail_c[(b_fail_c["Type"] == "pc") & (b_fail_c["Box Name"] == "tn_detail_stream")].iloc[[0]].copy()
    extra_c["Box Name"] = "tn_detail_foryou3_pc_per"
    extra_c["Total View"] = 10000.0
    extra_c["Total User View"] = 8000.0
    extra_c["Total Click"] = 6000.0  # > 2% of ~211k PC detail clicks
    extra_c["Total User Click"] = 5000.0
    b_fail_c = pd.concat([b_fail_c, extra_c], ignore_index=True)
    wp2, bp2 = _write_pair_xlsx(tmp_path, df_web, b_fail_c, "w_ok2.xlsx", "b_unmap_c.xlsx")
    with pytest.raises(DataQualityError) as exc_c:
        LocalDataProvider(site_cfg, web_files=wp2, box_files=bp2).load(latest=True)
    assert any(i.code == "UNMAPPED_DETAIL_EXCEEDED" for i in exc_c.value.report.issues)

    # Case 3: unmapped_detail ~1% view and < 2% click -> WARN only
    b_warn = df_box.copy()
    extra_w = b_warn[(b_warn["Type"] == "pc") & (b_warn["Box Name"] == "tn_detail_stream")].iloc[[0]].copy()
    extra_w["Box Name"] = "tn_detail_foryou3_pc_per"
    extra_w["Total View"] = 150000.0  # ~1.1% of PC detail views
    extra_w["Total User View"] = 100000.0
    extra_w["Total Click"] = 500.0  # < 2% clicks
    extra_w["Total User Click"] = 400.0
    b_warn = pd.concat([b_warn, extra_w], ignore_index=True)
    wp3, bp3 = _write_pair_xlsx(tmp_path, df_web, b_warn, "w_ok3.xlsx", "b_unmap_w.xlsx")
    ds_warn = LocalDataProvider(site_cfg, web_files=wp3, box_files=bp3).load(latest=True)
    assert any(i.code == "UNMAPPED_DETAIL_WARN" and i.severity == "WARN" for i in ds_warn.quality_report.issues)
