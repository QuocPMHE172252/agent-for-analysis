"""Microsoft Word (.docx) executive report builder reusing slide_builder KPI/manifest logic."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Optional, Union

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

from report_agent.charts.generator import ChartGenerationResult
from report_agent.data.base import LoadedDataset
from report_agent.render.audit_exporter import AuditExportResult
from report_agent.render.slide_builder import (
    _build_kpi_footnote,
    _build_manifest_rows,
    _format_kpi_row_texts,
    _resolve_slide_title,
    resolve_kpi_cell_color,
)
from report_agent.schemas import DeckSpec, MetricsBundle, SiteConfig, SlideSpec

if TYPE_CHECKING:
    from report_agent.agents.analyst import NarrativeGenerationResult

_EVIDENCE_TAGS = ("[DATA]", "[GIẢ THUYẾT LAYOUT]", "[CẦN KIỂM CHỨNG]")

_ALIGN_DOCX = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
}


def _docx_rgb(hex_str: str) -> RGBColor:
    cleaned = hex_str.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Mã màu hex không hợp lệ: {hex_str!r}")
    return RGBColor.from_string(cleaned.upper())


def _set_element_rfonts(r_pr, font_family: str) -> None:
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        r_fonts.set(qn(f"w:{attr}"), font_family)


def _apply_run_font(
    run,
    *,
    font_family: str,
    font_pt: float,
    color_hex: str,
    bold: bool = False,
    italic: bool = False,
) -> None:
    run.font.name = font_family
    run.font.size = Pt(font_pt)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = _docx_rgb(color_hex)
    _set_element_rfonts(run._r.get_or_add_rPr(), font_family)


def _add_run(
    paragraph,
    text: str,
    *,
    font_family: str,
    font_pt: float,
    color_hex: str,
    bold: bool = False,
    italic: bool = False,
):
    run = paragraph.add_run(text)
    _apply_run_font(
        run,
        font_family=font_family,
        font_pt=font_pt,
        color_hex=color_hex,
        bold=bold,
        italic=italic,
    )
    return run


def _append_word_field(
    paragraph,
    field_name: str,
    *,
    font_family: str,
    font_pt: float,
    color_hex: str,
) -> None:
    for kind, payload in (
        ("begin", None),
        ("instr", f" {field_name} "),
        ("separate", None),
        ("text", "1"),
        ("end", None),
    ):
        run = paragraph.add_run()
        _apply_run_font(run, font_family=font_family, font_pt=font_pt, color_hex=color_hex)
        if kind in {"begin", "separate", "end"}:
            fld = OxmlElement("w:fldChar")
            fld.set(qn("w:fldCharType"), kind)
            run._r.append(fld)
        elif kind == "instr":
            instr = OxmlElement("w:instrText")
            instr.set(qn("xml:space"), "preserve")
            instr.text = payload or ""
            run._r.append(instr)
        else:
            run.text = payload or "1"


def _configure_section_header_footer(
    section,
    *,
    site_name: str,
    site_id: str,
    full_label: str,
    deck_spec: DeckSpec,
) -> None:
    pal = deck_spec.palette
    font_family = deck_spec.font_family

    section.header.is_linked_to_previous = False
    section.footer.is_linked_to_previous = False

    hdr_p = section.header.paragraphs[0]
    hdr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hdr_p.paragraph_format.space_after = Pt(2)
    _add_run(
        hdr_p,
        f"{site_name} — Báo cáo Hiệu quả Hệ thống Box Rec | Kỳ {full_label}",
        font_family=font_family,
        font_pt=8.5,
        color_hex=pal.text_muted,
    )

    ftr_p = section.footer.paragraphs[0]
    ftr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    ftr_p.paragraph_format.space_before = Pt(2)
    _add_run(
        ftr_p,
        f"Nguồn: Metabase Export ({site_id})   |   Trang ",
        font_family=font_family,
        font_pt=8.5,
        color_hex=pal.text_muted,
    )
    _append_word_field(ftr_p, "PAGE", font_family=font_family, font_pt=8.5, color_hex=pal.header_navy)
    _add_run(ftr_p, " / ", font_family=font_family, font_pt=8.5, color_hex=pal.text_muted)
    _append_word_field(ftr_p, "NUMPAGES", font_family=font_family, font_pt=8.5, color_hex=pal.header_navy)


def _apply_portrait_geometry(section) -> None:
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Inches(8.27)
    section.page_height = Inches(11.69)
    section.left_margin = Inches(0.75)
    section.right_margin = Inches(0.75)
    section.top_margin = Inches(0.75)
    section.bottom_margin = Inches(0.75)


def _apply_landscape_geometry(section) -> None:
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width = Inches(11.69)
    section.page_height = Inches(8.27)
    section.left_margin = Inches(0.50)
    section.right_margin = Inches(0.50)
    section.top_margin = Inches(0.55)
    section.bottom_margin = Inches(0.55)


def _set_paragraph_bottom_border(paragraph, color_hex: str, size_eighths: int = 12) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = p_pr.find(qn("w:pBdr"))
    if p_bdr is not None:
        p_pr.remove(p_bdr)
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size_eighths))
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), color_hex.strip().lstrip("#").upper())
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _add_section_heading(
    doc: Document,
    text: str,
    deck_spec: DeckSpec,
    *,
    level: int = 1,
) -> None:
    pal = deck_spec.palette
    style_name = "Heading 1" if level == 1 else "Heading 2"
    p = doc.add_paragraph(style=style_name)
    p.paragraph_format.keep_with_next = True
    if level == 1:
        p.paragraph_format.space_before = Pt(12)
        p.paragraph_format.space_after = Pt(6)
        _add_run(
            p,
            text,
            font_family=deck_spec.font_family,
            font_pt=14.0,
            color_hex=pal.header_navy,
            bold=True,
        )
        _set_paragraph_bottom_border(p, pal.accent_orange, size_eighths=12)
    else:
        p.paragraph_format.space_before = Pt(9)
        p.paragraph_format.space_after = Pt(3)
        _add_run(
            p,
            text,
            font_family=deck_spec.font_family,
            font_pt=11.5,
            color_hex=pal.header_navy,
            bold=True,
        )


def _add_bullets(
    doc: Document,
    bullets: list[str],
    deck_spec: DeckSpec,
    *,
    font_pt: float = 10.0,
    use_bullet_prefix: bool = True,
    color_hex: Optional[str] = None,
    italic: bool = False,
    space_after_pt: float = 3.0,
) -> None:
    pal = deck_spec.palette
    body_color = color_hex or pal.text_dark
    tag_colors = {
        "[DATA]": pal.header_navy,
        "[GIẢ THUYẾT LAYOUT]": pal.accent_orange,
        "[CẦN KIỂM CHỨNG]": pal.text_muted,
    }
    lines = [ln.strip() for ln in bullets if ln and ln.strip()]
    for ln in lines:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(space_after_pt)
        p.paragraph_format.line_spacing = 1.18

        already_numbered = len(ln) >= 2 and ln[0].isdigit() and ln[1] in {".", ")"}
        prefix = "• " if (use_bullet_prefix and not already_numbered) else ""
        if prefix:
            p.paragraph_format.left_indent = Inches(0.18)
            p.paragraph_format.first_line_indent = Inches(-0.14)

        matched_tag = next((t for t in _EVIDENCE_TAGS if ln.startswith(t)), None)
        if matched_tag is not None:
            rest = ln[len(matched_tag) :].lstrip()
            if prefix:
                _add_run(
                    p,
                    prefix,
                    font_family=deck_spec.font_family,
                    font_pt=font_pt,
                    color_hex=body_color,
                )
            _add_run(
                p,
                matched_tag + (" " if rest else ""),
                font_family=deck_spec.font_family,
                font_pt=font_pt,
                color_hex=tag_colors[matched_tag],
                bold=True,
            )
            if rest:
                _add_run(
                    p,
                    rest,
                    font_family=deck_spec.font_family,
                    font_pt=font_pt,
                    color_hex=body_color,
                    italic=italic,
                )
        else:
            _add_run(
                p,
                f"{prefix}{ln}",
                font_family=deck_spec.font_family,
                font_pt=font_pt,
                color_hex=body_color,
                italic=italic,
            )


def _add_chart_image(
    doc: Document,
    img_path: Path,
    *,
    max_width_in: float = 6.5,
    max_height_in: float = 4.6,
) -> None:
    with Image.open(img_path) as im:
        img_w, img_h = im.size
    if img_w <= 0 or img_h <= 0:
        raise ValueError(f"Ảnh biểu đồ không hợp lệ: {img_path}")

    ratio = img_w / img_h
    fit_w = max_width_in
    fit_h = fit_w / ratio
    if fit_h > max_height_in:
        fit_h = max_height_in
        fit_w = fit_h * ratio

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(3)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    run = p.add_run()
    run.add_picture(str(img_path), width=Inches(fit_w), height=Inches(fit_h))


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:shd"))
    if existing is not None:
        tc_pr.remove(existing)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex.strip().lstrip("#").upper())
    tc_pr.append(shd)


def _set_cell_margins(cell, *, top_dxa: int = 45, bottom_dxa: int = 45, left_dxa: int = 55, right_dxa: int = 55) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcMar"))
    if existing is not None:
        tc_pr.remove(existing)
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top_dxa), ("bottom", bottom_dxa), ("left", left_dxa), ("right", right_dxa)):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), str(val))
        el.set(qn("w:type"), "dxa")
        tc_mar.append(el)
    tc_pr.append(tc_mar)


def _set_cell_borders(cell, border_hex: str, size_eighths: int = 4) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcBorders"))
    if existing is not None:
        tc_pr.remove(existing)
    borders = OxmlElement("w:tcBorders")
    hex_clean = border_hex.strip().lstrip("#").upper()
    for edge in ("top", "bottom"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), str(size_eighths))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), hex_clean)
        borders.append(el)
    for side in ("left", "right"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "none")
        borders.append(el)
    tc_pr.append(borders)


def _set_cell_width_dxa(cell, width_dxa: int) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcW"))
    if existing is not None:
        tc_pr.remove(existing)
    tc_w = OxmlElement("w:tcW")
    tc_w.set(qn("w:w"), str(width_dxa))
    tc_w.set(qn("w:type"), "dxa")
    tc_pr.append(tc_w)


def _set_row_xml_props(row, *, cant_split: bool = True, is_header: bool = False) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    if cant_split and tr_pr.find(qn("w:cantSplit")) is None:
        tr_pr.append(OxmlElement("w:cantSplit"))
    if is_header and tr_pr.find(qn("w:tblHeader")) is None:
        tr_pr.append(OxmlElement("w:tblHeader"))


def _configure_fixed_table_widths(table, col_widths_in: list[float]) -> list[int]:
    total_in = sum(col_widths_in)
    total_dxa = int(round(total_in * 1440))
    col_dxas = [int(round(w * 1440)) for w in col_widths_in]
    if col_dxas:
        col_dxas[-1] += total_dxa - sum(col_dxas)

    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    tbl_pr = table._tbl.tblPr
    for tag in ("w:tblW", "w:tblLayout"):
        ex = tbl_pr.find(qn(tag))
        if ex is not None:
            tbl_pr.remove(ex)

    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(total_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)

    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)

    ex_grid = table._tbl.find(qn("w:tblGrid"))
    if ex_grid is not None:
        table._tbl.remove(ex_grid)
    tbl_grid = OxmlElement("w:tblGrid")
    for w_dxa in col_dxas:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(w_dxa))
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)
    return col_dxas


def _populate_table_cell(
    cell,
    text: str,
    *,
    width_dxa: int,
    bg_hex: str,
    border_hex: str,
    border_eighths: int,
    font_family: str,
    font_pt: float,
    color_hex: str,
    bold: bool = False,
    italic: bool = False,
    align: str = "left",
) -> None:
    _set_cell_width_dxa(cell, width_dxa)
    _set_cell_shading(cell, bg_hex)
    _set_cell_margins(cell)
    _set_cell_borders(cell, border_hex, size_eighths=border_eighths)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER

    p = cell.paragraphs[0]
    p.alignment = _ALIGN_DOCX.get(align, WD_ALIGN_PARAGRAPH.LEFT)
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.08
    _add_run(
        p,
        text,
        font_family=font_family,
        font_pt=font_pt,
        color_hex=color_hex,
        bold=bold,
        italic=italic,
    )


def _render_kpi_table_docx(
    doc: Document,
    *,
    slide_spec: SlideSpec,
    device: str,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    narrative_result: NarrativeGenerationResult,
    section_prefix: str,
) -> None:
    pal = deck_spec.palette
    table_spec = slide_spec.tables[0]
    _add_section_heading(
        doc,
        f"{section_prefix} {_resolve_slide_title(slide_spec, bundle, site_config)}",
        deck_spec,
        level=2,
    )

    rows = [r for r in bundle.kpi_rows if r.device == device and r.show_in_kpi_table]
    formatted_rows = [_format_kpi_row_texts(r) for r in rows]

    # Scale slide_spec column widths proportionally to fit 10.65" A4 landscape content area (11.69" - 1.0" margins)
    raw_widths = [c.width_in for c in table_spec.columns]
    raw_sum = sum(raw_widths) or 1.0
    landscape_widths = [w * (10.65 / raw_sum) for w in raw_widths]

    table = doc.add_table(rows=len(rows) + 1, cols=len(table_spec.columns))
    col_dxas = _configure_fixed_table_widths(table, landscape_widths)

    # Header row
    hdr_row = table.rows[0]
    _set_row_xml_props(hdr_row, cant_split=True, is_header=True)
    for c_idx, col in enumerate(table_spec.columns):
        _populate_table_cell(
            hdr_row.cells[c_idx],
            col.header,
            width_dxa=col_dxas[c_idx],
            bg_hex=pal.header_navy,
            border_hex=pal.header_navy,
            border_eighths=6,
            font_family=deck_spec.font_family,
            font_pt=8.5,
            color_hex="#FFFFFF",
            bold=True,
            italic=False,
            align=col.align,
        )

    # Data rows with run-level colors strictly from raw floats via resolve_kpi_cell_color
    for r_idx, (row, row_dict) in enumerate(zip(rows, formatted_rows), start=1):
        tbl_row = table.rows[r_idx]
        _set_row_xml_props(tbl_row, cant_split=True, is_header=False)
        is_cd = row.table_bucket == "cross_device_known" or row.box_id == "cross_device_known"
        bg_hex = "#F1F5F9" if is_cd else ("#FFFFFF" if r_idx % 2 == 1 else pal.card_bg)

        for c_idx, col in enumerate(table_spec.columns):
            color_hex = resolve_kpi_cell_color(col.key, row, site_config.thresholds, pal)
            _populate_table_cell(
                tbl_row.cells[c_idx],
                row_dict[col.key],
                width_dxa=col_dxas[c_idx],
                bg_hex=bg_hex,
                border_hex=pal.border_light,
                border_eighths=4,
                font_family=deck_spec.font_family,
                font_pt=8.5,
                color_hex=color_hex,
                bold=(not is_cd) and (col.key in {"display_name", "verdict"}),
                italic=is_cd,
                align=col.align,
            )

    sum_rendered = narrative_result.rendered_drafts.get((slide_spec.id, "summary_box"))
    if sum_rendered and sum_rendered.bullets:
        p_sum_lbl = doc.add_paragraph()
        p_sum_lbl.paragraph_format.space_before = Pt(5)
        p_sum_lbl.paragraph_format.space_after = Pt(2)
        p_sum_lbl.paragraph_format.keep_with_next = True
        _add_run(
            p_sum_lbl,
            f"Tóm tắt biến động ({'PC' if device == 'pc' else 'Mobile'}):",
            font_family=deck_spec.font_family,
            font_pt=9.5,
            color_hex=pal.header_navy,
            bold=True,
        )
        _add_bullets(doc, sum_rendered.bullets, deck_spec, font_pt=9.5, use_bullet_prefix=True)

    fn_rendered = narrative_result.rendered_drafts.get((slide_spec.id, "footnote"))
    fn_default = fn_rendered.bullets[0] if (fn_rendered and fn_rendered.bullets) else ""
    fn_text = _build_kpi_footnote(device, bundle, fn_default, site_config=site_config)
    if fn_text:
        _add_bullets(
            doc,
            [fn_text],
            deck_spec,
            font_pt=8.5,
            use_bullet_prefix=False,
            color_hex=pal.text_muted,
            italic=True,
            space_after_pt=6.0,
        )


def _draft_bullets(
    narrative_result: NarrativeGenerationResult,
    slide_id: str,
    section_key: str,
) -> list[str]:
    rendered = narrative_result.rendered_drafts.get((slide_id, section_key))
    return list(rendered.bullets) if rendered else []


def build_docx_report(
    *,
    dataset: LoadedDataset,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    charts_result: ChartGenerationResult,
    narrative_result: NarrativeGenerationResult,
    audit_result: AuditExportResult,
    output_path: Union[str, Path],
) -> Path:
    """Build a Canva-ready, executive Microsoft Word (.docx) report mirroring the 14-slide DeckSpec."""
    _ = dataset
    pal = deck_spec.palette
    font_family = deck_spec.font_family
    spec_by_id = {s.id: s for s in deck_spec.slides}

    doc = Document()

    # Configure Normal, Heading 1, and Heading 2 styles cleanly to Segoe UI & brand palette
    normal_style = doc.styles["Normal"]
    normal_style.font.name = font_family
    normal_style.font.size = Pt(10.0)
    normal_style.font.color.rgb = _docx_rgb(pal.text_dark)
    _set_element_rfonts(normal_style.element.get_or_add_rPr(), font_family)

    for h_name, h_pt in (("Heading 1", 14.0), ("Heading 2", 11.5)):
        h_style = doc.styles[h_name]
        h_style.font.name = font_family
        h_style.font.size = Pt(h_pt)
        h_style.font.bold = True
        h_style.font.color.rgb = _docx_rgb(pal.header_navy)
        _set_element_rfonts(h_style.element.get_or_add_rPr(), font_family)

    # ------------------------------------------------------------------
    # Section 0 (Portrait): Cover + Scope + Mục 1 + Mục 2
    # ------------------------------------------------------------------
    sec0 = doc.sections[0]
    _apply_portrait_geometry(sec0)
    _configure_section_header_footer(
        sec0,
        site_name=site_config.metadata.site_display_name,
        site_id=bundle.site_id,
        full_label=bundle.period.labels.full_label,
        deck_spec=deck_spec,
    )

    # Trang bìa / Mở đầu
    p_kicker = doc.add_paragraph()
    p_kicker.paragraph_format.space_before = Pt(4)
    p_kicker.paragraph_format.space_after = Pt(2)
    _add_run(
        p_kicker,
        f"BÁO CÁO PHÂN TÍCH ĐỊNH KỲ — {site_config.metadata.site_display_name.upper()}",
        font_family=font_family,
        font_pt=10.0,
        color_hex=pal.accent_orange,
        bold=True,
    )

    cover_titles = _draft_bullets(narrative_result, "cover", "cover_title")
    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_before = Pt(0)
    p_title.paragraph_format.space_after = Pt(4)
    _add_run(
        p_title,
        cover_titles[0] if cover_titles else f"BÁO CÁO HIỆU QUẢ HỆ THỐNG BOX REC — {site_config.metadata.site_display_name.upper()}",
        font_family=font_family,
        font_pt=19.0,
        color_hex=pal.header_navy,
        bold=True,
    )
    _set_paragraph_bottom_border(p_title, pal.accent_orange, size_eighths=16)

    cover_subs = _draft_bullets(narrative_result, "cover", "cover_subtitle")
    if cover_subs:
        _add_bullets(doc, cover_subs, deck_spec, font_pt=11.0, use_bullet_prefix=False, color_hex=pal.text_dark)
    cover_meta = _draft_bullets(narrative_result, "cover", "cover_meta")
    if cover_meta:
        _add_bullets(doc, cover_meta, deck_spec, font_pt=9.5, use_bullet_prefix=False, color_hex=pal.text_muted)

    _add_section_heading(doc, "Mục tiêu & Phạm vi Phân tích", deck_spec, level=2)
    _add_bullets(doc, _draft_bullets(narrative_result, "scope_objectives", "objectives_body"), deck_spec, font_pt=10.0)
    _add_bullets(doc, _draft_bullets(narrative_result, "scope_objectives", "scope_body"), deck_spec, font_pt=10.0)

    # Mục 1 — Tóm tắt điều hành (Key Insights & Đề xuất)
    _add_section_heading(
        doc,
        f"Mục 1 — {_resolve_slide_title(spec_by_id['executive_summary'], bundle, site_config)}",
        deck_spec,
        level=1,
    )
    for sec_key, sub_heading in (
        ("tier_good", "1.1 Nhóm Tốt (Đạt ngưỡng)"),
        ("tier_neutral", "1.2 Nhóm Trung tính / Cần theo dõi"),
        ("tier_weak", "1.3 Nhóm Yếu / Cần tối ưu"),
        ("rec_priority_1", "1.4 Đề xuất Hành động — Ưu tiên 1"),
        ("rec_priority_2", "1.5 Đề xuất Hành động — Ưu tiên 2"),
    ):
        _add_section_heading(doc, sub_heading, deck_spec, level=2)
        _add_bullets(
            doc,
            _draft_bullets(narrative_result, "executive_summary", sec_key),
            deck_spec,
            font_pt=10.0,
            use_bullet_prefix=not sec_key.startswith("rec_"),
        )

    # Mục 2 — Bối cảnh Traffic nền & Hiệu quả Detail Page
    _add_section_heading(
        doc,
        f"Mục 2 — Bối cảnh Traffic nền & Hiệu quả Trang Detail ({bundle.period.labels.full_label})",
        deck_spec,
        level=1,
    )
    for sub_idx, slide_id, chart_id, has_footnote in (
        ("2.1", "site_traffic_overview", "fig1_traffic", False),
        ("2.2", "detail_overview", "fig2_detail", True),
        ("2.3", "internal_navigation_share", "fig3_share", True),
    ):
        s_spec = spec_by_id[slide_id]
        _add_section_heading(
            doc,
            f"{sub_idx} {_resolve_slide_title(s_spec, bundle, site_config)}",
            deck_spec,
            level=2,
        )
        _add_chart_image(doc, charts_result.artifacts[chart_id].path, max_width_in=6.5, max_height_in=4.5)
        _add_bullets(doc, _draft_bullets(narrative_result, slide_id, "insights_body"), deck_spec, font_pt=10.0)
        if has_footnote:
            _add_bullets(
                doc,
                _draft_bullets(narrative_result, slide_id, "footnote"),
                deck_spec,
                font_pt=8.5,
                use_bullet_prefix=False,
                color_hex=pal.text_muted,
                italic=True,
            )

    # ------------------------------------------------------------------
    # Section 1 (Landscape): Mục 3 — Bảng KPI 12 cột PC & Mobile
    # ------------------------------------------------------------------
    sec1 = doc.add_section(WD_SECTION.NEW_PAGE)
    _apply_landscape_geometry(sec1)
    _configure_section_header_footer(
        sec1,
        site_name=site_config.metadata.site_display_name,
        site_id=bundle.site_id,
        full_label=bundle.period.labels.full_label,
        deck_spec=deck_spec,
    )

    _add_section_heading(
        doc,
        f"Mục 3 — Bảng Hiệu quả Chi tiết Từng Box (PC & Mobile — {bundle.period.labels.full_label})",
        deck_spec,
        level=1,
    )
    _add_section_heading(doc, "Quy ước Phân loại 2 Tầng & Trạng thái Sơ đồ Giao diện", deck_spec, level=2)
    _add_bullets(doc, _draft_bullets(narrative_result, "section_box_kpi", "classification_rules"), deck_spec, font_pt=9.5)
    _add_bullets(doc, _draft_bullets(narrative_result, "section_box_kpi", "ui_layout_summary"), deck_spec, font_pt=9.5)

    _render_kpi_table_docx(
        doc,
        slide_spec=spec_by_id["pc_kpi_table"],
        device="pc",
        bundle=bundle,
        site_config=site_config,
        deck_spec=deck_spec,
        narrative_result=narrative_result,
        section_prefix="3.1",
    )
    _render_kpi_table_docx(
        doc,
        slide_spec=spec_by_id["mob_kpi_table"],
        device="mob",
        bundle=bundle,
        site_config=site_config,
        deck_spec=deck_spec,
        narrative_result=narrative_result,
        section_prefix="3.2",
    )

    # ------------------------------------------------------------------
    # Section 2 (Portrait): Mục 4 + Mục 5
    # ------------------------------------------------------------------
    sec2 = doc.add_section(WD_SECTION.NEW_PAGE)
    _apply_portrait_geometry(sec2)
    _configure_section_header_footer(
        sec2,
        site_name=site_config.metadata.site_display_name,
        site_id=bundle.site_id,
        full_label=bundle.period.labels.full_label,
        deck_spec=deck_spec,
    )

    _add_section_heading(
        doc,
        "Mục 4 — Mổ xẻ Điểm nghẽn & Độ bền Biến động",
        deck_spec,
        level=1,
    )
    for sub_idx, slide_id, chart_id in (
        ("4.1", "btv_vs_alg", "fig4_btv_vs_alg"),
        ("4.2", "pc_mob_divergence", "fig5_divergence"),
    ):
        s_spec = spec_by_id[slide_id]
        _add_section_heading(
            doc,
            f"{sub_idx} {_resolve_slide_title(s_spec, bundle, site_config)}",
            deck_spec,
            level=2,
        )
        _add_chart_image(doc, charts_result.artifacts[chart_id].path, max_width_in=6.5, max_height_in=4.5)
        _add_bullets(doc, _draft_bullets(narrative_result, slide_id, "insights_body"), deck_spec, font_pt=10.0)

    # Mục 5 — Phụ lục Kiểm toán (run_manifest.json + thư mục charts/ cho Canva)
    manifest_spec = spec_by_id["audit_manifest"]
    _add_section_heading(
        doc,
        f"Mục 5 — {_resolve_slide_title(manifest_spec, bundle, site_config)}",
        deck_spec,
        level=1,
    )
    manifest_rows = _build_manifest_rows(audit_result.manifest, bundle)
    manifest_rows.append(
        {
            "field": "Thư mục Biểu đồ PNG (charts/)",
            "value": f"{charts_result.output_dir} (5 file PNG 200 DPI gốc phục vụ thiết kế Canva)",
        }
    )

    m_table = doc.add_table(rows=len(manifest_rows) + 1, cols=2)
    m_dxas = _configure_fixed_table_widths(m_table, [2.1, 4.65])
    m_hdr = m_table.rows[0]
    _set_row_xml_props(m_hdr, cant_split=True, is_header=True)
    for c_idx, col_spec in enumerate(manifest_spec.tables[0].columns):
        _populate_table_cell(
            m_hdr.cells[c_idx],
            col_spec.header,
            width_dxa=m_dxas[c_idx],
            bg_hex=pal.header_navy,
            border_hex=pal.header_navy,
            border_eighths=6,
            font_family=font_family,
            font_pt=9.0,
            color_hex="#FFFFFF",
            bold=True,
            align="left",
        )

    for r_idx, row_dict in enumerate(manifest_rows, start=1):
        m_row = m_table.rows[r_idx]
        _set_row_xml_props(m_row, cant_split=True, is_header=False)
        bg_hex = "#FFFFFF" if r_idx % 2 == 1 else pal.card_bg
        for c_idx, key in enumerate(("field", "value")):
            _populate_table_cell(
                m_row.cells[c_idx],
                row_dict[key],
                width_dxa=m_dxas[c_idx],
                bg_hex=bg_hex,
                border_hex=pal.border_light,
                border_eighths=4,
                font_family=font_family,
                font_pt=9.0,
                color_hex=pal.header_navy if key == "field" else pal.text_dark,
                bold=(key == "field"),
                align="left",
            )

    audit_notes = _draft_bullets(narrative_result, "audit_manifest", "audit_note")
    if audit_notes:
        p_sp = doc.add_paragraph()
        p_sp.paragraph_format.space_before = Pt(4)
        p_sp.paragraph_format.space_after = Pt(0)
        _add_bullets(
            doc,
            audit_notes,
            deck_spec,
            font_pt=9.0,
            use_bullet_prefix=False,
            color_hex=pal.text_muted,
            italic=True,
        )

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path
