"""Tests for Step 1 (P0): raw_inspector.py."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import openpyxl
import pytest

from report_agent.data.raw_inspector import inspect_unstructured_files


def _write_1904_xlsx(path: Path) -> None:
    """Create a minimal .xlsx workbook with workbookPr date1904='1'."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["Ngày", "Lượt xem"])
    ws.append(["2026-01-01", 100])
    wb.save(path)

    # Patch xl/workbook.xml to set date1904="1"
    temp_path = path.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                xml_text = data.decode("utf-8")
                if "<workbookPr" in xml_text:
                    xml_text = xml_text.replace("<workbookPr", '<workbookPr date1904="1"', 1)
                else:
                    xml_text = xml_text.replace(
                        "</workbook>", '<workbookPr date1904="1"/></workbook>', 1
                    )
                data = xml_text.encode("utf-8")
            zout.writestr(item, data)
    temp_path.replace(path)


def test_inspect_xlsx_multi_sheet_with_junk_header_rows(tmp_path: Path) -> None:
    """XLSX with 2 sheets, 2 junk title rows above header, and non-ThanhNien columns."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    xlsx_path = data_root / "new_site_export.xlsx"

    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "WebOverview"
    ws1.append(["BÁO CÁO TUẦN 48"])
    ws1.append(["Nguồn: Hệ thống Analytics nội bộ"])
    ws1.append(["Ngay", "Nen tang", "Trang", "Luot xem", "Ty le thoat"])
    for i in range(7):
        ws1.append([f"2026-12-0{i+1}", "Desktop" if i % 2 == 0 else "Mobile Web", "tuoitre.vn", 1000 + i * 100, 35.5 + i])

    ws2 = wb.create_sheet("BoxOverview")
    ws2.append(["THỐNG KÊ BOX"])
    ws2.append(["Xuất ngày 2026-12-08"])
    ws2.append(["Ngay", "Ten Box", "Click"])
    ws2.append(["2026-12-01", "Tin moi", 120])
    ws2.append(["2026-12-02", "Tin nong", 240])
    wb.save(xlsx_path)

    result = inspect_unstructured_files(data_root=data_root, files=["new_site_export.xlsx"])
    # Ensure entire payload is JSON-serializable
    json.dumps(result, ensure_ascii=False)

    assert result["file_count"] == 1
    profiles = result["profiles"]
    assert len(profiles) == 2

    p1 = profiles[0]
    assert p1["sheet_name"] == "WebOverview"
    assert p1["sheet_names"] == ["WebOverview", "BoxOverview"]
    assert p1["header_row"] == 2
    assert p1["row_count"] == 7
    assert [c["name"] for c in p1["columns"]] == [
        "Ngay",
        "Nen tang",
        "Trang",
        "Luot xem",
        "Ty le thoat",
    ]
    assert len(p1["sample_rows"]) == 5
    assert p1["distinct_values"]["Nen tang"] == ["Desktop", "Mobile Web"]
    assert p1["numeric_stats"]["Luot xem"]["min"] == 1000.0
    assert p1["numeric_stats"]["Luot xem"]["max"] == 1600.0
    assert p1["numeric_stats"]["Luot xem"]["p50"] == 1300.0

    p2 = profiles[1]
    assert p2["sheet_name"] == "BoxOverview"
    assert p2["sheet_names"] == ["WebOverview", "BoxOverview"]
    assert p2["header_row"] == 2
    assert p2["row_count"] == 2


def test_inspect_csv_semicolon_vietnamese_columns(tmp_path: Path) -> None:
    """CSV delimited by ';' with Vietnamese columns, distinct_values, and numeric_stats."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    csv_path = data_root / "bao_moi.csv"
    csv_content = "\n".join(
        [
            "Ngày;Nền tảng;Lượt xem;Lượt nhấn;Tỷ lệ thoát",
            "2026-12-01;Desktop;1000;50;35.4",
            "2026-12-02;Mobile Web;2000;120;42.0",
            "2026-12-03;Desktop;3000;150;30.0",
        ]
    )
    csv_path.write_text(csv_content, encoding="utf-8-sig")

    result = inspect_unstructured_files(data_root=data_root, files=["bao_moi.csv"])
    json.dumps(result, ensure_ascii=False)

    assert len(result["profiles"]) == 1
    profile = result["profiles"][0]
    assert profile["sheet_name"] is None
    assert profile["header_row"] == 0
    assert profile["row_count"] == 3
    assert profile["distinct_values"]["Nền tảng"] == ["Desktop", "Mobile Web"]
    assert profile["numeric_stats"]["Lượt xem"] == {
        "min": 1000.0,
        "max": 3000.0,
        "p50": 2000.0,
    }
    assert profile["numeric_stats"]["Tỷ lệ thoát"] == {
        "min": 30.0,
        "max": 42.0,
        "p50": 35.4,
    }
    col_types = {c["name"]: c["inferred_type"] for c in profile["columns"]}
    assert col_types["Ngày"] == "date_like"
    assert col_types["Nền tảng"] == "string"
    assert col_types["Lượt xem"] == "numeric"
    assert col_types["Tỷ lệ thoát"] == "numeric"


def test_reject_path_traversal_outside_data_root(tmp_path: Path) -> None:
    """Path traversal ('../outside.csv') must be rejected."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    outside_file = tmp_path / "outside.csv"
    outside_file.write_text("col\n1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="ngoài thư mục"):
        inspect_unstructured_files(data_root=data_root, files=["../outside.csv"])


def test_reject_xlsx_date1904(tmp_path: Path) -> None:
    """XLSX workbooks with date1904=1 must be rejected."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    bad_xlsx = data_root / "mac_1904.xlsx"
    _write_1904_xlsx(bad_xlsx)

    with pytest.raises(ValueError, match="date1904"):
        inspect_unstructured_files(data_root=data_root, files=["mac_1904.xlsx"])


# ---------------------------------------------------------------------------
# Step 2 (P0): RawTransformSpec + transform.py tests
# ---------------------------------------------------------------------------

from report_agent.schemas import (
    AggregateSpec,
    ComputedColumnRule,
    RawTransformSpec,
    TableSourceSpec,
    TableTransformSpec,
)
from report_agent.store.transform import (
    compile_expr_to_sql,
    execute_transform,
    preview_transform,
)


def test_case1_csv_semicolon_vietnamese_and_exit_rate_scale(tmp_path: Path) -> None:
    """Case 1: ';' CSV with Vietnamese cols, Desktop/Mobile Web -> pc/mob, 35.4 -> 0.354, 100% reconcile."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    csv_path = data_root / "bao_moi_box.csv"
    csv_content = "\n".join(
        [
            "Ngày;Tên miền;Tên Box;Nền tảng;Lượt xem;User xem;Lượt nhấn;User nhấn;Tỷ lệ thoát;Click Depth",
            "2026-12-01;tuoitre.vn;box_top;Desktop;1000;800;50;40;35.4;1.5",
            "2026-12-01;tuoitre.vn;box_top;Mobile Web;2000;1500;120;100;42.0;2.0",
            "2026-12-02;tuoitre.vn;box_top;Desktop;3000;2200;150;120;30.0;1.8",
        ]
    )
    csv_path.write_text(csv_content, encoding="utf-8-sig")

    spec = RawTransformSpec(
        site_id="tuoitre",
        version=1,
        description="CSV tiếng Việt phân tách bằng ;",
        box_rec=TableTransformSpec(
            source=TableSourceSpec(files=["bao_moi_box.csv"], delimiter=";"),
            column_map={
                "Ngày": "Date",
                "Tên miền": "Domain",
                "Tên Box": "Box Name",
                "Nền tảng": "Type",
                "Lượt xem": "Total View",
                "User xem": "Total User View",
                "Lượt nhấn": "Total Click",
                "User nhấn": "Total User Click",
                "Tỷ lệ thoát": "Exit View Rate",
                "Click Depth": "Click Depth Avg",
            },
            value_maps={"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
            case_insensitive=True,
            computed_columns=[
                ComputedColumnRule(target_col="Exit View Rate", expr='"Exit View Rate" / 100.0')
            ],
        ),
    )

    res = execute_transform(spec, data_root=data_root)
    report = res.report
    assert report.ok is True, report.errors
    assert report.box_rec is not None
    assert report.box_rec.rows_in == 3
    assert report.box_rec.rows_out == 3
    assert report.box_rec.reconciliation["reconciliation_ok"] is True
    assert report.box_rec.reconciliation["metric_checks"]["Total View"]["pre_total"] == 6000.0
    assert report.box_rec.reconciliation["metric_checks"]["Total View"]["post_total"] == 6000.0
    assert report.box_rec.reconciliation["metric_checks"]["Total Click"]["pre_total"] == 320.0
    assert report.box_rec.reconciliation["metric_checks"]["Total Click"]["post_total"] == 320.0
    assert "bao_moi_box.csv" in res.source_shas
    assert len(res.source_shas["bao_moi_box.csv"]) == 64

    df = res.box_df
    assert df is not None
    assert set(df["Type"].tolist()) == {"pc", "mob"}
    evr_vals = sorted(round(float(v), 4) for v in df["Exit View Rate"].tolist())
    assert evr_vals == [0.3, 0.354, 0.42]
    # Ensure JSON serializable
    json.dumps(report.to_dict(), ensure_ascii=False)


def test_case2_xlsx_two_sheets_multi_domain_and_junk_rows(tmp_path: Path) -> None:
    """Case 2: 1 .xlsx with 2 sheets, 2 junk title rows, mixed domains -> filter tuoitre.vn & split cleanly."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    xlsx_path = data_root / "multi_domain.xlsx"

    wb = openpyxl.Workbook()
    ws_web = wb.active
    ws_web.title = "WebOverview"
    ws_web.append(["BÁO CÁO TUẦN 49"])
    ws_web.append(["Dữ liệu thô tổng hợp"])
    ws_web.append(["Date", "Domain", "Platform", "Total User", "Pageview", "Duration"])
    ws_web.append(["2026-12-01", "tuoitre.vn", "Desktop", 500, 1200, 120])
    ws_web.append(["2026-12-01", "thanhnien.vn", "Desktop", 900, 2500, 140])
    ws_web.append(["2026-12-01", "tuoitre.vn", "Mobile", 700, 1800, 95])

    ws_box = wb.create_sheet("BoxOverview")
    ws_box.append(["THỐNG KÊ BOX"])
    ws_box.append(["Xuất từ hệ thống"])
    ws_box.append(
        [
            "Date",
            "Domain",
            "Box Name",
            "Platform",
            "Total View",
            "Total User View",
            "Total Click",
            "Total User Click",
            "Exit View Rate",
            "Click Depth Avg",
        ]
    )
    ws_box.append(["2026-12-01", "tuoitre.vn", "box_a", "Desktop", 1000, 800, 100, 80, 0.25, 1.5])
    ws_box.append(["2026-12-01", "thanhnien.vn", "box_a", "Desktop", 4000, 3000, 400, 300, 0.30, 1.2])
    wb.save(xlsx_path)

    spec = RawTransformSpec(
        site_id="tuoitre",
        website=TableTransformSpec(
            source=TableSourceSpec(files=["multi_domain.xlsx"], sheet_name="WebOverview", header_row=2),
            filters=["Domain = 'tuoitre.vn'"],
            column_map={"Platform": "Type"},
            value_maps={"Type": {"Desktop": "pc", "Mobile": "mob"}},
        ),
        box_rec=TableTransformSpec(
            source=TableSourceSpec(files=["multi_domain.xlsx"], sheet_name="BoxOverview", header_row=2),
            filters=["Domain = 'tuoitre.vn'"],
            column_map={"Platform": "Type"},
            value_maps={"Type": {"Desktop": "pc", "Mobile": "mob"}},
        ),
    )

    res = execute_transform(spec, data_root=data_root)
    assert res.report.ok is True, res.report.errors
    assert res.website_df is not None
    assert res.box_df is not None

    assert len(res.website_df) == 2
    assert set(res.website_df["Domain"].tolist()) == {"tuoitre.vn"}
    assert res.website_df["Pageview"].sum() == 3000
    assert res.report.website is not None
    assert res.report.website.rows_in == 3
    assert res.report.website.rows_after_filter == 2
    assert res.report.website.reconciliation["reconciliation_ok"] is True

    assert len(res.box_df) == 1
    assert set(res.box_df["Domain"].tolist()) == {"tuoitre.vn"}
    assert res.box_df["Total View"].sum() == 1000
    assert res.report.box_rec is not None
    assert res.report.box_rec.rows_in == 2
    assert res.report.box_rec.rows_after_filter == 1


def test_case3_hourly_aggregate_weighted_avg(tmp_path: Path) -> None:
    """Case 3: Hourly rows (24 rows/day) aggregated to daily with weighted avg Exit View Rate."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    csv_path = data_root / "hourly_box.csv"

    rows = ["Date,Domain,Box Name,Type,Total View,Total User View,Total Click,Total User Click,Exit View Rate,Click Depth Avg"]
    expected_num = 0.0
    expected_den = 0.0
    expected_clicks = 0
    for h in range(24):
        views = 100 + h * 10
        clicks = 10 + h
        evr = 0.1 + (h * 0.01)
        expected_num += views * evr
        expected_den += views
        expected_clicks += clicks
        rows.append(f"2026-12-01,tuoitre.vn,box_home,pc,{views},{views // 2},{clicks},{clicks // 2},{evr:.4f},1.5")
    csv_path.write_text("\n".join(rows), encoding="utf-8")

    spec = RawTransformSpec(
        site_id="tuoitre",
        box_rec=TableTransformSpec(
            source=TableSourceSpec(files=["hourly_box.csv"]),
            aggregate=AggregateSpec(
                enabled=True,
                sum_cols=["Total View", "Total User View", "Total Click", "Total User Click"],
                weighted_avg_cols={"Exit View Rate": "Total View", "Click Depth Avg": "Total Click"},
            ),
        ),
    )

    res = execute_transform(spec, data_root=data_root)
    assert res.report.ok is True, res.report.errors
    assert res.box_df is not None
    assert len(res.box_df) == 1
    row = res.box_df.iloc[0]
    assert pytest.approx(float(row["Total View"]), rel=1e-6) == expected_den
    assert pytest.approx(float(row["Total Click"]), rel=1e-6) == float(expected_clicks)
    assert pytest.approx(float(row["Exit View Rate"]), rel=1e-6) == expected_num / expected_den
    assert res.report.box_rec is not None
    assert res.report.box_rec.rows_in == 24
    assert res.report.box_rec.rows_out == 1
    assert res.report.box_rec.reconciliation["reconciliation_ok"] is True


def test_case4_security_sql_injection_and_post_conditions(tmp_path: Path) -> None:
    """Case 4: Block SQL injection, Exit View Rate > 1.0, empty table, unmapped Type, and safe div-by-zero."""
    # 4a. SQL injection vectors in AST-to-SQL compiler
    cols = ["Domain", "Type", "clicks", "views"]
    for bad_expr in [
        "SELECT * FROM users",
        "Domain = 'a'; DROP TABLE x",
        "read_csv('/etc/passwd')",
        "Domain = 'a' -- comment",
        "Domain = 'a' UNION SELECT 'b'",
    ]:
        with pytest.raises(ValueError):
            compile_expr_to_sql(bad_expr, cols)

    # Safe division wraps denominator with NULLIF(..., 0)
    div_sql = compile_expr_to_sql("clicks / views", cols)
    assert "NULLIF" in div_sql

    # 4b. Exit View Rate > 1.0 must fail preview
    data_root = tmp_path / "data"
    data_root.mkdir()
    bad_evr_csv = data_root / "bad_evr.csv"
    bad_evr_csv.write_text(
        "Date,Domain,Box Name,Type,Total View,Total User View,Total Click,Total User Click,Exit View Rate,Click Depth Avg\n"
        "2026-12-01,tuoitre.vn,box_a,pc,100,80,10,8,35.4,1.5\n",
        encoding="utf-8",
    )
    bad_evr_spec = RawTransformSpec(
        site_id="tuoitre",
        box_rec=TableTransformSpec(source=TableSourceSpec(files=["bad_evr.csv"])),
    )
    evr_report = preview_transform(bad_evr_spec, data_root=data_root)
    assert evr_report.ok is False
    assert any("Exit View Rate" in e for e in evr_report.errors)

    # 4c. Unmapped Type must fail and report dropped_unknown_type_rows & values
    bad_type_csv = data_root / "bad_type.csv"
    bad_type_csv.write_text(
        "Date,Domain,Type,Total User,Pageview,Duration\n"
        "2026-12-01,tuoitre.vn,SmartTV,100,200,30\n",
        encoding="utf-8",
    )
    bad_type_spec = RawTransformSpec(
        site_id="tuoitre",
        website=TableTransformSpec(source=TableSourceSpec(files=["bad_type.csv"])),
    )
    type_report = preview_transform(bad_type_spec, data_root=data_root)
    assert type_report.ok is False
    assert type_report.website is not None
    assert type_report.website.dropped_unknown_type_rows == 1
    assert type_report.website.dropped_unknown_types == ["SmartTV"]

    # 4d. Division by zero in computed_columns must not crash
    div0_csv = data_root / "div0.csv"
    div0_csv.write_text(
        "Date,Domain,Box Name,Type,Total View,Total User View,Total Click,Total User Click,Exit View Rate,Click Depth Avg\n"
        "2026-12-01,tuoitre.vn,box_a,pc,0,0,0,0,0.0,0.0\n",
        encoding="utf-8",
    )
    div0_spec = RawTransformSpec(
        site_id="tuoitre",
        box_rec=TableTransformSpec(
            source=TableSourceSpec(files=["div0.csv"]),
            computed_columns=[
                ComputedColumnRule(target_col="Exit View Rate", expr='"Total Click" / "Total View"')
            ],
        ),
    )
    div0_report = preview_transform(div0_spec, data_root=data_root)
    assert div0_report.ok is True, div0_report.errors

    # 4e. Empty table after filter must fail
    empty_spec = RawTransformSpec(
        site_id="tuoitre",
        box_rec=TableTransformSpec(
            source=TableSourceSpec(files=["div0.csv"]),
            filters=["Domain = 'nonexistent.vn'"],
        ),
    )
    empty_report = preview_transform(empty_spec, data_root=data_root)
    assert empty_report.ok is False
    assert any("rỗng" in e for e in empty_report.errors)


# ---------------------------------------------------------------------------
# Step 3 (P1): store/scaffold.py, YAML recipe, and ingest_to_csv integration
# ---------------------------------------------------------------------------


def _write_custom_partner_xlsx(path: Path, dates: list[str], pv_base: float, view_base: float) -> None:
    """Create a non-standard 2-sheet XLSX with junk title rows and non-*_detail_* box names."""
    wb = openpyxl.Workbook()
    ws_web = wb.active
    ws_web.title = "WebOverview"
    ws_web.append(["BÁO CÁO ĐỐI TÁC"])
    ws_web.append(["Không theo chuẩn Thanh Niên"])
    ws_web.append(["Ngay", "Nen tang", "Nguoi dung", "Luot xem", "Thoi luong"])
    for i, d in enumerate(dates):
        ws_web.append([d, "Desktop", 100 + i, pv_base + i * 10, 45.0])
        ws_web.append([d, "Mobile Web", 200 + i, (pv_base + i * 10) * 2, 35.0])

    ws_box = wb.create_sheet("BoxOverview")
    ws_box.append(["THỐNG KÊ BOX ĐỐI TÁC"])
    ws_box.append(["Định dạng Exit Pct 0-100"])
    ws_box.append(
        [
            "Ngay",
            "Ten box",
            "Nen tang",
            "Xem",
            "User Xem",
            "Click",
            "User Click",
            "Exit Pct",
            "Depth",
        ]
    )
    for i, d in enumerate(dates):
        ws_box.append([d, "news_related_pc", "Desktop", view_base + i * 5, 50 + i, 20 + i, 15 + i, 35.0, 1.5])
        ws_box.append([d, "article_foryou_mob", "Mobile Web", (view_base + i * 5) * 2, 80 + i, 40 + i, 30 + i, 42.5, 1.8])
    wb.save(path)


def test_step3_e2e_transform_scaffold_and_ingest(tmp_path: Path) -> None:
    """End-to-end: non-standard XLSX + YAML recipe -> build_scaffold_config_dict -> ingest_to_csv."""
    import pandas as pd
    import yaml

    from report_agent.schemas import SiteConfig
    from report_agent.store.ingest import ingest_to_csv
    from report_agent.store.scaffold import build_scaffold_config_dict
    from report_agent.store.transform import execute_transform

    data_root = tmp_path / "data"
    site_dir = data_root / "newbao"
    site_dir.mkdir(parents=True)
    store_root = tmp_path / "store"
    recipes_dir = tmp_path / "knowledge" / "transforms"
    recipes_dir.mkdir(parents=True)

    xlsx_path = site_dir / "partner_export.xlsx"
    w1_dates = ["2026-12-01", "2026-12-02"]
    _write_custom_partner_xlsx(xlsx_path, w1_dates, pv_base=1000.0, view_base=500.0)

    recipe_dict = {
        "site_id": "newbao",
        "version": 1,
        "description": "Recipe test cho đầu báo mới newbao",
        "website": {
            "source": {
                "files": ["newbao/partner_export.xlsx"],
                "sheet_name": "WebOverview",
                "header_row": 2,
            },
            "column_map": {
                "Ngay": "Date",
                "Nen tang": "Type",
                "Nguoi dung": "Total User",
                "Luot xem": "Pageview",
                "Thoi luong": "Duration",
            },
            "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
            "defaults": {"Domain": "newbao.vn"},
        },
        "box_rec": {
            "source": {
                "files": ["newbao/partner_export.xlsx"],
                "sheet_name": "BoxOverview",
                "header_row": 2,
            },
            "column_map": {
                "Ngay": "Date",
                "Ten box": "Box Name",
                "Nen tang": "Type",
                "Xem": "Total View",
                "User Xem": "Total User View",
                "Click": "Total Click",
                "User Click": "Total User Click",
                "Exit Pct": "Exit View Rate",
                "Depth": "Click Depth Avg",
            },
            "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
            "computed_columns": [
                {"target_col": "Exit View Rate", "expr": '"Exit View Rate" / 100.0'}
            ],
            "defaults": {"Domain": "newbao.vn"},
        },
    }
    recipe_path = recipes_dir / "newbao.yaml"
    recipe_path.write_text(yaml.safe_dump(recipe_dict, allow_unicode=True, sort_keys=False), encoding="utf-8")

    spec = RawTransformSpec.model_validate(yaml.safe_load(recipe_path.read_text(encoding="utf-8")))
    tx_res = execute_transform(spec, data_root=data_root)
    assert tx_res.report.ok is True, tx_res.report.errors

    # Non-*_detail_* boxes: supply multiple detail_patterns hints
    cfg_dict = build_scaffold_config_dict(
        "newbao",
        website_df=tx_res.website_df,
        box_df=tx_res.box_df,
        display_name="Báo Mới",
        detail_patterns=["^news_.*$", "^article_.*$"],
        transform_spec=spec,
    )
    site_cfg = SiteConfig.model_validate(cfg_dict)
    assert site_cfg.metadata.domain_values == ["newbao.vn"]
    assert len(site_cfg.registry.boxes) == 2

    # Ingest using explicit YAML recipe path
    report = ingest_to_csv(
        "newbao",
        store_root=store_root,
        site_config=site_cfg,
        allowed_data_root=data_root,
        transform_spec=recipe_path,
        stage_debug_csv=False,
    )
    assert report.transform_applied is True
    assert report.reconciliation_summary is not None
    assert report.reconciliation_summary["ok"] is True
    assert report.box_rows_ingested == 4
    assert report.site_rows_ingested == 4
    assert report.unmapped_box_names == []
    assert not (data_root / "_staged").exists()

    box_csv = pd.read_csv(Path(report.box_daily_path))
    site_csv = pd.read_csv(Path(report.site_daily_path))
    assert site_csv["pageviews"].sum() == pytest.approx(6030.0)
    assert box_csv["views"].sum() == pytest.approx(3015.0)
    assert box_csv["clicks"].sum() == pytest.approx(122.0)
    assert box_csv["exit_view_rate"].max() == pytest.approx(0.425)


def test_step3_rerun_week2_deterministic_no_staged_dir(tmp_path: Path) -> None:
    """Re-running week 2 with a new file in the same format is 100% deterministic and creates no _staged/."""
    import pandas as pd
    import yaml

    from report_agent.schemas import SiteConfig
    from report_agent.store.ingest import ingest_to_csv
    from report_agent.store.scaffold import build_scaffold_config_dict
    from report_agent.store.transform import execute_transform

    data_root = tmp_path / "data"
    site_dir = data_root / "newbao"
    site_dir.mkdir(parents=True)
    store_root = tmp_path / "store"

    # Week 1
    export_path = site_dir / "partner_export.xlsx"
    _write_custom_partner_xlsx(export_path, ["2026-12-01", "2026-12-02"], pv_base=1000.0, view_base=500.0)

    spec = RawTransformSpec.model_validate(
        {
            "site_id": "newbao",
            "version": 1,
            "website": {
                "source": {"files": ["newbao/partner_export.xlsx"], "sheet_name": "WebOverview", "header_row": 2},
                "column_map": {
                    "Ngay": "Date",
                    "Nen tang": "Type",
                    "Nguoi dung": "Total User",
                    "Luot xem": "Pageview",
                    "Thoi luong": "Duration",
                },
                "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
                "defaults": {"Domain": "newbao.vn"},
            },
            "box_rec": {
                "source": {"files": ["newbao/partner_export.xlsx"], "sheet_name": "BoxOverview", "header_row": 2},
                "column_map": {
                    "Ngay": "Date",
                    "Ten box": "Box Name",
                    "Nen tang": "Type",
                    "Xem": "Total View",
                    "User Xem": "Total User View",
                    "Click": "Total Click",
                    "User Click": "Total User Click",
                    "Exit Pct": "Exit View Rate",
                    "Depth": "Click Depth Avg",
                },
                "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
                "computed_columns": [{"target_col": "Exit View Rate", "expr": '"Exit View Rate" / 100.0'}],
                "defaults": {"Domain": "newbao.vn"},
            },
        }
    )

    tx1 = execute_transform(spec, data_root=data_root)
    cfg = SiteConfig.model_validate(
        build_scaffold_config_dict(
            "newbao",
            website_df=tx1.website_df,
            box_df=tx1.box_df,
            detail_patterns=["^news_.*$", "^article_.*$"],
            transform_spec=spec,
        )
    )

    r1 = ingest_to_csv(
        "newbao",
        store_root=store_root,
        site_config=cfg,
        allowed_data_root=data_root,
        transform_spec=spec,
        stage_debug_csv=False,
    )
    assert r1.transform_applied is True
    assert r1.box_rows_total == 4
    assert not (data_root / "_staged").exists()

    # Week 2: replace export file with new week dates (same schema/format)
    _write_custom_partner_xlsx(export_path, ["2026-12-08", "2026-12-09"], pv_base=2000.0, view_base=800.0)

    r2 = ingest_to_csv(
        "newbao",
        store_root=store_root,
        site_config=cfg,
        allowed_data_root=data_root,
        transform_spec=spec,
        stage_debug_csv=False,
    )
    assert r2.transform_applied is True
    assert r2.box_rows_ingested == 4
    assert r2.box_rows_total == 8
    assert r2.site_rows_total == 8
    assert r2.date_min == "2026-12-01"
    assert r2.date_max == "2026-12-09"
    assert not (data_root / "_staged").exists()

    box_csv = pd.read_csv(Path(r2.box_daily_path))
    assert len(box_csv) == 8
    # Verify idempotent re-run on the exact same week 2 file deduplicates cleanly
    r2_dup = ingest_to_csv(
        "newbao",
        store_root=store_root,
        site_config=cfg,
        allowed_data_root=data_root,
        transform_spec=spec,
        stage_debug_csv=False,
    )
    assert r2_dup.box_rows_total == 8
    assert r2_dup.box_rows_deduped == 4
    assert not (data_root / "_staged").exists()
    # Ensure recipe template YAML itself is valid RawTransformSpec
    template_path = Path(__file__).resolve().parents[1] / "knowledge" / "transforms" / "_template.yaml"
    template_spec = RawTransformSpec.model_validate(yaml.safe_load(template_path.read_text(encoding="utf-8")))
    assert template_spec.site_id == "example_site"


# ---------------------------------------------------------------------------
# Step 4 (P1/P2): End-to-End MCP Pipeline (apply_raw_transform -> snapshot -> chart -> memo)
# ---------------------------------------------------------------------------


def test_case5_e2e_mcp_apply_transform_to_verified_memo(monkeypatch, tmp_path: Path) -> None:
    """Case 5 E2E: new site in tmp_path via apply_raw_transform -> build_weekly_snapshot -> plot_chart -> save_memo."""
    from datetime import date, timedelta

    from report_agent import mcp_server
    from report_agent.data import local_provider
    from report_agent.toolkit import compare as toolkit_compare
    from report_agent.toolkit import query as toolkit_query

    # Isolate ROOT_DIR and store root to tmp_path so repo files are never touched
    data_root = tmp_path / "data"
    site_dir = data_root / "newbaoe2e"
    site_dir.mkdir(parents=True)
    store_root = data_root / "store"
    out_dir = tmp_path / "out"
    (tmp_path / "knowledge" / "sites").mkdir(parents=True)
    (tmp_path / "knowledge" / "transforms").mkdir(parents=True)

    monkeypatch.setattr(mcp_server, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(mcp_server, "_DEFAULT_STORE_ROOT", store_root)
    monkeypatch.setattr(local_provider, "ROOT_DIR", tmp_path, raising=False)
    monkeypatch.setattr(toolkit_compare, "_DEFAULT_SITES_DIR", tmp_path / "knowledge" / "sites")
    monkeypatch.setattr(toolkit_query, "ROOT_DIR", tmp_path, raising=False)

    # Create 14 days of non-standard export data (W1: Dec 1-7, W2: Dec 8-14)
    start = date(2026, 12, 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(14)]
    xlsx_path = site_dir / "partner_export.xlsx"
    _write_custom_partner_xlsx(xlsx_path, dates, pv_base=10000.0, view_base=5000.0)

    # 1. inspect_raw_files
    insp = mcp_server.inspect_raw_files(data_dir="data/newbaoe2e")
    assert insp["status"] == "ok", insp
    assert insp["file_count"] == 1
    assert len(insp["profiles"]) == 2

    spec_dict = {
        "site_id": "newbaoe2e",
        "version": 1,
        "description": "E2E test site",
        "website": {
            "source": {
                "files": ["newbaoe2e/partner_export.xlsx"],
                "sheet_name": "WebOverview",
                "header_row": 2,
            },
            "column_map": {
                "Ngay": "Date",
                "Nen tang": "Type",
                "Nguoi dung": "Total User",
                "Luot xem": "Pageview",
                "Thoi luong": "Duration",
            },
            "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
            "defaults": {"Domain": "newbaoe2e.vn"},
        },
        "box_rec": {
            "source": {
                "files": ["newbaoe2e/partner_export.xlsx"],
                "sheet_name": "BoxOverview",
                "header_row": 2,
            },
            "column_map": {
                "Ngay": "Date",
                "Ten box": "Box Name",
                "Nen tang": "Type",
                "Xem": "Total View",
                "User Xem": "Total User View",
                "Click": "Total Click",
                "User Click": "Total User Click",
                "Exit Pct": "Exit View Rate",
                "Depth": "Click Depth Avg",
            },
            "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
            "computed_columns": [
                {"target_col": "Exit View Rate", "expr": '"Exit View Rate" / 100.0'}
            ],
            "defaults": {"Domain": "newbaoe2e.vn"},
        },
    }

    # 2. preview_raw_transform
    prev = mcp_server.preview_raw_transform(spec_dict=spec_dict, site_id="newbaoe2e")
    assert prev["status"] == "ok", prev
    assert prev["ok"] is True

    # 3. apply_raw_transform (saves recipe + scaffolds site yaml + ingests to store)
    applied = mcp_server.apply_raw_transform(
        site_id="newbaoe2e",
        spec_dict=spec_dict,
        save_recipe=True,
        scaffold_site_if_missing=True,
        detail_pattern="^(?:news_.*|article_.*)$",
        auto_ingest=True,
        stage_debug_csv=False,
    )
    assert applied["status"] == "ok", applied
    assert Path(applied["recipe_path"]).exists()
    assert Path(applied["scaffolded_site_yaml"]).exists()
    assert applied["ingest"]["transform_applied"] is True
    assert applied["ingest"]["unmapped_box_names"] == []

    # 4. get_schema(reset_ledger=True) -> build_weekly_snapshot -> plot_chart -> save_memo
    sid = "pytest-case5-e2e"
    schema_res = mcp_server.get_schema(site_id="newbaoe2e", reset_ledger=True, session_id=sid)
    assert schema_res["status"] == "ok", schema_res

    snap_res = mcp_server.build_weekly_snapshot(
        site_id="newbaoe2e",
        a_from="2026-12-01",
        a_to="2026-12-07",
        b_from="2026-12-08",
        b_to="2026-12-14",
        session_id=sid,
    )
    assert snap_res["status"] == "ok", snap_res

    chart_res = mcp_server.plot_chart(
        chart_type="line_trend",
        title="Xu hướng lượt xem theo ngày của site mới",
        site_id="newbaoe2e",
        sql="SELECT date, SUM(views) AS total_views FROM box_daily GROUP BY date ORDER BY date",
        x_field="date",
        y_fields=["total_views"],
        run_id="newbaoe2e_memo_test",
        out_dir=str(out_dir),
        session_id=sid,
    )
    assert chart_res["status"] == "ok", chart_res
    embed = chart_res["data"]["markdown_embed"]

    memo_md = (
        "# Weekly Analyst Memo\n\n"
        "Dữ liệu site mới đã được chuẩn hóa và nạp thành công từ file thô.\n\n"
        f"{embed}\n"
    )
    save_res = mcp_server.save_memo(
        markdown=memo_md,
        site_id="newbaoe2e",
        run_id="newbaoe2e_memo_test",
        export_docx=True,
        out_dir=str(out_dir),
        session_id=sid,
    )
    assert save_res["status"] == "ok", save_res
    assert save_res["export_quality_flag"] == "VERIFIED"
    assert save_res["verify_numbers"]["ok"] is True
    assert Path(save_res["memo_md_path"]).exists()
    assert Path(save_res["memo_docx_path"]).exists()



def test_ingest_explicit_data_dir_overrides_recipe_sources(tmp_path: Path) -> None:
    """Explicit data_dir/web_files must override files hard-coded in the recipe."""
    import pandas as pd

    from report_agent.schemas import SiteConfig
    from report_agent.store.ingest import ingest_to_csv
    from report_agent.store.scaffold import build_scaffold_config_dict
    from report_agent.store.transform import execute_transform

    data_root = tmp_path / "data"
    (data_root / "newbao").mkdir(parents=True)
    (data_root / "newbao_w2").mkdir(parents=True)
    store_root = tmp_path / "store"
    _write_custom_partner_xlsx(data_root / "newbao" / "partner_export.xlsx", ["2026-12-01", "2026-12-02"], 1000.0, 500.0)
    _write_custom_partner_xlsx(data_root / "newbao_w2" / "tuan2_ten_khac.xlsx", ["2026-12-08", "2026-12-09"], 2000.0, 800.0)

    spec = RawTransformSpec.model_validate(
        {
            "site_id": "newbao",
            "website": {
                "source": {"files": ["newbao/partner_export.xlsx"], "sheet_name": "WebOverview", "header_row": 2},
                "column_map": {"Ngay": "Date", "Nen tang": "Type", "Nguoi dung": "Total User", "Luot xem": "Pageview", "Thoi luong": "Duration"},
                "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
                "defaults": {"Domain": "newbao.vn"},
            },
            "box_rec": {
                "source": {"files": ["newbao/partner_export.xlsx"], "sheet_name": "BoxOverview", "header_row": 2},
                "column_map": {"Ngay": "Date", "Ten box": "Box Name", "Nen tang": "Type", "Xem": "Total View", "User Xem": "Total User View", "Click": "Total Click", "User Click": "Total User Click", "Exit Pct": "Exit View Rate", "Depth": "Click Depth Avg"},
                "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
                "computed_columns": [{"target_col": "Exit View Rate", "expr": '"Exit View Rate" / 100.0'}],
                "defaults": {"Domain": "newbao.vn"},
            },
        }
    )
    tx = execute_transform(spec, data_root=data_root)
    cfg = SiteConfig.model_validate(
        build_scaffold_config_dict(
            "newbao", website_df=tx.website_df, box_df=tx.box_df,
            detail_patterns=["^news_.*$", "^article_.*$"], transform_spec=spec,
        )
    )
    r = ingest_to_csv(
        "newbao", store_root=store_root, site_config=cfg, allowed_data_root=data_root,
        transform_spec=spec, data_dir=data_root / "newbao_w2",
    )
    assert r.date_min == "2026-12-08"
    assert r.date_max == "2026-12-09"
    assert r.box_rows_total == 4
    box_csv = pd.read_csv(Path(r.box_daily_path))
    assert set(box_csv["date"]) == {"2026-12-08", "2026-12-09"}

    with pytest.raises(ValueError):
        ingest_to_csv(
            "newbao", store_root=store_root, site_config=cfg, allowed_data_root=data_root,
            transform_spec=spec, data_dir=data_root / "newbao_w2", web_files=["newbao/partner_export.xlsx"],
        )


def test_runner_cli_and_phase0_transform_spec(tmp_path: Path) -> None:
    """AnalystAgentRunner supports --transform CLI flag and Phase 0 ingest via RawTransformSpec."""
    from datetime import date, timedelta

    import yaml

    from report_agent.agent import AnalystAgentRunner, LLMResponse, MockLLMClient
    from report_agent.agent.runner import build_arg_parser
    from report_agent.store.scaffold import build_scaffold_config_dict
    from report_agent.store.transform import execute_transform

    parsed = build_arg_parser().parse_args(
        [
            "--site",
            "newbao",
            "--a-from",
            "2026-12-01",
            "--a-to",
            "2026-12-07",
            "--b-from",
            "2026-12-08",
            "--b-to",
            "2026-12-14",
            "--transform",
            "knowledge/transforms/newbao.yaml",
        ]
    )
    assert parsed.transform == "knowledge/transforms/newbao.yaml"

    data_root = tmp_path / "data"
    site_dir = data_root / "newbaorun"
    site_dir.mkdir(parents=True)
    store_root = data_root / "store"
    sites_dir = tmp_path / "knowledge" / "sites"
    transforms_dir = tmp_path / "knowledge" / "transforms"
    sites_dir.mkdir(parents=True)
    transforms_dir.mkdir(parents=True)

    start = date(2026, 12, 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(14)]
    _write_custom_partner_xlsx(site_dir / "partner_export.xlsx", dates, pv_base=10000.0, view_base=5000.0)

    recipe_dict = {
        "site_id": "newbaorun",
        "version": 1,
        "website": {
            "source": {"files": ["newbaorun/partner_export.xlsx"], "sheet_name": "WebOverview", "header_row": 2},
            "column_map": {"Ngay": "Date", "Nen tang": "Type", "Nguoi dung": "Total User", "Luot xem": "Pageview", "Thoi luong": "Duration"},
            "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
            "defaults": {"Domain": "newbaorun.vn"},
        },
        "box_rec": {
            "source": {"files": ["newbaorun/partner_export.xlsx"], "sheet_name": "BoxOverview", "header_row": 2},
            "column_map": {"Ngay": "Date", "Ten box": "Box Name", "Nen tang": "Type", "Xem": "Total View", "User Xem": "Total User View", "Click": "Total Click", "User Click": "Total User Click", "Exit Pct": "Exit View Rate", "Depth": "Click Depth Avg"},
            "value_maps": {"Type": {"Desktop": "pc", "Mobile Web": "mob"}},
            "computed_columns": [{"target_col": "Exit View Rate", "expr": '"Exit View Rate" / 100.0'}],
            "defaults": {"Domain": "newbaorun.vn"},
        },
    }
    recipe_path = transforms_dir / "newbaorun.yaml"
    recipe_path.write_text(yaml.safe_dump(recipe_dict, allow_unicode=True, sort_keys=False), encoding="utf-8")

    spec = RawTransformSpec.model_validate(recipe_dict)
    tx = execute_transform(spec, data_root=data_root)
    cfg_dict = build_scaffold_config_dict(
        "newbaorun",
        website_df=tx.website_df,
        box_df=tx.box_df,
        detail_patterns=["^news_.*$", "^article_.*$"],
        transform_spec=spec,
    )
    site_cfg_path = sites_dir / "newbaorun.yaml"
    site_cfg_path.write_text(yaml.safe_dump(cfg_dict, allow_unicode=True, sort_keys=False), encoding="utf-8")

    mock_llm = MockLLMClient(
        [
            LLMResponse(content="Hoàn tất điều tra."),
            LLMResponse(content="# Weekly Analyst Memo — Báo newbaorun\n\n## Headline\n- Đã nạp dữ liệu.\n"),
        ]
    )
    runner = AnalystAgentRunner(
        mock_llm,
        store_root=store_root,
        site_config_path=site_cfg_path,
        root_dir=tmp_path,
    )
    outcome = runner.run(
        site_id="newbaorun",
        a_from="2026-12-01",
        a_to="2026-12-07",
        b_from="2026-12-08",
        b_to="2026-12-14",
        out_dir=tmp_path / "out",
        max_turns=1,
        max_revisions=0,
        min_charts=0,
        export_docx=False,
        require_executive_structure=False,
        transform_spec="knowledge/transforms/newbaorun.yaml",
    )
    assert outcome.status == "published", outcome
    assert (store_root / "newbaorun" / "box_daily.csv").exists()
    assert (store_root / "newbaorun" / "site_daily.csv").exists()
    assert any(t.tool_name == "ingest_data" and t.status == "ok" for t in outcome.state.traces)

