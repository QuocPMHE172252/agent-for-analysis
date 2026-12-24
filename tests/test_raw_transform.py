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
