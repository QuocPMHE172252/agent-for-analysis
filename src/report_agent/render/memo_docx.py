"""Minimal standalone Markdown -> Word (.docx) renderer for analyst memos (Canva-ready)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Sequence, Union

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

_FONT_NAME = "Segoe UI"
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
_HEADLINE_HEADING_RE = re.compile(r"^headline\b", re.IGNORECASE)
_APPENDIX_HEADING_RE = re.compile(r"\bphụ\s+lục\b", re.IGNORECASE)
_IMAGE_RE = re.compile(r"^(?:[-*+]\s+)?!\[([^\]]*)\]\(([^)]+)\)\s*$")
_BULLET_RE = re.compile(r"^[-*]\s+(.*)$")
_ORDERED_RE = re.compile(r"^\d+\.\s+(.*)$")
_INLINE_RE = re.compile(
    r"(\*\*(?!\s)(?:(?!\*\*).)+(?<!\s)\*\*|`[^`]+`|\*(?!\s)(?:[^*\n`]|`[^`\n]+`)+(?<!\s)\*)"
)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_INLINE_BOLD_RE = re.compile(r"\*\*(?!\s)(?:(?!\*\*).)+(?<!\s)\*\*")
_FOOTNOTE_STAR_RE = re.compile(r"\(\*\d+\)")
_FOOTNOTE_LINE_RE = re.compile(r"^\(\*\d+\)\s+")
_HR_RE = re.compile(r"^[-*_]{3,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$")
_SIGNAL_POS_RE = re.compile(r"^\+\s*(\d+(?:,\d{3})*(?:\.\d+)?)")
_SIGNAL_NEG_RE = re.compile(r"^[-−]\s*(\d+(?:,\d{3})*(?:\.\d+)?)")
_PCT_VALUE_RE = re.compile(r"^([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*%$")
_EVIDENCE_TAG_RE = re.compile(
    r"(\[(?:SỐ LIỆU|ƯU TIÊN HÀNH ĐỘNG|GIẢ THUYẾT|CẦN XÁC NHẬN)\])"
)
_EVIDENCE_TAG_COLORS: dict[str, RGBColor] = {
    "[SỐ LIỆU]": RGBColor(0x0F, 0x3D, 0x6E),
    "[ƯU TIÊN HÀNH ĐỘNG]": RGBColor(0x0F, 0x3D, 0x6E),
    "[GIẢ THUYẾT]": RGBColor(0xB4, 0x53, 0x09),
    "[CẦN XÁC NHẬN]": RGBColor(0x9B, 0x1C, 0x1C),
}
_COLOR_SIGNAL_UP = RGBColor(0x1E, 0x7E, 0x34)
_COLOR_SIGNAL_DOWN = RGBColor(0xC0, 0x39, 0x2B)
_COLOR_SIGNAL_NM = RGBColor(0x6C, 0x75, 0x7D)
_COLOR_THRESHOLD_WARN = RGBColor(0xB9, 0x1C, 0x1C)
_COLOR_FOOTNOTE = RGBColor(0x55, 0x55, 0x55)
_COLOR_HEADER_FOOTER = RGBColor(0x6C, 0x75, 0x7D)
_CALLOUT_BG_HEX = "F4F7FA"
_CALLOUT_BORDER_HEX = "0F3D6E"
_TOTAL_ROW_BG_HEX = "EBF1F6"
_DEFAULT_FOOTER_LEFT_TEXT = "Báo cáo phân tích nội bộ · Weekly Analyst Memo"
_MAX_IMAGE_WIDTH_IN = 6.2
_MAX_IMAGE_HEIGHT_IN = 6.8
_PROTECT_SPAN_RE = re.compile(r"\]\([^)]+\)|https?://\S+")
_PAREN_CALL_IDS_RE = re.compile(
    r"\(\s*(?:(?:nguồn|source|ref|refs|xem)\s*[:;]?\s*)?`?c-\d{3,}`?(?:\s*[,;/]\s*`?c-\d{3,}`?)*\s*\)",
    re.IGNORECASE,
)
_BARE_CALL_ID_RE = re.compile(r"(?<![A-Za-z0-9_])`?c-\d{3,}`?(?![A-Za-z0-9_])", re.IGNORECASE)


def _strip_audit_refs_from_text(text: str) -> str:
    """Remove tool call_id citations such as (c-0001) or (c-0016, c-0017) and tidy spacing."""
    placeholders: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        idx = len(placeholders)
        placeholders.append(match.group(0))
        return f"\x00LINK{idx}\x00"

    cleaned = _PROTECT_SPAN_RE.sub(_stash, text)
    if not _PAREN_CALL_IDS_RE.search(cleaned) and not _BARE_CALL_ID_RE.search(cleaned):
        return text.rstrip()
    cleaned = _PAREN_CALL_IDS_RE.sub("", cleaned)
    cleaned = _BARE_CALL_ID_RE.sub("", cleaned)
    cleaned = re.sub(r"\(\s*[,;:–—·]+\s*|\(\s*-\s+(?!\d)", "(", cleaned)
    cleaned = re.sub(r"\s*[,;:\-–—·]+\s*\)", ")", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\[\s*\]", "", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\([ \t]+", "(", cleaned)
    cleaned = re.sub(r"[ \t]+\)", ")", cleaned)
    cleaned = re.sub(r"\s+([|])", r" \1", cleaned)
    cleaned = re.sub(r"([|])\s+", r"\1 ", cleaned)

    for idx, original in enumerate(placeholders):
        cleaned = cleaned.replace(f"\x00LINK{idx}\x00", original)
    return cleaned.rstrip()


def _strip_audit_refs_markdown(markdown: str) -> str:
    """Strip audit call_id references from Markdown lines while preserving indentation and image paths."""
    out_lines: list[str] = []
    for raw_line in markdown.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            out_lines.append(raw_line)
            continue
        indent_len = len(raw_line) - len(raw_line.lstrip(" \t"))
        indent = raw_line[:indent_len]

        img_match = _IMAGE_RE.match(stripped)
        if img_match:
            clean_alt = _strip_audit_refs_from_text(img_match.group(1)).strip()
            out_lines.append(f"{indent}![{clean_alt}]({img_match.group(2)})")
            continue

        cleaned_body = _strip_audit_refs_from_text(stripped).lstrip()
        out_lines.append(f"{indent}{cleaned_body}")
    return "\n".join(out_lines)


def _apply_font(style_or_run, font_name: str = _FONT_NAME, size_pt: Optional[float] = None, bold: Optional[bool] = None) -> None:
    font = style_or_run.font
    font.name = font_name
    if size_pt is not None:
        font.size = Pt(size_pt)
    if bold is not None:
        font.bold = bold
    element = style_or_run.element
    r_pr = element.find(qn("w:rPr"))
    if r_pr is None:
        r_pr = OxmlElement("w:rPr")
        element.insert(0, r_pr)
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        r_fonts.set(qn(attr), font_name)


def _shade_cell(cell, fill_hex: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _unwrap_outer_italic(text: str) -> tuple[str, bool]:
    """Unwrap paragraph-level *...* italic wrapper while allowing nested **bold** and `code`."""
    if len(text) < 3:
        return text, False
    if not (text.startswith("*") and not text.startswith("**")):
        return text, False
    if not (text.endswith("*") and not text.endswith("**")):
        return text, False
    inner = text[1:-1]
    if not inner or inner[0].isspace() or inner[-1].isspace():
        return text, False
    # Reject separate italic spans like "*một* và *hai*" by checking for stray single '*'
    residual = _INLINE_CODE_RE.sub("", inner)
    residual = _INLINE_BOLD_RE.sub("", residual)
    residual = _FOOTNOTE_STAR_RE.sub("", residual)
    if "*" in residual:
        return text, False
    return inner, True


def _extract_doc_title(markdown: str) -> str:
    """Extract a concise document title from the first H1 heading for running headers."""
    for raw_line in markdown.splitlines():
        m = _HEADING_RE.match(raw_line.strip())
        if m and len(m.group(1)) == 1:
            clean = re.sub(r"[*`]+", "", m.group(2)).strip()
            if len(clean) > 78:
                clean = clean[:75].rstrip(" ·—-:,;") + "…"
            if clean:
                return clean
    return "Weekly Analyst Memo"


def _append_xml_field(
    paragraph,
    field_name: str,
    *,
    size_pt: float = 8.0,
    color_hex: str = "6C757D",
) -> None:
    """Append a native Word XML w:fldSimple field (e.g. PAGE, NUMPAGES)."""
    sz_half_pt = str(int(round(size_pt * 2)))
    fld = parse_xml(
        f'<w:fldSimple {nsdecls("w")} w:instr=" {field_name} ">'
        "<w:r>"
        "<w:rPr>"
        f'<w:rFonts w:ascii="{_FONT_NAME}" w:hAnsi="{_FONT_NAME}" '
        f'w:cs="{_FONT_NAME}" w:eastAsia="{_FONT_NAME}"/>'
        f'<w:color w:val="{color_hex}"/>'
        f'<w:sz w:val="{sz_half_pt}"/>'
        f'<w:szCs w:val="{sz_half_pt}"/>'
        "</w:rPr>"
        "<w:t>1</w:t>"
        "</w:r>"
        "</w:fldSimple>"
    )
    paragraph._p.append(fld)


def _resolve_footer_left_text(
    *,
    site_display_name: Optional[str] = None,
    footer_left_text: Optional[str] = None,
) -> str:
    if footer_left_text is not None and footer_left_text.strip():
        return footer_left_text.strip()
    if site_display_name is not None and site_display_name.strip():
        return f"Báo cáo nội bộ · {site_display_name.strip()}"
    return _DEFAULT_FOOTER_LEFT_TEXT


def _configure_header_footer(
    section,
    doc_title: str,
    *,
    footer_left_text: str = _DEFAULT_FOOTER_LEFT_TEXT,
) -> None:
    """Configure running header (right-aligned title) and footer (left label + right PAGE/NUMPAGES)."""
    section.header_distance = Inches(0.35)
    section.footer_distance = Inches(0.35)
    usable_in = (
        section.page_width.inches
        - section.left_margin.inches
        - section.right_margin.inches
    )

    # Header: concise title right-aligned, 8pt muted gray, thin bottom border
    header = section.header
    header.is_linked_to_previous = False
    hp = header.paragraphs[0]
    hp.text = ""
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hp.paragraph_format.space_before = Pt(0)
    hp.paragraph_format.space_after = Pt(2)
    hp_pr = hp._p.get_or_add_pPr()
    existing_hbdr = hp_pr.find(qn("w:pBdr"))
    if existing_hbdr is not None:
        hp_pr.remove(existing_hbdr)
    hp_pr.append(
        parse_xml(
            f'<w:pBdr {nsdecls("w")}>'
            '<w:bottom w:val="single" w:sz="4" w:space="2" w:color="D0D7DE"/>'
            "</w:pBdr>"
        )
    )
    h_run = hp.add_run(doc_title)
    _apply_font(h_run, size_pt=8.0, bold=False)
    h_run.font.color.rgb = _COLOR_HEADER_FOOTER

    # Footer: left branding + right-tabbed "Trang PAGE / NUMPAGES"
    footer = section.footer
    footer.is_linked_to_previous = False
    fp = footer.paragraphs[0]
    fp.text = ""
    fp.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fp.paragraph_format.space_before = Pt(2)
    fp.paragraph_format.space_after = Pt(0)
    fp.paragraph_format.tab_stops.clear_all()
    fp.paragraph_format.tab_stops.add_tab_stop(Inches(usable_in), WD_TAB_ALIGNMENT.RIGHT)
    fp_pr = fp._p.get_or_add_pPr()
    existing_fbdr = fp_pr.find(qn("w:pBdr"))
    if existing_fbdr is not None:
        fp_pr.remove(existing_fbdr)
    fp_pr.append(
        parse_xml(
            f'<w:pBdr {nsdecls("w")}>'
            '<w:top w:val="single" w:sz="4" w:space="2" w:color="D0D7DE"/>'
            "</w:pBdr>"
        )
    )
    f_left = fp.add_run(f"{footer_left_text}\tTrang ")
    _apply_font(f_left, size_pt=8.0, bold=False)
    f_left.font.color.rgb = _COLOR_HEADER_FOOTER
    _append_xml_field(fp, "PAGE", size_pt=8.0, color_hex="6C757D")
    f_sep = fp.add_run(" / ")
    _apply_font(f_sep, size_pt=8.0, bold=False)
    f_sep.font.color.rgb = _COLOR_HEADER_FOOTER
    _append_xml_field(fp, "NUMPAGES", size_pt=8.0, color_hex="6C757D")


def _ensure_landscape_section(
    doc: Document,
    *,
    doc_title: str = "Weekly Analyst Memo",
    footer_left_text: str = _DEFAULT_FOOTER_LEFT_TEXT,
) -> None:
    """Switch active document section to A4 Landscape (0.60in L/R, 0.55in T/B margins)."""
    current = doc.sections[-1]
    if current.orientation == WD_ORIENT.LANDSCAPE:
        return
    if len(doc.paragraphs) > 0 or len(doc.tables) > 0:
        sec = doc.add_section(WD_SECTION.NEW_PAGE)
    else:
        sec = current
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width = Inches(11.69)
    sec.page_height = Inches(8.27)
    sec.left_margin = Inches(0.60)
    sec.right_margin = Inches(0.60)
    sec.top_margin = Inches(0.55)
    sec.bottom_margin = Inches(0.55)
    _configure_header_footer(sec, doc_title, footer_left_text=footer_left_text)


def _add_horizontal_rule(doc: Document) -> None:
    """Insert a subtle XML bottom-border horizontal rule (copy-clean without box-drawing chars)."""
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(6)
    p_pr = p._p.get_or_add_pPr()
    p_bdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        '<w:bottom w:val="single" w:sz="4" w:space="1" w:color="D0D7DE"/>'
        "</w:pBdr>"
    )
    p_pr.append(p_bdr)


def _parse_table_alignments(sep_line: str, col_count: int) -> list[WD_ALIGN_PARAGRAPH]:
    """Parse column alignments from a Markdown table separator line."""
    cells = _split_table_row(sep_line)
    aligns: list[WD_ALIGN_PARAGRAPH] = []
    for raw in cells[:col_count]:
        tok = raw.strip()
        if tok.startswith(":") and tok.endswith(":"):
            aligns.append(WD_ALIGN_PARAGRAPH.CENTER)
        elif tok.endswith(":"):
            aligns.append(WD_ALIGN_PARAGRAPH.RIGHT)
        else:
            aligns.append(WD_ALIGN_PARAGRAPH.LEFT)
    while len(aligns) < col_count:
        aligns.append(WD_ALIGN_PARAGRAPH.LEFT)
    return aligns


def _normalize_header_label(text: str) -> str:
    return re.sub(r"[*`]+", "", text).strip().lower()


def _compute_table_col_widths(header_cells: list[str], usable_width_in: float) -> list[float]:
    """Compute proportional column widths in inches for Appendix, Action Plan, and general tables."""
    col_count = len(header_cells)
    if col_count <= 0:
        return []
    norms = [_normalize_header_label(h) for h in header_cells]
    weights: list[float] = []

    if col_count >= 8:
        for h in norms:
            if "độ bền" in h or "do ben" in h or "bền" in h or "robust" in h:
                weights.append(1.65)
            elif "box" in h and "user" not in h:
                weights.append(1.55)
            elif "tỷ trọng" in h or "ty trong" in h or "user view" in h or "đóng góp" in h or "dong gop" in h:
                weights.append(0.80)
            elif "view/ngày" in h or "view/ngay" in h:
                weights.append(0.78)
            elif ("ctr" in h or "ctp" in h) and "wow" not in h:
                weights.append(0.68)
            else:
                weights.append(0.72)
    elif 5 <= col_count <= 6 and any(
        kw in " ".join(norms)
        for kw in ("hạng mục", "bộ phận", "tiêu chí", "ưu tiên", "đầu mối", "hạn chốt", "cá nhân")
    ):
        for h in norms:
            if "ưu tiên" in h or "mức độ" in h:
                weights.append(0.72)
            elif "cá nhân" in h or "phụ trách" in h:
                weights.append(0.78)
            elif "hạn chốt" in h or h == "hạn" or "deadline" in h:
                weights.append(0.82)
            elif "bộ phận" in h or "đầu mối" in h:
                weights.append(1.05)
            elif "hạng mục" in h or "việc" in h or "hành động" in h:
                weights.append(2.10)
            elif "tiêu chí" in h or "xong" in h or "kết quả" in h:
                weights.append(1.60)
            else:
                weights.append(1.00)
    else:
        for h in norms:
            weights.append(max(0.8, min(3.0, len(h) * 0.08 + 0.8)))

    total_w = sum(weights) or float(col_count)
    return [usable_width_in * (w / total_w) for w in weights]


def _apply_table_widths(tbl, col_widths_in: list[float]) -> None:
    """Apply fixed table layout, explicit tblW, tblGrid, and cell widths."""
    tbl.autofit = False
    dxa_widths = [max(240, int(round(w * 1440.0))) for w in col_widths_in]
    total_dxa = sum(dxa_widths)

    tbl_pr = tbl._tbl.tblPr
    if tbl_pr is not None:
        for tag in ("w:tblW", "w:tblLayout"):
            existing = tbl_pr.find(qn(tag))
            if existing is not None:
                tbl_pr.remove(existing)
        tbl_pr.append(parse_xml(f'<w:tblW {nsdecls("w")} w:w="{total_dxa}" w:type="dxa"/>'))
        tbl_pr.append(parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>'))

    tbl_grid = tbl._tbl.find(qn("w:tblGrid"))
    if tbl_grid is not None:
        tbl._tbl.remove(tbl_grid)
    new_grid = OxmlElement("w:tblGrid")
    for w_dxa in dxa_widths:
        grid_col = OxmlElement("w:gridCol")
        grid_col.set(qn("w:w"), str(w_dxa))
        new_grid.append(grid_col)
    if tbl_pr is not None:
        tbl_pr.addnext(new_grid)
    else:
        tbl._tbl.insert(0, new_grid)

    for c_idx, w_in in enumerate(col_widths_in):
        if c_idx < len(tbl.columns):
            tbl.columns[c_idx].width = Inches(w_in)

    for r_idx, row in enumerate(tbl.rows):
        tr_pr = row._tr.get_or_add_trPr()
        if r_idx == 0 and tr_pr.find(qn("w:tblHeader")) is None:
            tr_pr.append(OxmlElement("w:tblHeader"))
        if tr_pr.find(qn("w:cantSplit")) is None:
            tr_pr.append(OxmlElement("w:cantSplit"))
        for c_idx, w_in in enumerate(col_widths_in):
            cell = row.cells[c_idx]
            cell.width = Inches(w_in)
            tc_pr = cell._tc.get_or_add_tcPr()
            existing_tcw = tc_pr.find(qn("w:tcW"))
            if existing_tcw is not None:
                tc_pr.remove(existing_tcw)
            tc_pr.append(
                parse_xml(f'<w:tcW {nsdecls("w")} w:w="{dxa_widths[c_idx]}" w:type="dxa"/>')
            )


def _is_signal_column(header_text: str) -> bool:
    h = _normalize_header_label(header_text)
    return (
        "click wow" in h
        or "ctp wow" in h
        or "đóng góp" in h
        or "dong gop" in h
        or "(pp)" in h
    )


def _signal_color_for_value(val: str) -> Optional[RGBColor]:
    clean = re.sub(r"[*`]+", "", val).strip()
    if not clean:
        return None
    if clean.lower() == "n/m" or clean == "—":
        return _COLOR_SIGNAL_NM
    m_pos = _SIGNAL_POS_RE.match(clean)
    if m_pos:
        try:
            if float(m_pos.group(1).replace(",", "")) > 0.0:
                return _COLOR_SIGNAL_UP
        except ValueError:
            return None
    m_neg = _SIGNAL_NEG_RE.match(clean)
    if m_neg:
        try:
            if float(m_neg.group(1).replace(",", "")) > 0.0:
                return _COLOR_SIGNAL_DOWN
        except ValueError:
            return None
    return None


def _kpi_threshold_for_column(header_text: str) -> Optional[float]:
    h = _normalize_header_label(header_text)
    if "wow" in h or "(pp)" in h or "pp" in h:
        return None
    if "ctr" in h:
        return 2.0
    if "ctp" in h:
        return 10.0
    return None


def _is_below_kpi_threshold(val: str, threshold_pct: float) -> bool:
    clean = re.sub(r"[*`]+", "", val).strip()
    m = _PCT_VALUE_RE.match(clean)
    if not m:
        return False
    try:
        return float(m.group(1).replace(",", "")) < threshold_pct
    except ValueError:
        return False


def _is_total_row(row_vals: list[str]) -> bool:
    if not row_vals:
        return False
    first = _normalize_header_label(row_vals[0])
    return "tổng" in first or first.startswith("tong ") or first == "tong"


def _is_retention_proxy_row(
    row_vals: list[str],
    retention_labels: Optional[Sequence[str]] = None,
) -> bool:
    if not row_vals:
        return False
    first = _normalize_header_label(row_vals[0])
    if retention_labels:
        for lbl in retention_labels:
            norm = _normalize_header_label(lbl)
            if norm and norm in first:
                return True
        return False
    return "dành cho bạn - top" in first or "danh cho ban - top" in first or "foryou1" in first


def _append_plain_with_tags(
    paragraph,
    text: str,
    *,
    base_size_pt: float,
    base_bold: bool,
    base_italic: bool,
) -> None:
    pos = 0
    for m in _EVIDENCE_TAG_RE.finditer(text):
        if m.start() > pos:
            run = paragraph.add_run(text[pos : m.start()])
            _apply_font(run, size_pt=base_size_pt, bold=base_bold)
            if base_italic:
                run.italic = True
        tag = m.group(1)
        t_run = paragraph.add_run(tag)
        _apply_font(t_run, size_pt=base_size_pt, bold=True)
        if base_italic:
            t_run.italic = True
        t_run.font.color.rgb = _EVIDENCE_TAG_COLORS[tag]
        pos = m.end()
    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        _apply_font(run, size_pt=base_size_pt, bold=base_bold)
        if base_italic:
            run.italic = True


def _append_inline_runs(
    paragraph,
    text: str,
    *,
    base_size_pt: float = 10.0,
    base_bold: bool = False,
    base_italic: bool = False,
) -> None:
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            _append_plain_with_tags(
                paragraph,
                text[pos : match.start()],
                base_size_pt=base_size_pt,
                base_bold=base_bold,
                base_italic=base_italic,
            )
        token = match.group(0)
        if token.startswith("**") and token.endswith("**") and len(token) > 4:
            _append_inline_runs(
                paragraph,
                token[2:-2],
                base_size_pt=base_size_pt,
                base_bold=True,
                base_italic=base_italic,
            )
        elif token.startswith("`") and token.endswith("`") and len(token) > 2:
            inner = token[1:-1]
            if inner in _EVIDENCE_TAG_COLORS:
                run = paragraph.add_run(inner)
                _apply_font(run, size_pt=base_size_pt, bold=True)
                if base_italic:
                    run.italic = True
                run.font.color.rgb = _EVIDENCE_TAG_COLORS[inner]
            else:
                run = paragraph.add_run(inner)
                _apply_font(run, size_pt=base_size_pt - 0.5, bold=base_bold)
                if base_italic:
                    run.italic = True
                run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
        elif token.startswith("*") and token.endswith("*") and len(token) > 2:
            _append_inline_runs(
                paragraph,
                token[1:-1],
                base_size_pt=base_size_pt,
                base_bold=base_bold,
                base_italic=True,
            )
        pos = match.end()
    if pos < len(text):
        _append_plain_with_tags(
            paragraph,
            text[pos:],
            base_size_pt=base_size_pt,
            base_bold=base_bold,
            base_italic=base_italic,
        )


def _add_headline_callout_box(doc: Document, items: list[tuple[str, str]]) -> None:
    """Render Headline bullets inside a 1-column Executive Callout Box (3pt #0F3D6E left border, #F4F7FA bg)."""
    active_sec = doc.sections[-1]
    usable_width_in = (
        active_sec.page_width.inches
        - active_sec.left_margin.inches
        - active_sec.right_margin.inches
    )
    width_dxa = max(1440, int(round(usable_width_in * 1440.0)))

    tbl = doc.add_table(rows=1, cols=1)
    tbl.autofit = False
    tbl_pr = tbl._tbl.tblPr
    if tbl_pr is not None:
        for tag in ("w:tblW", "w:tblLayout", "w:tblBorders"):
            existing = tbl_pr.find(qn(tag))
            if existing is not None:
                tbl_pr.remove(existing)
        tbl_pr.append(parse_xml(f'<w:tblW {nsdecls("w")} w:w="{width_dxa}" w:type="dxa"/>'))
        tbl_pr.append(parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>'))
        tbl_pr.append(
            parse_xml(
                f'<w:tblBorders {nsdecls("w")}>'
                '<w:top w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
                f'<w:left w:val="single" w:sz="24" w:space="0" w:color="{_CALLOUT_BORDER_HEX}"/>'
                '<w:bottom w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
                '<w:right w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
                '<w:insideH w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
                '<w:insideV w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
                "</w:tblBorders>"
            )
        )

    tbl_grid = tbl._tbl.find(qn("w:tblGrid"))
    if tbl_grid is not None:
        tbl._tbl.remove(tbl_grid)
    new_grid = OxmlElement("w:tblGrid")
    grid_col = OxmlElement("w:gridCol")
    grid_col.set(qn("w:w"), str(width_dxa))
    new_grid.append(grid_col)
    if tbl_pr is not None:
        tbl_pr.addnext(new_grid)
    else:
        tbl._tbl.insert(0, new_grid)

    tbl.columns[0].width = Inches(usable_width_in)
    cell = tbl.rows[0].cells[0]
    cell.width = Inches(usable_width_in)
    _shade_cell(cell, _CALLOUT_BG_HEX)
    tc_pr = cell._tc.get_or_add_tcPr()
    existing_tcw = tc_pr.find(qn("w:tcW"))
    if existing_tcw is not None:
        tc_pr.remove(existing_tcw)
    tc_pr.append(parse_xml(f'<w:tcW {nsdecls("w")} w:w="{width_dxa}" w:type="dxa"/>'))
    existing_mar = tc_pr.find(qn("w:tcMar"))
    if existing_mar is not None:
        tc_pr.remove(existing_mar)
    tc_pr.append(
        parse_xml(
            f'<w:tcMar {nsdecls("w")}>'
            '<w:top w:w="100" w:type="dxa"/>'
            '<w:bottom w:w="100" w:type="dxa"/>'
            '<w:left w:w="180" w:type="dxa"/>'
            '<w:right w:w="160" w:type="dxa"/>'
            "</w:tcMar>"
        )
    )

    tr_pr = tbl.rows[0]._tr.get_or_add_trPr()
    if tr_pr.find(qn("w:cantSplit")) is None:
        tr_pr.append(OxmlElement("w:cantSplit"))

    for idx, (kind, item_text) in enumerate(items):
        p = cell.paragraphs[0] if idx == 0 else cell.add_paragraph()
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(2)
        if kind == "bullet":
            b_run = p.add_run("• ")
            _apply_font(b_run, size_pt=10.0, bold=True)
            b_run.font.color.rgb = RGBColor(0x0F, 0x3D, 0x6E)
            _append_inline_runs(p, item_text, base_size_pt=10.0)
        else:
            para_text, is_outer_italic = _unwrap_outer_italic(item_text)
            _append_inline_runs(p, para_text, base_size_pt=10.0, base_italic=is_outer_italic)


def _add_headline_callout_paragraphs(doc: Document, items: list[tuple[str, str]]) -> None:
    """Render non-bulleted Headline paragraphs with Callout border/shading while preserving table count."""
    for _, item_text in items:
        p = doc.add_paragraph(style="Normal")
        p.paragraph_format.left_indent = Inches(0.12)
        p.paragraph_format.space_before = Pt(3)
        p.paragraph_format.space_after = Pt(4)
        p_pr = p._p.get_or_add_pPr()
        p_pr.append(
            parse_xml(
                f'<w:pBdr {nsdecls("w")}>'
                f'<w:left w:val="single" w:sz="24" w:space="8" w:color="{_CALLOUT_BORDER_HEX}"/>'
                "</w:pBdr>"
            )
        )
        p_pr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{_CALLOUT_BG_HEX}"/>'))
        para_text, is_outer_italic = _unwrap_outer_italic(item_text)
        _append_inline_runs(p, para_text, base_size_pt=10.0, base_italic=is_outer_italic)


def _clean_image_target(raw_src: str) -> str:
    cleaned = raw_src.strip()
    if cleaned.startswith("<") and ">" in cleaned:
        cleaned = cleaned[1 : cleaned.index(">")].strip()
    else:
        cleaned = re.sub(r"""\s+(?:"[^"]*"|'[^']*')\s*$""", "", cleaned).strip()
    return cleaned.replace("\\", "/")


def _resolve_image_path(
    raw_src: str,
    base_dir: Path,
    output_path: Path,
    root_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Resolve Markdown image path securely within allowed roots (blocks traversal & outside absolute paths)."""
    cleaned = _clean_image_target(raw_src)
    if not cleaned:
        return None

    allowed_roots: list[Path] = [base_dir.resolve(), output_path.parent.resolve()]
    if root_dir is not None:
        allowed_roots.append((root_dir / "out").resolve())

    src_path = Path(cleaned)
    candidates: list[Path]
    if src_path.is_absolute():
        candidates = [src_path]
    else:
        candidates = [base_dir / src_path, output_path.parent / src_path]
        if root_dir is not None:
            candidates.append(root_dir / src_path)

    for cand in candidates:
        try:
            resolved = cand.resolve()
        except (OSError, ValueError):
            continue
        if not any(resolved.is_relative_to(root) for root in allowed_roots):
            continue
        if resolved.exists() and resolved.is_file():
            return resolved
    return None


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _configure_document_styles(
    doc: Document,
    *,
    doc_title: str = "Weekly Analyst Memo",
    footer_left_text: str = _DEFAULT_FOOTER_LEFT_TEXT,
) -> None:
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width = Inches(8.27)
    sec.page_height = Inches(11.69)
    sec.top_margin = Inches(0.75)
    sec.bottom_margin = Inches(0.75)
    sec.left_margin = Inches(0.75)
    sec.right_margin = Inches(0.75)
    _configure_header_footer(sec, doc_title, footer_left_text=footer_left_text)

    style_specs = {
        "Normal": (10.0, False, RGBColor(0x22, 0x22, 0x22)),
        "Heading 1": (16.0, True, RGBColor(0x0F, 0x3D, 0x6E)),
        "Heading 2": (13.0, True, RGBColor(0x1B, 0x4F, 0x72)),
        "Heading 3": (11.0, True, RGBColor(0x2E, 0x40, 0x53)),
        "Heading 4": (10.5, True, RGBColor(0x2E, 0x40, 0x53)),
    }
    for name, (sz, bold, color) in style_specs.items():
        if name in doc.styles:
            st = doc.styles[name]
            _apply_font(st, size_pt=sz, bold=bold)
            st.font.color.rgb = color

    heading_spacing = {
        "Heading 1": (0, 6),
        "Heading 2": (12, 4),
        "Heading 3": (9, 3),
        "Heading 4": (6, 2),
    }
    for name, (before_pt, after_pt) in heading_spacing.items():
        if name in doc.styles:
            st = doc.styles[name]
            st.paragraph_format.space_before = Pt(before_pt)
            st.paragraph_format.space_after = Pt(after_pt)
            st.paragraph_format.keep_with_next = True

    for list_style in ("List Bullet", "List Bullet 2", "List Bullet 3", "List Number"):
        if list_style in doc.styles:
            _apply_font(doc.styles[list_style], size_pt=10.0, bold=False)


def render_memo_docx(
    markdown: str,
    output_path: Union[Path, str],
    *,
    base_dir: Optional[Union[Path, str]] = None,
    root_dir: Optional[Union[Path, str]] = None,
    strip_audit_refs: bool = False,
    site_display_name: Optional[str] = None,
    footer_left_text: Optional[str] = None,
    retention_box_labels: Optional[Sequence[str]] = None,
) -> Path:
    """Render minimal Canva-friendly Markdown memo into an A4 Segoe UI Word document."""
    rendered_md = _strip_audit_refs_markdown(markdown) if strip_audit_refs else markdown
    doc_title = _extract_doc_title(rendered_md)
    resolved_footer_left = _resolve_footer_left_text(
        site_display_name=site_display_name,
        footer_left_text=footer_left_text,
    )

    doc = Document()
    _configure_document_styles(
        doc,
        doc_title=doc_title,
        footer_left_text=resolved_footer_left,
    )

    base = Path(base_dir) if base_dir is not None else Path.cwd()
    dst = Path(output_path)
    resolved_root = Path(root_dir) if root_dir is not None else None
    lines = rendered_md.splitlines()
    i = 0
    n = len(lines)

    while i < n:
        raw_line = lines[i]
        expanded_line = raw_line.expandtabs(4)
        leading_spaces = len(expanded_line) - len(expanded_line.lstrip(" "))
        stripped = raw_line.strip()

        if not stripped:
            i += 1
            continue

        # Horizontal rule (XML bottom border — zero box-drawing characters)
        if _HR_RE.match(stripped):
            _add_horizontal_rule(doc)
            i += 1
            continue

        # Headings (#, ##, ###, ####)
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            text = h_match.group(2).strip()
            if level <= 2 and _APPENDIX_HEADING_RE.search(text):
                _ensure_landscape_section(
                    doc,
                    doc_title=doc_title,
                    footer_left_text=resolved_footer_left,
                )
            style_name = f"Heading {level}"
            use_style = style_name if style_name in doc.styles else "Normal"
            p = doc.add_paragraph(style=use_style)
            if level == 4:
                p.paragraph_format.keep_with_next = True
                p.paragraph_format.space_before = Pt(6)
                p.paragraph_format.space_after = Pt(2)
            _append_inline_runs(
                p,
                text,
                base_size_pt={1: 16.0, 2: 13.0, 3: 11.0, 4: 10.5}[level],
                base_bold=True,
            )
            i += 1

            # Executive Callout Box for content directly under `## Headline`
            if level == 2 and _HEADLINE_HEADING_RE.match(re.sub(r"[*`]+", "", text).strip()):
                hl_items: list[tuple[str, str]] = []
                while i < n:
                    next_raw = lines[i]
                    next_stripped = next_raw.strip()
                    if not next_stripped:
                        i += 1
                        continue
                    if (
                        _HEADING_RE.match(next_stripped)
                        or _HR_RE.match(next_stripped)
                        or _IMAGE_RE.match(next_stripped)
                        or ("|" in next_stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()))
                    ):
                        break
                    bm = _BULLET_RE.match(next_stripped)
                    if bm:
                        hl_items.append(("bullet", bm.group(1)))
                    else:
                        hl_items.append(("para", next_stripped))
                    i += 1
                if hl_items:
                    if any(kind == "bullet" for kind, _ in hl_items):
                        _add_headline_callout_box(doc, hl_items)
                    else:
                        _add_headline_callout_paragraphs(doc, hl_items)
            continue

        # Image: ![alt](src)
        img_match = _IMAGE_RE.match(stripped)
        if img_match:
            alt_text = img_match.group(1).strip()
            raw_src = img_match.group(2).strip()
            img_path = _resolve_image_path(raw_src, base, dst, root_dir=resolved_root)
            if img_path is not None:
                with Image.open(img_path) as im:
                    w_px, h_px = im.size
                if w_px > 0 and h_px > 0:
                    effective_w = min(_MAX_IMAGE_WIDTH_IN, _MAX_IMAGE_HEIGHT_IN * (w_px / h_px))
                else:
                    effective_w = _MAX_IMAGE_WIDTH_IN
                p_img = doc.add_paragraph()
                p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p_img.paragraph_format.space_before = Pt(6)
                p_img.paragraph_format.space_after = Pt(2)
                p_img.paragraph_format.keep_with_next = bool(alt_text)
                run_img = p_img.add_run()
                run_img.add_picture(str(img_path), width=Inches(effective_w))
                if alt_text:
                    p_cap = doc.add_paragraph()
                    p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p_cap.paragraph_format.space_before = Pt(1)
                    p_cap.paragraph_format.space_after = Pt(6)
                    _append_inline_runs(p_cap, alt_text, base_size_pt=8.5, base_italic=True)
                    for cap_run in p_cap.runs:
                        cap_run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            else:
                p_miss = doc.add_paragraph()
                miss_run = p_miss.add_run(f"[Không tìm thấy ảnh: {raw_src}]")
                _apply_font(miss_run, size_pt=9.0)
                miss_run.italic = True
                miss_run.font.color.rgb = RGBColor(0x99, 0x33, 0x33)
            i += 1
            continue

        # Markdown table
        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            header_cells = _split_table_row(stripped)
            sep_line = lines[i + 1].strip()
            i += 2  # skip header & separator
            body_rows: list[list[str]] = []
            while i < n and lines[i].strip().startswith("|"):
                body_rows.append(_split_table_row(lines[i]))
                i += 1

            col_count = len(header_cells)
            if col_count >= 8:
                _ensure_landscape_section(
                    doc,
                    doc_title=doc_title,
                    footer_left_text=resolved_footer_left,
                )
            active_sec = doc.sections[-1]
            usable_width_in = (
                active_sec.page_width.inches
                - active_sec.left_margin.inches
                - active_sec.right_margin.inches
            )
            col_alignments = _parse_table_alignments(sep_line, col_count)
            col_widths_in = _compute_table_col_widths(header_cells, usable_width_in)
            signal_cols = [_is_signal_column(h) for h in header_cells]
            kpi_thresholds = (
                [_kpi_threshold_for_column(h) for h in header_cells]
                if col_count >= 8
                else [None] * col_count
            )
            font_sz = 8.0 if col_count >= 10 else (8.5 if col_count >= 8 else 9.0)

            tbl = doc.add_table(rows=1 + len(body_rows), cols=col_count)
            tbl.style = "Table Grid"
            for c_idx, h_text in enumerate(header_cells):
                cell = tbl.rows[0].cells[c_idx]
                _shade_cell(cell, "EBF1F6")
                p = cell.paragraphs[0]
                p.alignment = col_alignments[c_idx]
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(2)
                _append_inline_runs(p, h_text, base_size_pt=font_sz, base_bold=True)

            for r_idx, row_vals in enumerate(body_rows, start=1):
                is_total = _is_total_row(row_vals)
                is_retention = _is_retention_proxy_row(row_vals, retention_box_labels)
                for c_idx in range(col_count):
                    val = row_vals[c_idx] if c_idx < len(row_vals) else ""
                    cell = tbl.rows[r_idx].cells[c_idx]
                    if is_total:
                        _shade_cell(cell, _TOTAL_ROW_BG_HEX)
                    p = cell.paragraphs[0]
                    p.alignment = col_alignments[c_idx]
                    p.paragraph_format.space_before = Pt(2)
                    p.paragraph_format.space_after = Pt(2)
                    _append_inline_runs(p, val, base_size_pt=font_sz, base_bold=is_total)
                    if signal_cols[c_idx]:
                        sig_color = _signal_color_for_value(val)
                        if sig_color is not None:
                            for run in p.runs:
                                run.font.color.rgb = sig_color
                    elif (
                        not is_total
                        and not is_retention
                        and kpi_thresholds[c_idx] is not None
                        and _is_below_kpi_threshold(val, kpi_thresholds[c_idx])
                    ):
                        for run in p.runs:
                            run.font.color.rgb = _COLOR_THRESHOLD_WARN

            _apply_table_widths(tbl, col_widths_in)

            p_gap = doc.add_paragraph()
            p_gap.paragraph_format.space_before = Pt(0)
            p_gap.paragraph_format.space_after = Pt(4)
            continue

        # Bullet list (3 levels based on leading spaces)
        b_match = _BULLET_RE.match(stripped)
        if b_match:
            if leading_spaces >= 4:
                target_style = "List Bullet 3"
            elif leading_spaces >= 2:
                target_style = "List Bullet 2"
            else:
                target_style = "List Bullet"
            bullet_style = target_style if target_style in doc.styles else "List Bullet"
            p = doc.add_paragraph(style=bullet_style)
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(2)
            _append_inline_runs(p, b_match.group(1), base_size_pt=10.0)
            i += 1
            continue

        # Ordered list
        o_match = _ORDERED_RE.match(stripped)
        if o_match:
            p = doc.add_paragraph(style="List Number")
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(2)
            _append_inline_runs(p, o_match.group(1), base_size_pt=10.0)
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_text = stripped.lstrip(">").strip()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.25)
            p.paragraph_format.space_before = Pt(3)
            p.paragraph_format.space_after = Pt(3)
            _append_inline_runs(p, quote_text, base_size_pt=9.5)
            for run in p.runs:
                run.italic = True
                run.font.color.rgb = RGBColor(0x4A, 0x55, 0x68)
            i += 1
            continue

        # Footnote paragraph starting with (*1), (*2), ...
        para_text, is_outer_italic = _unwrap_outer_italic(stripped)
        if _FOOTNOTE_LINE_RE.match(para_text):
            p = doc.add_paragraph(style="Normal")
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(2)
            _append_inline_runs(p, para_text, base_size_pt=8.5, base_italic=is_outer_italic)
            for run in p.runs:
                run.font.color.rgb = _COLOR_FOOTNOTE
            i += 1
            continue

        # Normal paragraph (supports outer *...* italic wrapping nested **bold** / `code`)
        p = doc.add_paragraph(style="Normal")
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(4)
        _append_inline_runs(p, para_text, base_size_pt=10.0, base_italic=is_outer_italic)
        i += 1

    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    return dst
