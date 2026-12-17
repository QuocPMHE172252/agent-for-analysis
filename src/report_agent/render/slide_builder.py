"""14-slide PowerPoint builder reading geometry from slide_spec.yaml and applying run-level float colors."""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Union

from PIL import Image
from pptx import Presentation
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

from report_agent.charts.generator import ChartGenerationResult

if TYPE_CHECKING:
    from report_agent.agents.analyst import NarrativeGenerationResult
from report_agent.data.base import LoadedDataset
from report_agent.formatting import (
    NM_STR,
    format_decimal,
    format_int,
    format_pct,
    format_signed_pct,
    resolve_pc_mob_phase,
)
from report_agent.render.audit_exporter import AuditExportResult
from report_agent.render.template_generator import ensure_template, parse_hex_color
from report_agent.schemas import (
    BoxKpiRow,
    BudgetFormulaSpec,
    ChartSlotSpec,
    DeckSpec,
    MetricsBundle,
    PaletteSpec,
    SiteConfig,
    SlideSpec,
    TableSpec,
    TextBoxSpec,
    ThresholdsConfig,
)

_ALIGN_MAP = {
    "left": PP_ALIGN.LEFT,
    "center": PP_ALIGN.CENTER,
    "right": PP_ALIGN.RIGHT,
}

_EVIDENCE_TAGS = ("[DATA]", "[GIẢ THUYẾT LAYOUT]", "[CẦN KIỂM CHỨNG]")

_CARD_HEADERS: dict[tuple[str, str], str] = {
    ("scope_objectives", "objectives_body"): "Mục tiêu Phân tích",
    ("scope_objectives", "scope_body"): "Phạm vi & Ghi chú Kỳ chạy",
    ("executive_summary", "tier_good"): "Nhóm Tốt (Đạt ngưỡng)",
    ("executive_summary", "tier_neutral"): "Nhóm Trung tính / Cần theo dõi",
    ("executive_summary", "tier_weak"): "Nhóm Yếu / Cần tối ưu",
    ("executive_summary", "rec_priority_1"): "Đề xuất Hành động — Ưu tiên 1",
    ("executive_summary", "rec_priority_2"): "Đề xuất Hành động — Ưu tiên 2",
    ("agenda", "pillar_1"): "Trụ cột 1: Traffic & Vị thế Detail",
    ("agenda", "pillar_2"): "Trụ cột 2: Hiệu quả 100% Box KPI",
    ("agenda", "pillar_3"): "Trụ cột 3: Chẩn đoán & Kiểm toán",
    ("section_box_kpi", "classification_rules"): "Chuẩn Phân loại 2 Tầng & Kiểm định Độ bền",
    ("section_box_kpi", "ui_layout_summary"): "Trạng thái Sơ đồ Giao diện PC & Mobile",
}


def _resolve_card_header(slide_id: str, tb_name: str, site_config: SiteConfig) -> Optional[str]:
    if slide_id == "section_box_kpi" and tb_name == "ui_layout_summary":
        pc_layout = site_config.ui_layout.pc
        if pc_layout.status == "verified" and pc_layout.tiers:
            return f"Sơ đồ Giao diện {len(pc_layout.tiers)} Tầng (PC) & Trạng thái UI Mobile"
        return "Trạng thái Sơ đồ Giao diện PC & Mobile"
    return _CARD_HEADERS.get((slide_id, tb_name))


def resolve_kpi_cell_color(
    col_key: str,
    row: BoxKpiRow,
    thresholds: ThresholdsConfig,
    palette: PaletteSpec,
) -> str:
    """Resolve run-level hex color strictly from raw floats on BoxKpiRow (never formatted strings)."""
    if row.table_bucket == "cross_device_known" or row.box_id == "cross_device_known":
        return palette.neutral_gray

    if col_key == "ctr_pct":
        if row.ctr_pct is None:
            return palette.neutral_gray
        return palette.bad_red if row.ctr_pct < float(thresholds.ctr_good) else palette.text_dark

    if col_key == "ctp_pct":
        if row.ctp_pct is None:
            return palette.neutral_gray
        return palette.bad_red if row.ctp_pct < float(thresholds.ctp_good) else palette.text_dark

    if col_key == "click_wow":
        if (not row.eligible_for_wow) or (row.click_wow_pct is None):
            return palette.neutral_gray
        if row.click_wow_pct > 0.0:
            return palette.good_green
        if row.click_wow_pct < 0.0:
            return palette.bad_red
        return palette.text_dark

    if col_key == "ctp_wow":
        if (not row.eligible_for_wow) or (row.ctp_wow_pct is None):
            return palette.neutral_gray
        if row.ctp_wow_pct > 0.0:
            return palette.good_green
        if row.ctp_wow_pct < 0.0:
            return palette.bad_red
        return palette.text_dark

    if col_key in {"exit_view_pct", "click_depth"}:
        raw_val = row.exit_view_pct if col_key == "exit_view_pct" else row.click_depth
        return palette.neutral_gray if raw_val is None else palette.text_dark

    if col_key == "verdict":
        if row.tier == "Đạt ngưỡng" or row.verdict.startswith("Tốt"):
            return palette.good_green
        if "Trung tính" in row.verdict:
            return palette.accent_orange
        return palette.bad_red

    return palette.text_dark


def estimate_row_lines(
    text: str,
    col_width_in: float,
    font_pt: float,
    budget: BudgetFormulaSpec,
    horiz_margin_in: float = 0.06,
) -> int:
    """Estimate wrapped line count conservatively for Vietnamese text inside a table cell."""
    if not text:
        return 1
    usable_w = max(0.2, col_width_in - horiz_margin_in)
    chars_per_line = max(
        1,
        math.floor((usable_w * 72.0) / (font_pt * float(budget.width_factor) * float(budget.vi_diacritic_factor))),
    )
    lines = 0
    for seg in text.splitlines() or [""]:
        lines += max(1, math.ceil(len(seg) / chars_per_line))
    return max(1, lines)


def estimate_table_height_in(
    table_spec: TableSpec,
    row_texts: list[dict[str, str]],
    budget: BudgetFormulaSpec,
) -> tuple[float, list[float]]:
    """Estimate total table height and per-row heights (index 0 = header, 1..N = data rows)."""
    header_lines = max(
        estimate_row_lines(col.header, col.width_in, table_spec.header_font_pt, budget)
        for col in table_spec.columns
    )
    header_h = (header_lines * table_spec.header_font_pt * 1.25) / 72.0 + float(table_spec.cell_padding_in)
    heights: list[float] = [round(header_h, 4)]

    for row_dict in row_texts:
        max_lines = max(
            estimate_row_lines(str(row_dict.get(col.key, "")), col.width_in, table_spec.font_pt, budget)
            for col in table_spec.columns
        )
        row_h = (max_lines * table_spec.font_pt * 1.25) / 72.0 + float(table_spec.cell_padding_in)
        heights.append(round(row_h, 4))

    return round(sum(heights), 4), heights


def _find_shape(slide, name: str):
    for shape in slide.shapes:
        if shape.name == name:
            return shape
    return None


def _set_cell_border(cell, border_hex: str, width_pt: float = 0.5) -> None:
    """Apply clean top/bottom borders to a PowerPoint table cell via DrawingML."""
    tc_pr = cell._tc.get_or_add_tcPr()
    hex_clean = border_hex.strip().lstrip("#").upper()
    width_emu = str(int(width_pt * 12700))

    for edge in ("lnT", "lnB"):
        existing = tc_pr.find(qn(f"a:{edge}"))
        if existing is not None:
            tc_pr.remove(existing)
        ln = OxmlElement(f"a:{edge}")
        ln.set("w", width_emu)
        ln.set("cap", "flat")
        ln.set("cmpd", "sng")
        ln.set("algn", "ctr")
        solid_fill = OxmlElement("a:solidFill")
        srgb = OxmlElement("a:srgbClr")
        srgb.set("val", hex_clean)
        solid_fill.append(srgb)
        ln.append(solid_fill)
        prst_dash = OxmlElement("a:prstDash")
        prst_dash.set("val", "solid")
        ln.append(prst_dash)
        tc_pr.append(ln)

    for side in ("lnL", "lnR"):
        existing = tc_pr.find(qn(f"a:{side}"))
        if existing is not None:
            tc_pr.remove(existing)
        ln = OxmlElement(f"a:{side}")
        no_fill = OxmlElement("a:noFill")
        ln.append(no_fill)
        tc_pr.append(ln)


def _resolve_slide_title(
    slide_spec: SlideSpec,
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> str:
    if slide_spec.id == "btv_vs_alg":
        valid_devs = [r.device for r in bundle.btv_vs_alg]
        if len(valid_devs) == 1:
            dev = valid_devs[0]
            dev_lbl = site_config.devices.get(dev, dev.upper())
            return f"Đối đầu Tin liên quan ({dev_lbl}): BTV vs Thuật toán (ALG)"
        if len(valid_devs) == 0:
            return "So sánh Nhóm Box Gợi ý Chủ lực: Tuần 1 vs Tuần 2"

    tr_map = {r.device: r for r in bundle.traffic_summary}
    det_map = {r.device: r for r in bundle.detail_overview}
    pc_state = bundle.baseline_state.get("pc", "flat")
    mob_state = bundle.baseline_state.get("mob", "flat")
    state_labels = {"flat": "đi ngang", "up": "tăng", "down": "giảm"}

    pc_tr = tr_map.get("pc")
    mob_tr = tr_map.get("mob")
    baseline_headline = (
        f"PC {state_labels[pc_state]} ({format_signed_pct(pc_tr.pv_wow_pct if pc_tr else None)}), "
        f"Mobile {state_labels[mob_state]} ({format_signed_pct(mob_tr.pv_wow_pct if mob_tr else None)})"
    )

    pc_det = det_map.get("pc")
    mob_det = det_map.get("mob")
    detail_headline = (
        f"PC Click {format_signed_pct(pc_det.click_wow_pct if pc_det else None)} vs "
        f"Mobile {format_signed_pct(mob_det.click_wow_pct if mob_det else None)}"
    )
    _, divergence_headline = resolve_pc_mob_phase(
        pc_det.click_wow_pct if pc_det else None,
        mob_det.click_wow_pct if mob_det else None,
    )

    rec_lbl = site_config.registry.chart3_prefixes.labels["detail_rec"]
    shares = [
        r.click_share_pct or 0.0
        for r in bundle.internal_share
        if r.chart3_group == rec_lbl
    ]
    if len(shares) >= 2:
        low_s, high_s = sorted([shares[0], shares[1]])
        share_headline = f"chiếm {format_pct(low_s, 1)}–{format_pct(high_s, 1)} tổng click nội bộ"
    elif len(shares) == 1:
        share_headline = f"chiếm {format_pct(shares[0], 1)} tổng click nội bộ"
    else:
        share_headline = "trong 4 nhóm box nội bộ"

    return slide_spec.title_template.format(
        full_label=bundle.period.labels.full_label,
        baseline_headline=baseline_headline,
        detail_headline=detail_headline,
        share_headline=share_headline,
        divergence_headline=divergence_headline,
    )


def _populate_single_run_shape(
    slide,
    shape_name: str,
    text: str,
    *,
    font_family: str,
    font_pt: float,
    color_hex: str,
    bold: bool = True,
    align: str = "left",
) -> None:
    shape = _find_shape(slide, shape_name)
    if shape is None:
        return
    tf = shape.text_frame
    tf.clear()
    para = tf.paragraphs[0]
    para.alignment = _ALIGN_MAP.get(align, PP_ALIGN.LEFT)
    run = para.add_run()
    run.text = text
    run.font.name = font_family
    run.font.size = Pt(font_pt)
    run.font.bold = bold
    run.font.color.rgb = parse_hex_color(color_hex)


def _populate_textbox(
    slide,
    tb: TextBoxSpec,
    bullets: list[str],
    deck_spec: DeckSpec,
    *,
    use_bullet_prefix: bool = True,
    box_style_card: bool = False,
) -> object:
    shape = _find_shape(slide, tb.name)
    if shape is None:
        shape = slide.shapes.add_textbox(
            Inches(tb.left_in),
            Inches(tb.top_in),
            Inches(tb.width_in),
            Inches(tb.height_in),
        )
        shape.name = tb.name

    shape.left = Inches(tb.left_in)
    shape.top = Inches(tb.top_in)
    shape.width = Inches(tb.width_in)
    shape.height = Inches(tb.height_in)

    if box_style_card:
        shape.fill.solid()
        shape.fill.fore_color.rgb = parse_hex_color(deck_spec.palette.card_bg)
        shape.line.color.rgb = parse_hex_color(deck_spec.palette.border_light)
        shape.line.width = Pt(0.75)

    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = Inches(0.06)
    tf.margin_right = Inches(0.06)
    tf.margin_top = Inches(0.04)
    tf.margin_bottom = Inches(0.04)

    pal = deck_spec.palette
    lines = [b.strip() for b in bullets if b and b.strip()]
    if not lines:
        lines = [""]

    tag_colors = {
        "[DATA]": pal.header_navy,
        "[GIẢ THUYẾT LAYOUT]": pal.accent_orange,
        "[CẦN KIỂM CHỨNG]": pal.text_muted,
    }

    for idx, line in enumerate(lines):
        para = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        para.alignment = _ALIGN_MAP.get(tb.align, PP_ALIGN.LEFT)
        para.space_after = Pt(3.5 if len(lines) > 1 else 0.0)

        matched_tag = next((t for t in _EVIDENCE_TAGS if line.startswith(t)), None)
        already_numbered = len(line) >= 2 and line[0].isdigit() and line[1] in {".", ")"}
        prefix = "• " if (use_bullet_prefix and len(lines) > 1 and not already_numbered) else ""

        if matched_tag is not None:
            rest = line[len(matched_tag) :].lstrip()
            if prefix:
                r_pre = para.add_run()
                r_pre.text = prefix
                r_pre.font.name = deck_spec.font_family
                r_pre.font.size = Pt(tb.font_pt)
                r_pre.font.bold = False
                r_pre.font.color.rgb = parse_hex_color(tb.color_hex)

            r_tag = para.add_run()
            r_tag.text = matched_tag + (" " if rest else "")
            r_tag.font.name = deck_spec.font_family
            r_tag.font.size = Pt(tb.font_pt)
            r_tag.font.bold = True
            r_tag.font.color.rgb = parse_hex_color(tag_colors[matched_tag])

            if rest:
                r_body = para.add_run()
                r_body.text = rest
                r_body.font.name = deck_spec.font_family
                r_body.font.size = Pt(tb.font_pt)
                r_body.font.bold = tb.bold
                r_body.font.color.rgb = parse_hex_color(tb.color_hex)
        else:
            r_all = para.add_run()
            r_all.text = f"{prefix}{line}"
            r_all.font.name = deck_spec.font_family
            r_all.font.size = Pt(tb.font_pt)
            r_all.font.bold = tb.bold
            r_all.font.color.rgb = parse_hex_color(tb.color_hex)

    return shape


def _insert_chart_fit(slide, slot: ChartSlotSpec, img_path: Path) -> None:
    """Insert chart PNG centered in slot while preserving exact image aspect ratio."""
    with Image.open(img_path) as im:
        img_w, img_h = im.size
    if img_w <= 0 or img_h <= 0:
        raise ValueError(f"Ảnh biểu đồ không hợp lệ: {img_path}")

    img_ratio = img_w / img_h
    slot_ratio = slot.width_in / slot.height_in

    if img_ratio >= slot_ratio:
        fit_w = slot.width_in
        fit_h = slot.width_in / img_ratio
    else:
        fit_h = slot.height_in
        fit_w = slot.height_in * img_ratio

    left_in = slot.left_in + (slot.width_in - fit_w) / 2.0
    top_in = slot.top_in + (slot.height_in - fit_h) / 2.0

    pic = slide.shapes.add_picture(
        str(img_path),
        Inches(left_in),
        Inches(top_in),
        width=Inches(fit_w),
        height=Inches(fit_h),
    )
    pic.name = slot.name


def _format_kpi_verdict(row: BoxKpiRow) -> str:
    if row.sub_label and row.sub_label not in row.verdict:
        if "(" in row.verdict:
            return f"{row.verdict}; {row.sub_label}"
        return f"{row.verdict} ({row.sub_label})"
    return row.verdict


def _format_kpi_row_texts(row: BoxKpiRow) -> dict[str, str]:
    return {
        "display_name": row.display_name,
        "view_per_day": format_int(row.view_per_day),
        "view_share_pct": format_pct(row.view_share_pct),
        "user_view_per_day": format_int(row.user_box_days_view_per_day),
        "click_per_day": format_int(row.click_per_day),
        "click_wow": format_signed_pct(row.click_wow_pct) if row.eligible_for_wow else NM_STR,
        "ctr_pct": format_pct(row.ctr_pct),
        "ctp_pct": format_pct(row.ctp_pct),
        "ctp_wow": format_signed_pct(row.ctp_wow_pct) if row.eligible_for_wow else NM_STR,
        "exit_view_pct": format_pct(row.exit_view_pct),
        "click_depth": format_decimal(row.click_depth),
        "verdict": _format_kpi_verdict(row),
    }


def _build_kpi_footnote(
    device: str,
    bundle: MetricsBundle,
    default_text: str,
    site_config: Optional[SiteConfig] = None,
) -> str:
    dev_rec = bundle.reconciliation.get("devices", {}).get(device, {})
    c3 = dev_rec.get("chart3_vs_kpi", {})
    min_depth = site_config.thresholds.min_clicks_for_depth if site_config is not None else 30
    cd_min_share = site_config.registry.cross_device_table_min_view_share_pct if site_config is not None else 0.5
    rec_box_count = c3.get("rec_box_count")
    if rec_box_count is None and site_config is not None:
        rec_box_count = sum(1 for b in site_config.registry.boxes if b.group == "rec")
    if rec_box_count is None:
        rec_box_count = 7

    cd_row = next(
        (r for r in bundle.kpi_rows if r.device == device and r.box_id == "cross_device_known"),
        None,
    )
    cd_share = dev_rec.get("bucket_totals", {}).get("cross_device_known", {}).get("view_share_detail_pct", 0.0)
    dev_short = "PC" if device == "pc" else "Mobile"

    if cd_row is not None and cd_row.show_in_kpi_table:
        rec7 = c3.get("rec7_rounded_sum_per_day")
        cd = c3.get("cross_device_rounded_per_day")
        tot = c3.get("chart3_detail_rec_rounded_per_day")
        if rec7 is not None and cd is not None and tot is not None:
            return (
                f"Exit View (%) trọng số Total View; Depth trọng số Total Click (n/m nếu < {min_depth} click); "
                f"User View là user-box-days/ngày. Đối soát Hình 3: Σ {rec_box_count} box rec bảng ({format_int(rec7)}) + "
                f"Cross-device ({format_int(cd)}) = {format_int(tot)} click/ngày."
            )
    elif cd_share and cd_share > 0.0:
        return (
            f"Exit View (%) trọng số Total View; Depth trọng số Total Click trên ngày có click (n/m nếu < {min_depth} click); "
            f"User View là user-box-days/ngày. Cross-device {dev_short} ({format_pct(cd_share)} view < {cd_min_share:g}%) "
            "ẩn khỏi bảng, lưu trong audit."
        )
    else:
        return (
            f"Exit View (%) trọng số Total View; Depth trọng số Total Click trên ngày có click (n/m nếu < {min_depth} click); "
            "User View là user-box-days/ngày."
        )
    return default_text


def _render_kpi_table_slide(
    slide,
    slide_spec: SlideSpec,
    device: str,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    narrative_result: NarrativeGenerationResult,
) -> None:
    table_spec = slide_spec.tables[0]
    summary_spec = next(tb for tb in slide_spec.text_boxes if tb.name == "summary_box")
    footnote_spec = next(tb for tb in slide_spec.text_boxes if tb.name == "footnote")

    all_rows = [r for r in bundle.kpi_rows if r.device == device and r.show_in_kpi_table]
    total_rows = len(all_rows)
    rows = all_rows[: table_spec.max_rows]
    formatted_rows = [_format_kpi_row_texts(r) for r in rows]

    est_total_h, row_heights = estimate_table_height_in(
        table_spec,
        formatted_rows,
        deck_spec.budget_formula,
    )

    graphic_frame = slide.shapes.add_table(
        len(rows) + 1,
        len(table_spec.columns),
        Inches(table_spec.left_in),
        Inches(table_spec.top_in),
        Inches(table_spec.width_in),
        Inches(est_total_h),
    )
    graphic_frame.name = table_spec.name
    tbl = graphic_frame.table
    tbl.first_row = True
    tbl.horz_banding = False

    for c_idx, col in enumerate(table_spec.columns):
        tbl.columns[c_idx].width = Inches(col.width_in)

    pal = deck_spec.palette

    # Header row
    tbl.rows[0].height = Inches(row_heights[0])
    for c_idx, col in enumerate(table_spec.columns):
        cell = tbl.cell(0, c_idx)
        cell.fill.solid()
        cell.fill.fore_color.rgb = parse_hex_color(pal.header_navy)
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell.margin_left = Inches(0.03)
        cell.margin_right = Inches(0.03)
        cell.margin_top = Inches(0.02)
        cell.margin_bottom = Inches(0.02)
        _set_cell_border(cell, pal.header_navy, 0.75)

        tf = cell.text_frame
        tf.clear()
        tf.word_wrap = True
        para = tf.paragraphs[0]
        para.alignment = _ALIGN_MAP.get(col.align, PP_ALIGN.RIGHT)
        run = para.add_run()
        run.text = col.header
        run.font.name = deck_spec.font_family
        run.font.size = Pt(table_spec.header_font_pt)
        run.font.bold = True
        run.font.color.rgb = parse_hex_color("#FFFFFF")

    # Data rows with strict run-level coloring from raw floats
    for r_idx, (row, row_dict) in enumerate(zip(rows, formatted_rows), start=1):
        tbl.rows[r_idx].height = Inches(row_heights[r_idx])
        is_cd = row.table_bucket == "cross_device_known" or row.box_id == "cross_device_known"
        bg_hex = "#F1F5F9" if is_cd else ("#FFFFFF" if r_idx % 2 == 1 else pal.card_bg)

        for c_idx, col in enumerate(table_spec.columns):
            cell = tbl.cell(r_idx, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = parse_hex_color(bg_hex)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.03)
            cell.margin_right = Inches(0.03)
            cell.margin_top = Inches(0.02)
            cell.margin_bottom = Inches(0.02)
            _set_cell_border(cell, pal.border_light, 0.5)

            tf = cell.text_frame
            tf.clear()
            tf.word_wrap = True
            para = tf.paragraphs[0]
            para.alignment = _ALIGN_MAP.get(col.align, PP_ALIGN.RIGHT)

            color_hex = resolve_kpi_cell_color(col.key, row, site_config.thresholds, pal)
            run = para.add_run()
            run.text = row_dict[col.key]
            run.font.name = deck_spec.font_family
            run.font.size = Pt(table_spec.font_pt)
            run.font.bold = (not is_cd) and (col.key in {"display_name", "verdict"})
            run.font.italic = is_cd
            run.font.color.rgb = parse_hex_color(color_hex)

    # Position summary_box strictly below actual rendered/estimated table bottom + min_summary_buffer_in
    actual_table_bottom_in = max(
        table_spec.top_in + est_total_h,
        (graphic_frame.top + graphic_frame.height) / 914400.0,
    )
    min_summary_top = actual_table_bottom_in + float(table_spec.min_summary_buffer_in)
    adj_top = max(summary_spec.top_in, min_summary_top)
    max_bottom = footnote_spec.top_in - 0.04
    adj_height = min(summary_spec.height_in, max(0.45, max_bottom - adj_top))
    adjusted_summary_spec = summary_spec.model_copy(update={"top_in": adj_top, "height_in": adj_height})

    sum_rendered = narrative_result.rendered_drafts.get((slide_spec.id, "summary_box"))
    sum_bullets = sum_rendered.bullets if sum_rendered else []
    _populate_textbox(
        slide,
        adjusted_summary_spec,
        sum_bullets,
        deck_spec,
        use_bullet_prefix=True,
        box_style_card=True,
    )

    fn_rendered = narrative_result.rendered_drafts.get((slide_spec.id, "footnote"))
    fn_default = fn_rendered.bullets[0] if (fn_rendered and fn_rendered.bullets) else ""
    fn_text = _build_kpi_footnote(device, bundle, fn_default, site_config=site_config)
    if total_rows > table_spec.max_rows:
        fn_text = (
            f"{fn_text} (Hiển thị {len(rows)}/{total_rows} box trên slide; "
            f"xem đủ {total_rows} box ở report.docx & audit/tables/)."
        ).strip()
    _populate_textbox(
        slide,
        footnote_spec,
        [fn_text],
        deck_spec,
        use_bullet_prefix=False,
    )


def _build_manifest_rows(
    manifest,
    bundle: MetricsBundle,
) -> list[dict[str, str]]:
    sources_txt = "; ".join(
        f"{sf.filename} (sha256:{sf.sha256[:12]}, {sf.row_count} dòng)"
        for sf in manifest.source_files
    )
    cfg_hashes = manifest.config_hashes
    cfg_txt = (
        f"layout={cfg_hashes.get('layout_version', '')} | "
        f"site={cfg_hashes.get('site_yaml', '')[:12]} | "
        f"slide_spec={cfg_hashes.get('slide_spec_yaml', '')[:12]}"
    )
    narr_txt = f"{manifest.narrative_source}" + (
        f" (model={manifest.model_id})" if manifest.model_id else " (deterministic fallback)"
    )

    bt_map = {(b.device, b.bucket): b for b in manifest.bucket_totals}
    cd_pc = bt_map.get(("pc", "cross_device_known"))
    cd_mob = bt_map.get(("mob", "cross_device_known"))
    cd_txt = (
        f"PC: {format_int(cd_pc.total_view if cd_pc else 0)} view ({format_pct(cd_pc.view_share_detail_pct if cd_pc else 0)}, "
        f"{format_int(cd_pc.total_click if cd_pc else 0)} click) | "
        f"Mob: {format_int(cd_mob.total_view if cd_mob else 0)} view ({format_pct(cd_mob.view_share_detail_pct if cd_mob else 0)}, "
        f"{format_int(cd_mob.total_click if cd_mob else 0)} click)"
    )

    unm_pc = bt_map.get(("pc", "unmapped_detail"))
    unm_mob = bt_map.get(("mob", "unmapped_detail"))
    unm_txt = (
        f"PC: {format_int(unm_pc.total_view if unm_pc else 0)} view / {format_int(unm_pc.total_click if unm_pc else 0)} click | "
        f"Mob: {format_int(unm_mob.total_view if unm_mob else 0)} view / {format_int(unm_mob.total_click if unm_mob else 0)} click"
    )

    os_pc = bt_map.get(("pc", "non_detail_other"))
    os_mob = bt_map.get(("mob", "non_detail_other"))
    os_txt = (
        f"PC: {format_int(os_pc.total_click if os_pc else 0)} click ({format_pct(os_pc.click_share_site_pct if os_pc else 0)}) | "
        f"Mob: {format_int(os_mob.total_click if os_mob else 0)} click ({format_pct(os_mob.click_share_site_pct if os_mob else 0)})"
    )

    if manifest.applied_overrides:
        ov_items = [f"{o['device'].upper()}:{o['box_id']}→{o['verdict_label']}" for o in manifest.applied_overrides]
        ov_txt = f"{len(ov_items)} overrides ({', '.join(ov_items)})"
    else:
        ov_txt = "0 overrides"

    if manifest.quality_warnings:
        warn_codes = ", ".join(f"G{w.gate}:{w.code}" for w in manifest.quality_warnings[:4])
        warn_txt = f"{len(manifest.quality_warnings)} cảnh báo ({warn_codes})"
    else:
        warn_txt = "0 cảnh báo Quality Gate"

    return [
        {
            "field": "Kỳ báo cáo & Nguồn dữ liệu",
            "value": (
                f"{manifest.period.labels.full_label} | {manifest.period.labels.w1_label} vs {manifest.period.labels.w2_label} | "
                f"dataset_tag={manifest.dataset_tag}"
            ),
        },
        {"field": "2 File nguồn & SHA-256", "value": sources_txt},
        {"field": "Phiên bản & Hash Cấu hình", "value": cfg_txt},
        {"field": "Narrative Source & Model", "value": narr_txt},
        {"field": "Tổng cross_device_known", "value": cd_txt},
        {"field": "Tổng unmapped_detail", "value": unm_txt},
        {"field": "Tổng Other_Site (non_detail)", "value": os_txt},
        {"field": "Số Fact n/m & bị chặn", "value": f"{manifest.nm_fact_count} facts (trên tổng {len(bundle.facts)} facts)"},
        {"field": "rating_overrides đã áp dụng", "value": ov_txt},
        {"field": "Cảnh báo Quality Gate", "value": warn_txt},
        {"field": "Thư mục Kiểm toán (audit/)", "value": f"{manifest.audit_dir} (run_at={manifest.run_timestamp_iso})"},
    ]


def _render_manifest_slide(
    slide,
    slide_spec: SlideSpec,
    bundle: MetricsBundle,
    deck_spec: DeckSpec,
    narrative_result: NarrativeGenerationResult,
    audit_result: AuditExportResult,
) -> None:
    table_spec = slide_spec.tables[0]
    note_spec = next(tb for tb in slide_spec.text_boxes if tb.name == "audit_note")
    manifest = audit_result.manifest

    rows = _build_manifest_rows(manifest, bundle)[: table_spec.max_rows]
    est_total_h, row_heights = estimate_table_height_in(table_spec, rows, deck_spec.budget_formula)

    # Cap table height cleanly if needed so note_spec still fits inside slide bounds
    max_table_h = (note_spec.top_in - float(table_spec.min_summary_buffer_in)) - table_spec.top_in
    if est_total_h > max_table_h > 0:
        scale = max_table_h / est_total_h
        row_heights = [round(h * scale, 4) for h in row_heights]
        est_total_h = round(sum(row_heights), 4)

    graphic_frame = slide.shapes.add_table(
        len(rows) + 1,
        len(table_spec.columns),
        Inches(table_spec.left_in),
        Inches(table_spec.top_in),
        Inches(table_spec.width_in),
        Inches(est_total_h),
    )
    graphic_frame.name = table_spec.name
    tbl = graphic_frame.table
    tbl.first_row = True

    for c_idx, col in enumerate(table_spec.columns):
        tbl.columns[c_idx].width = Inches(col.width_in)

    pal = deck_spec.palette
    tbl.rows[0].height = Inches(row_heights[0])
    for c_idx, col in enumerate(table_spec.columns):
        cell = tbl.cell(0, c_idx)
        cell.fill.solid()
        cell.fill.fore_color.rgb = parse_hex_color(pal.header_navy)
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell.margin_left = Inches(0.06)
        cell.margin_right = Inches(0.06)
        _set_cell_border(cell, pal.header_navy, 0.75)

        tf = cell.text_frame
        tf.clear()
        tf.word_wrap = True
        para = tf.paragraphs[0]
        para.alignment = _ALIGN_MAP.get(col.align, PP_ALIGN.LEFT)
        run = para.add_run()
        run.text = col.header
        run.font.name = deck_spec.font_family
        run.font.size = Pt(table_spec.header_font_pt)
        run.font.bold = True
        run.font.color.rgb = parse_hex_color("#FFFFFF")

    for r_idx, row_dict in enumerate(rows, start=1):
        tbl.rows[r_idx].height = Inches(row_heights[r_idx])
        bg_hex = "#FFFFFF" if r_idx % 2 == 1 else pal.card_bg
        for c_idx, col in enumerate(table_spec.columns):
            cell = tbl.cell(r_idx, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = parse_hex_color(bg_hex)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.06)
            cell.margin_right = Inches(0.06)
            cell.margin_top = Inches(0.02)
            cell.margin_bottom = Inches(0.02)
            _set_cell_border(cell, pal.border_light, 0.5)

            tf = cell.text_frame
            tf.clear()
            tf.word_wrap = True
            para = tf.paragraphs[0]
            para.alignment = _ALIGN_MAP.get(col.align, PP_ALIGN.LEFT)
            run = para.add_run()
            run.text = row_dict[col.key]
            run.font.name = deck_spec.font_family
            run.font.size = Pt(table_spec.font_pt)
            run.font.bold = col.key == "field"
            run.font.color.rgb = parse_hex_color(pal.header_navy if col.key == "field" else pal.text_dark)

    min_note_top = table_spec.top_in + est_total_h + float(table_spec.min_summary_buffer_in)
    adj_note_top = max(note_spec.top_in, min_note_top)
    adj_note_h = min(note_spec.height_in, max(0.35, 7.12 - adj_note_top))
    adj_note_spec = note_spec.model_copy(update={"top_in": adj_note_top, "height_in": adj_note_h})

    note_rendered = narrative_result.rendered_drafts.get((slide_spec.id, "audit_note"))
    note_bullets = note_rendered.bullets if note_rendered else []
    _populate_textbox(slide, adj_note_spec, note_bullets, deck_spec, use_bullet_prefix=False)


def build_presentation(
    *,
    dataset: LoadedDataset,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    charts_result: ChartGenerationResult,
    narrative_result: NarrativeGenerationResult,
    audit_result: AuditExportResult,
    template_path: Optional[Union[str, Path]] = None,
    output_path: Union[str, Path],
) -> Path:
    """Populate all 14 slides from DeckSpec, Charts, Narrative, and RunManifest into report.pptx."""
    _ = dataset
    tpl_path = Path(template_path) if template_path is not None else ensure_template(deck_spec=deck_spec)
    prs = Presentation(str(tpl_path))
    if len(prs.slides) != len(deck_spec.slides):
        raise ValueError(
            f"Template có {len(prs.slides)} slides, khác với {len(deck_spec.slides)} slides trong slide_spec.yaml."
        )

    footer_text = (
        f"{site_config.metadata.site_display_name} — Kỳ {bundle.period.labels.full_label} | "
        f"Nguồn: Metabase Export ({bundle.site_id})"
    )

    for slide, slide_spec in zip(prs.slides, deck_spec.slides):
        if slide_spec.layout_type not in {"cover", "closing"}:
            title_txt = _resolve_slide_title(slide_spec, bundle, site_config)
            title_pt = 17.5 if len(title_txt) > 70 else 19.0
            _populate_single_run_shape(
                slide,
                "slide_title",
                title_txt,
                font_family=deck_spec.font_family,
                font_pt=title_pt,
                color_hex="#FFFFFF",
                bold=True,
                align="left",
            )
            _populate_single_run_shape(
                slide,
                "footer_source",
                footer_text,
                font_family=deck_spec.font_family,
                font_pt=8.5,
                color_hex=deck_spec.palette.text_muted,
                bold=False,
                align="left",
            )

        # Populate card headers if present in template chrome
        for tb in slide_spec.text_boxes:
            header_label = _resolve_card_header(slide_spec.id, tb.name, site_config)
            if header_label:
                is_light_on_dark = slide_spec.layout_type in {"two_cards", "three_pillars", "section_divider_with_method"}
                hdr_color = "#FFFFFF" if is_light_on_dark else deck_spec.palette.header_navy
                if slide_spec.layout_type == "executive_two_col":
                    accent_map = {
                        "tier_good": deck_spec.palette.good_green,
                        "tier_neutral": deck_spec.palette.accent_orange,
                        "tier_weak": deck_spec.palette.bad_red,
                    }
                    hdr_color = accent_map.get(tb.name, deck_spec.palette.header_navy)
                _populate_single_run_shape(
                    slide,
                    f"card_header_{tb.name}",
                    header_label,
                    font_family=deck_spec.font_family,
                    font_pt=11.0 if slide_spec.layout_type == "executive_two_col" else 12.0,
                    color_hex=hdr_color,
                    bold=True,
                    align="left",
                )

        # Insert charts (aspect ratio preserved)
        for chart_slot in slide_spec.charts:
            artifact = charts_result.artifacts[chart_slot.chart_id]
            _insert_chart_fit(slide, chart_slot, artifact.path)

        # Slide-specific tables & textboxes
        if slide_spec.id == "pc_kpi_table":
            _render_kpi_table_slide(slide, slide_spec, "pc", bundle, site_config, deck_spec, narrative_result)
        elif slide_spec.id == "mob_kpi_table":
            _render_kpi_table_slide(slide, slide_spec, "mob", bundle, site_config, deck_spec, narrative_result)
        elif slide_spec.id == "audit_manifest":
            _render_manifest_slide(slide, slide_spec, bundle, deck_spec, narrative_result, audit_result)
        else:
            no_bullet_slides = {"cover", "closing"}
            for tb in slide_spec.text_boxes:
                rendered = narrative_result.rendered_drafts.get((slide_spec.id, tb.name))
                bullets = rendered.bullets if rendered else []
                if slide_spec.id == "closing" and tb.name == "closing_meta":
                    out_p = Path(output_path)
                    bullets = [
                        f"Báo cáo Box Rec — {site_config.metadata.site_display_name} ({bundle.period.labels.full_label})",
                        f"File PowerPoint: {out_p}",
                        f"Thư mục kiểm toán: {audit_result.audit_dir}",
                    ]
                use_pref = (slide_spec.id not in no_bullet_slides) and (tb.name != "footnote")
                _populate_textbox(slide, tb, bullets, deck_spec, use_bullet_prefix=use_pref)

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    return out_path
