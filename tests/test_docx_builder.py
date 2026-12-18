"""Tests for Microsoft Word (.docx) report builder: sections, Landscape KPI tables, RGB colors, charts & manifest."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.shared import RGBColor

from report_agent.data.local_provider import load_site_config, load_slide_spec
from report_agent.orchestrator import PipelineOptions, run_pipeline
from report_agent.render.slide_builder import resolve_kpi_cell_color

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
SLIDE_SPEC_YAML = ROOT / "knowledge" / "slide_spec.yaml"


def _docx_rgb(hex_str: str) -> RGBColor:
    return RGBColor.from_string(hex_str.strip().lstrip("#").upper())


def _collect_all_docx_text(doc: Document) -> str:
    chunks: list[str] = []
    for p in doc.paragraphs:
        if p.text:
            chunks.append(p.text)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    chunks.append(cell.text)
    for sec in doc.sections:
        for p in sec.header.paragraphs:
            if p.text:
                chunks.append(p.text)
        for p in sec.footer.paragraphs:
            if p.text:
                chunks.append(p.text)
    return "\n".join(chunks)


def test_docx_builder_sections_landscape_kpi_colors_charts_and_manifest(tmp_path):
    site_cfg = load_site_config(SITE_YAML)
    deck_spec = load_slide_spec(SLIDE_SPEC_YAML)

    result = run_pipeline(
        PipelineOptions(
            site_id="thanhnien",
            data_dir=GOLDEN_DIR,
            latest=True,
            no_llm=True,
            verify_strict=True,
            output_format="docx",
            out_dir=tmp_path / "out",
        )
    )
    assert result.docx_path is not None and result.docx_path.exists()
    assert result.pptx_path is None
    assert result.audit_result is not None

    doc = Document(str(result.docx_path))

    # 1. Font Segoe UI, A4 geometry (Portrait 8.27x11.69, Landscape 11.69x8.27), Heading 1/2 styles & Header/Footer
    assert doc.styles["Normal"].font.name == "Segoe UI"
    assert doc.styles["Heading 1"].font.name == "Segoe UI"
    assert doc.styles["Heading 2"].font.name == "Segoe UI"
    assert len(doc.sections) == 3
    assert doc.sections[0].orientation == WD_ORIENT.PORTRAIT
    assert abs(doc.sections[0].page_width.inches - 8.27) < 0.02
    assert abs(doc.sections[0].page_height.inches - 11.69) < 0.02
    assert doc.sections[1].orientation == WD_ORIENT.LANDSCAPE
    assert abs(doc.sections[1].page_width.inches - 11.69) < 0.02
    assert abs(doc.sections[1].page_height.inches - 8.27) < 0.02
    assert doc.sections[2].orientation == WD_ORIENT.PORTRAIT
    assert abs(doc.sections[2].page_width.inches - 8.27) < 0.02
    assert abs(doc.sections[2].page_height.inches - 11.69) < 0.02

    h1_texts = [p.text for p in doc.paragraphs if p.style.name == "Heading 1"]
    h2_texts = [p.text for p in doc.paragraphs if p.style.name == "Heading 2"]
    assert len(h1_texts) == 5
    assert all(f"Mục {i} —" in h1_texts[i - 1] for i in range(1, 6))
    assert len(h2_texts) >= 10

    hdr_text = doc.sections[0].header.paragraphs[0].text
    ftr_text = doc.sections[0].footer.paragraphs[0].text
    ftr_xml = doc.sections[0].footer.paragraphs[0]._p.xml
    assert "Báo Thanh Niên" in hdr_text
    assert result.bundle.period.labels.full_label in hdr_text
    assert "Metabase Export" in ftr_text
    assert "PAGE" in ftr_xml and "NUMPAGES" in ftr_xml

    # 2. Cover + 5 clear sections, evidence tags, empty notes, Mobile unknown & zero raw placeholders
    full_text = _collect_all_docx_text(doc)
    for required in (
        "Mục tiêu & Phạm vi Phân tích",
        "Mục 1 —",
        "Mục 2 —",
        "Mục 3 —",
        "Mục 4 —",
        "Mục 5 —",
        "(PC)",
        "(Mob)",
        "[DATA]",
        "[GIẢ THUYẾT LAYOUT]",
        "Không có ghi chú nào được cung cấp",
        "unknown",
    ):
        assert required in full_text, f"Missing expected content in report.docx: {required!r}"

    for forbidden in (
        "{{",
        "}}",
        "TODO",
        "{full_label}",
        "{baseline_headline}",
        "{detail_headline}",
        "{share_headline}",
        "{divergence_headline}",
        ".ipynb",
    ):
        assert forbidden not in full_text, f"Found forbidden token {forbidden!r} in report.docx"

    # 3. Exactly 5 embedded PNG charts
    assert len(doc.inline_shapes) == 5

    # 4. Tables: 2 KPI tables (12 columns each, 9 PC rows, 10 Mob rows) + 1 Manifest table
    assert len(doc.tables) == 3
    pal = deck_spec.palette
    thr = site_cfg.thresholds
    expected_headers = [c.header for c in deck_spec.slides[8].tables[0].columns]
    assert len(expected_headers) == 12

    for tbl_idx, dev, exp_data_rows, spec_slide_idx in ((0, "pc", 9, 8), (1, "mob", 10, 9)):
        tbl = doc.tables[tbl_idx]
        assert len(tbl.columns) == 12
        assert len(tbl.rows) == exp_data_rows + 1
        actual_headers = [tbl.cell(0, c).text.strip() for c in range(12)]
        assert actual_headers == expected_headers

        dev_rows = [r for r in result.bundle.kpi_rows if r.device == dev and r.show_in_kpi_table]
        assert len(dev_rows) == exp_data_rows
        col_specs = deck_spec.slides[spec_slide_idx].tables[0].columns

        for r_idx, kpi_row in enumerate(dev_rows, start=1):
            for c_idx, col_spec in enumerate(col_specs):
                cell = tbl.cell(r_idx, c_idx)
                runs = cell.paragraphs[0].runs
                assert len(runs) == 1
                assert runs[0].font.name == "Segoe UI"
                exp_hex = resolve_kpi_cell_color(col_spec.key, kpi_row, thr, pal)
                assert runs[0].font.color.rgb == _docx_rgb(exp_hex), (
                    f"DOCX table {dev} row {kpi_row.box_id} col {col_spec.key} "
                    f"color {runs[0].font.color.rgb} != expected {exp_hex}"
                )

    # Mobile Cross-device row is gray (#6C757D) italic across all 12 columns
    mob_tbl = doc.tables[1]
    last_row_idx = len(mob_tbl.rows) - 1
    assert mob_tbl.cell(last_row_idx, 0).text.strip() == "Cross-device (đã biết)"
    for c_idx in range(12):
        run = mob_tbl.cell(last_row_idx, c_idx).paragraphs[0].runs[0]
        assert run.font.color.rgb == _docx_rgb("#6C757D")
        assert run.font.italic is True

    # 5. Mục 5 Manifest table contains run_manifest.json fields & charts/ path for Canva
    man_tbl = doc.tables[2]
    assert len(man_tbl.columns) == 2
    man_text = "\n".join(cell.text for row in man_tbl.rows for cell in row.cells)
    manifest = json.loads((result.audit_result.audit_dir / "run_manifest.json").read_text(encoding="utf-8"))
    for sf in manifest["source_files"]:
        assert sf["filename"] in man_text
        assert sf["sha256"][:12] in man_text
    assert manifest["period"]["labels"]["w1_label"] in man_text
    assert manifest["period"]["labels"]["w2_label"] in man_text
    assert manifest["config_hashes"]["layout_version"] in man_text
    assert manifest["config_hashes"]["site_yaml"][:12] in man_text
    assert manifest["narrative_source"] in man_text
    assert "5 overrides" in man_text
    assert "cross_device_known" in man_text
    assert "unmapped_detail" in man_text
    assert "Other_Site" in man_text
    assert str(manifest["audit_dir"]) in man_text
    assert str(result.charts_result.output_dir) in man_text

    # 6. B1: UI Layout PC bullet uses Vietnamese display_name instead of raw box_id/role
    ui_pc_paras = [p.text for p in doc.paragraphs if "Sơ đồ UI PC (verified" in p.text or "Tầng dưới PC:" in p.text]
    assert ui_pc_paras
    ui_pc_txt = "\n".join(ui_pc_paras)
    assert "Tin liên quan (BTV)" in ui_pc_txt
    assert "Tin liên quan (ALG)" in ui_pc_txt
    assert "related_btv" not in ui_pc_txt
    assert "related_alg" not in ui_pc_txt
    assert "boxcate_1_13" not in ui_pc_txt
