"""Day 6 tests: template_generator, 14-slide slide_builder, 12-col KPI tables, run-level RGB colors & anti-overlap."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Inches

from report_agent.data.local_provider import load_site_config, load_slide_spec
from report_agent.orchestrator import PipelineOptions, run_pipeline
from report_agent.render.slide_builder import (
    _resolve_slide_title,
    estimate_table_height_in,
    resolve_kpi_cell_color,
)
from report_agent.render.template_generator import generate_template, parse_hex_color
from report_agent.schemas import BoxKpiRow

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
SLIDE_SPEC_YAML = ROOT / "knowledge" / "slide_spec.yaml"

EMU_PER_INCH = 914400.0


def _collect_all_text(slide) -> str:
    chunks: list[str] = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            chunks.append(shape.text_frame.text)
        if shape.has_table:
            for row in shape.table.rows:
                for cell in row.cells:
                    chunks.append(cell.text_frame.text)
    return "\n".join(chunks)


def _find_shape(slide, name: str):
    return next((s for s in slide.shapes if s.name == name), None)


def _dummy_kpi_row(**overrides) -> BoxKpiRow:
    base = {
        "device": "pc",
        "box_id": "test_box",
        "display_name": "Box Test",
        "table_bucket": "test_box",
        "view_per_day": 1000.0,
        "view_share_pct": 10.0,
        "user_box_days_view_per_day": 800.0,
        "click_per_day": 100.0,
        "click_wow_pct": 1.0,
        "ctr_pct": 2.5,
        "ctp_pct": 11.0,
        "ctp_wow_pct": 1.0,
        "exit_view_pct": 20.0,
        "click_depth": 2.5,
        "tier": "Đạt ngưỡng",
        "verdict": "Tốt",
        "eligible_for_wow": True,
    }
    base.update(overrides)
    return BoxKpiRow(**base)


def test_template_generator_creates_14_slides_16_9_within_bounds(tmp_path):
    deck_spec = load_slide_spec(SLIDE_SPEC_YAML)
    tpl_path = tmp_path / "template.pptx"
    out = generate_template(deck_spec=deck_spec, output_path=tpl_path)
    assert out.exists() and out.stat().st_size > 10_000

    prs = Presentation(str(out))
    assert len(prs.slides) == 14
    assert prs.slide_width == pytest.approx(Inches(13.333), abs=2000)
    assert prs.slide_height == pytest.approx(Inches(7.5), abs=2000)

    max_w = prs.slide_width + 2000
    max_h = prs.slide_height + 2000
    for s_idx, slide in enumerate(prs.slides, start=1):
        txt = _collect_all_text(slide)
        assert "{{" not in txt and "}}" not in txt and "TODO" not in txt
        for shape in slide.shapes:
            assert shape.left >= 0, f"Slide {s_idx} {shape.name} left < 0"
            assert shape.top >= 0, f"Slide {s_idx} {shape.name} top < 0"
            assert shape.left + shape.width <= max_w, f"Slide {s_idx} {shape.name} exceeds width"
            assert shape.top + shape.height <= max_h, f"Slide {s_idx} {shape.name} exceeds height"


def test_resolve_kpi_cell_color_uses_raw_float_not_formatted_string():
    site_cfg = load_site_config(SITE_YAML)
    deck_spec = load_slide_spec(SLIDE_SPEC_YAML)
    pal = deck_spec.palette
    thr = site_cfg.thresholds

    # 1.999 formats to "2.00%", yet raw float < 2.0 must be red (#C00000)
    row_border_fail = _dummy_kpi_row(ctr_pct=1.999, ctp_pct=9.999, click_wow_pct=-0.001, ctp_wow_pct=0.001)
    assert resolve_kpi_cell_color("ctr_pct", row_border_fail, thr, pal) == pal.bad_red
    assert resolve_kpi_cell_color("ctp_pct", row_border_fail, thr, pal) == pal.bad_red
    assert resolve_kpi_cell_color("click_wow", row_border_fail, thr, pal) == pal.bad_red
    assert resolve_kpi_cell_color("ctp_wow", row_border_fail, thr, pal) == pal.good_green

    # 2.00025 >= 2.0 and 10.0239 >= 10.0 -> dark text (#1F2937)
    row_pass = _dummy_kpi_row(ctr_pct=2.00025, ctp_pct=10.0239)
    assert resolve_kpi_cell_color("ctr_pct", row_pass, thr, pal) == pal.text_dark
    assert resolve_kpi_cell_color("ctp_pct", row_pass, thr, pal) == pal.text_dark

    # Not eligible_for_wow -> neutral gray (#6C757D) even if raw float is non-zero
    row_nm = _dummy_kpi_row(eligible_for_wow=False, click_wow_pct=25.0, ctp_wow_pct=-15.0, click_depth=None)
    assert resolve_kpi_cell_color("click_wow", row_nm, thr, pal) == pal.neutral_gray
    assert resolve_kpi_cell_color("ctp_wow", row_nm, thr, pal) == pal.neutral_gray
    assert resolve_kpi_cell_color("click_depth", row_nm, thr, pal) == pal.neutral_gray

    # Exit & Depth with valid values must NEVER be green or red
    assert resolve_kpi_cell_color("exit_view_pct", row_pass, thr, pal) == pal.text_dark
    assert resolve_kpi_cell_color("click_depth", row_pass, thr, pal) == pal.text_dark

    # Cross-device row is always muted gray across all columns
    cd_row = _dummy_kpi_row(
        box_id="cross_device_known",
        table_bucket="cross_device_known",
        ctr_pct=5.0,
        ctp_pct=20.0,
        click_wow_pct=10.0,
        tier="Ngoài bảng chính",
        verdict="Cross-device",
    )
    for key in ("display_name", "ctr_pct", "ctp_pct", "click_wow", "ctp_wow", "exit_view_pct", "click_depth", "verdict"):
        assert resolve_kpi_cell_color(key, cd_row, thr, pal) == pal.neutral_gray


def test_slide_builder_14_slides_structure_tables_colors_charts_and_manifest(tmp_path):
    site_cfg = load_site_config(SITE_YAML)
    deck_spec = load_slide_spec(SLIDE_SPEC_YAML)

    result = run_pipeline(
        PipelineOptions(
            site_id="thanhnien",
            data_dir=GOLDEN_DIR,
            latest=True,
            no_llm=True,
            verify_strict=True,
            out_dir=tmp_path / "out",
            template_path=tmp_path / "template.pptx",
        )
    )
    assert result.pptx_path is not None and result.pptx_path.exists()
    assert result.audit_result is not None

    prs = Presentation(str(result.pptx_path))
    assert len(prs.slides) == 14
    assert prs.slide_width == pytest.approx(Inches(deck_spec.slide_width_in), abs=2000)
    assert prs.slide_height == pytest.approx(Inches(deck_spec.slide_height_in), abs=2000)

    max_w = prs.slide_width + 2000
    max_h = prs.slide_height + 2000

    # Global geometry & placeholder sweep across all 14 slides
    for s_idx, slide in enumerate(prs.slides, start=1):
        all_txt = _collect_all_text(slide)
        for forbidden in ("{{", "}}", "TODO", "{full_label}", "{baseline_headline}", "{detail_headline}", "{share_headline}", "{divergence_headline}", ".ipynb"):
            assert forbidden not in all_txt, f"Slide {s_idx} contains forbidden token {forbidden!r}"

        for shape in slide.shapes:
            assert shape.left >= 0, f"Slide {s_idx} {shape.name} left < 0"
            assert shape.top >= 0, f"Slide {s_idx} {shape.name} top < 0"
            assert shape.left + shape.width <= max_w, f"Slide {s_idx} {shape.name} exceeds width"
            assert shape.top + shape.height <= max_h, f"Slide {s_idx} {shape.name} exceeds height"

    # Slide 1: Cover metadata & period
    s1_txt = _collect_all_text(prs.slides[0])
    assert "Báo Thanh Niên".upper() in s1_txt.upper()
    assert "PC & Mobile Detail Page" in s1_txt
    assert result.bundle.period.labels.full_label in s1_txt

    # Slide 2: Empty period_notes fallback text
    s2_txt = _collect_all_text(prs.slides[1])
    assert "Không có ghi chú nào được cung cấp" in s2_txt

    # Slide 3: 3 tier sections + (PC)/(Mob) + evidence tags
    s3_txt = _collect_all_text(prs.slides[2])
    assert "(PC)" in s3_txt and "(Mob)" in s3_txt
    assert "[DATA]" in s3_txt
    assert "[GIẢ THUYẾT LAYOUT]" in s3_txt
    assert "Nhóm Tốt" in s3_txt and "Nhóm Trung tính" in s3_txt and "Nhóm Yếu" in s3_txt

    # Slide 7: Mandatory footnote
    s7_txt = _collect_all_text(prs.slides[6])
    assert "4 nhóm box nội bộ" in s7_txt
    assert "cross-device đã biết" in s7_txt

    # Slide 8: Mobile UI unknown state explicitly stated
    s8_txt = _collect_all_text(prs.slides[7])
    assert "unknown" in s8_txt
    assert "5 tầng" in s8_txt

    # Slides 5, 6, 7, 11, 12: 5 embedded charts with preserved aspect ratio
    chart_slide_map = {
        4: "fig1_traffic",
        5: "fig2_detail",
        6: "fig3_share",
        10: "fig4_btv_vs_alg",
        11: "fig5_divergence",
    }
    pic_count = 0
    for slide_idx, chart_id in chart_slide_map.items():
        slide = prs.slides[slide_idx]
        pics = [sh for sh in slide.shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE]
        assert len(pics) == 1, f"Slide {slide_idx + 1} expected 1 picture, got {len(pics)}"
        pic_count += 1
        pic = pics[0]
        img_path = result.charts_result.artifacts[chart_id].path
        with Image.open(img_path) as im:
            img_ratio = im.size[0] / im.size[1]
        pic_ratio = pic.width / pic.height
        assert abs(pic_ratio - img_ratio) < 0.02, f"{chart_id} aspect ratio distorted: {pic_ratio} vs {img_ratio}"
    assert pic_count == 5

    # Slides 9 & 10: 12-column native KPI tables, Cross-device row on Slide 10, run-level RGB colors, anti-overlap
    pal = deck_spec.palette
    thr = site_cfg.thresholds
    expected_headers = [c.header for c in deck_spec.slides[8].tables[0].columns]
    assert len(expected_headers) == 12

    for slide_idx, dev, exp_data_rows in ((8, "pc", 9), (9, "mob", 10)):
        slide = prs.slides[slide_idx]
        tbl_shape = next(sh for sh in slide.shapes if sh.has_table)
        tbl = tbl_shape.table
        assert len(tbl.columns) == 12
        assert len(tbl.rows) == exp_data_rows + 1
        actual_headers = [tbl.cell(0, c).text_frame.text.strip() for c in range(12)]
        assert actual_headers == expected_headers

        dev_rows = [r for r in result.bundle.kpi_rows if r.device == dev and r.show_in_kpi_table]
        assert len(dev_rows) == exp_data_rows
        col_specs = deck_spec.slides[slide_idx].tables[0].columns

        for r_idx, kpi_row in enumerate(dev_rows, start=1):
            for c_idx, col_spec in enumerate(col_specs):
                cell = tbl.cell(r_idx, c_idx)
                runs = cell.text_frame.paragraphs[0].runs
                assert len(runs) == 1
                exp_hex = resolve_kpi_cell_color(col_spec.key, kpi_row, thr, pal)
                assert runs[0].font.color.rgb == parse_hex_color(exp_hex), (
                    f"Slide {slide_idx + 1} row {kpi_row.box_id} col {col_spec.key} "
                    f"color {runs[0].font.color.rgb} != expected {exp_hex}"
                )

        # Anti-overlap check: table bottom + 0.25" <= summary_box.top and summary_box bottom <= footnote.top
        summary_shape = _find_shape(slide, "summary_box")
        footnote_shape = _find_shape(slide, "footnote")
        assert summary_shape is not None and footnote_shape is not None

        tbl_spec = deck_spec.slides[slide_idx].tables[0]
        est_h, _ = estimate_table_height_in(
            tbl_spec,
            [{"display_name": r.display_name} for r in dev_rows],
            deck_spec.budget_formula,
        )
        est_bottom_emu = Inches(tbl_spec.top_in + est_h)
        actual_bottom_emu = tbl_shape.top + tbl_shape.height
        assert max(est_bottom_emu, actual_bottom_emu) + Inches(0.25) - 2000 <= summary_shape.top
        assert summary_shape.top + summary_shape.height <= footnote_shape.top + 2000

    # Slide 10 specific: Cross-device row is #6C757D gray and footnote shows Chart 3 reconciliation
    s10_tbl = next(sh.table for sh in prs.slides[9].shapes if sh.has_table)
    last_row_idx = len(s10_tbl.rows) - 1
    assert s10_tbl.cell(last_row_idx, 0).text_frame.text == "Cross-device (đã biết)"
    for c_idx in range(12):
        assert s10_tbl.cell(last_row_idx, c_idx).text_frame.paragraphs[0].runs[0].font.color.rgb == parse_hex_color("#6C757D")
    s10_fn = _find_shape(prs.slides[9], "footnote").text_frame.text
    assert "27,245" in s10_fn and "238" in s10_fn and "27,482" in s10_fn

    # Slide 13: Manifest fields from run_manifest.json
    s13_txt = _collect_all_text(prs.slides[12])
    manifest = json.loads((result.audit_result.audit_dir / "run_manifest.json").read_text(encoding="utf-8"))
    for sf in manifest["source_files"]:
        assert sf["filename"] in s13_txt
        assert sf["sha256"][:12] in s13_txt
    assert manifest["period"]["labels"]["w1_label"] in s13_txt
    assert manifest["period"]["labels"]["w2_label"] in s13_txt
    assert manifest["config_hashes"]["layout_version"] in s13_txt
    assert manifest["config_hashes"]["site_yaml"][:12] in s13_txt
    assert manifest["config_hashes"]["slide_spec_yaml"][:12] in s13_txt
    assert manifest["narrative_source"] in s13_txt
    assert str(manifest["nm_fact_count"]) in s13_txt
    assert str(manifest["audit_dir"]) in s13_txt
    assert "5 overrides" in s13_txt
    assert "cross_device_known" in s13_txt
    assert "unmapped_detail" in s13_txt
    assert "Other_Site" in s13_txt

    # Slide 12 dynamic title adapts to divergent vs sync_up vs sync_down
    s12_spec = next(s for s in deck_spec.slides if s.id == "pc_mob_divergence")
    assert "Lệch pha PC vs Mobile" in _resolve_slide_title(s12_spec, result.bundle, site_cfg)

    sync_up_b = result.bundle.model_copy(deep=True)
    for row in sync_up_b.detail_overview:
        row.click_wow_pct = 3.5 if row.device == "pc" else 5.2
    assert "Đồng pha Tăng PC & Mobile" in _resolve_slide_title(s12_spec, sync_up_b, site_cfg)

    sync_down_b = result.bundle.model_copy(deep=True)
    for row in sync_down_b.detail_overview:
        row.click_wow_pct = -2.4 if row.device == "pc" else -5.1
    assert "Đồng pha Giảm PC & Mobile" in _resolve_slide_title(s12_spec, sync_down_b, site_cfg)
