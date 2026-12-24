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
