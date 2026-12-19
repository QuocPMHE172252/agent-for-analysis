"""Minimal standalone Markdown -> Word (.docx) renderer for analyst memos (Canva-ready)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

_FONT_NAME = "Segoe UI"
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
_IMAGE_RE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$")
_BULLET_RE = re.compile(r"^[-*]\s+(.*)$")
_ORDERED_RE = re.compile(r"^\d+\.\s+(.*)$")
_INLINE_RE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)")
_HR_RE = re.compile(r"^[-*_]{3,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$")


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


def _append_inline_runs(paragraph, text: str, *, base_size_pt: float = 10.0, base_bold: bool = False) -> None:
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            run = paragraph.add_run(text[pos : match.start()])
            _apply_font(run, size_pt=base_size_pt, bold=base_bold)
        token = match.group(0)
        if token.startswith("**") and token.endswith("**"):
            run = paragraph.add_run(token[2:-2])
            _apply_font(run, size_pt=base_size_pt, bold=True)
        elif token.startswith("`") and token.endswith("`"):
            run = paragraph.add_run(token[1:-1])
            _apply_font(run, size_pt=base_size_pt - 0.5, bold=base_bold)
            run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
        elif token.startswith("*") and token.endswith("*"):
            run = paragraph.add_run(token[1:-1])
            _apply_font(run, size_pt=base_size_pt, bold=base_bold)
            run.italic = True
        pos = match.end()
    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        _apply_font(run, size_pt=base_size_pt, bold=base_bold)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _configure_document_styles(doc: Document) -> None:
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width = Inches(8.27)
    sec.page_height = Inches(11.69)
    sec.top_margin = Inches(0.75)
    sec.bottom_margin = Inches(0.75)
    sec.left_margin = Inches(0.75)
    sec.right_margin = Inches(0.75)

    style_specs = {
        "Normal": (10.0, False, RGBColor(0x22, 0x22, 0x22)),
        "Heading 1": (16.0, True, RGBColor(0x0F, 0x3D, 0x6E)),
        "Heading 2": (13.0, True, RGBColor(0x1B, 0x4F, 0x72)),
        "Heading 3": (11.0, True, RGBColor(0x2E, 0x40, 0x53)),
    }
    for name, (sz, bold, color) in style_specs.items():
        if name in doc.styles:
            st = doc.styles[name]
            _apply_font(st, size_pt=sz, bold=bold)
            st.font.color.rgb = color

    for list_style in ("List Bullet", "List Number"):
        if list_style in doc.styles:
            _apply_font(doc.styles[list_style], size_pt=10.0, bold=False)


def render_memo_docx(
    markdown: str,
    output_path: Union[Path, str],
    *,
    base_dir: Optional[Union[Path, str]] = None,
) -> Path:
    """Render minimal Canva-friendly Markdown memo into an A4 Segoe UI Word document."""
    doc = Document()
    _configure_document_styles(doc)

    base = Path(base_dir) if base_dir is not None else Path.cwd()
    lines = markdown.splitlines()
    i = 0
    n = len(lines)

    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()

        if not stripped:
            i += 1
            continue

        # Horizontal rule
        if _HR_RE.match(stripped):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(4)
            run = p.add_run("─" * 50)
            _apply_font(run, size_pt=8.0)
            run.font.color.rgb = RGBColor(0xB0, 0xB8, 0xC1)
            i += 1
            continue

        # Headings (#, ##, ###)
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            text = h_match.group(2).strip()
            p = doc.add_paragraph(style=f"Heading {level}")
            _append_inline_runs(p, text, base_size_pt={1: 16.0, 2: 13.0, 3: 11.0}[level], base_bold=True)
            i += 1
            continue

        # Image: ![alt](src)
        img_match = _IMAGE_RE.match(stripped)
        if img_match:
            alt_text = img_match.group(1).strip()
            raw_src = img_match.group(2).strip()
            src_path = Path(raw_src)
            img_path = src_path if src_path.is_absolute() else (base / src_path)
            if img_path.exists() and img_path.is_file():
                p_img = doc.add_paragraph()
                p_img.paragraph_format.space_before = Pt(6)
                p_img.paragraph_format.space_after = Pt(2)
                run_img = p_img.add_run()
                run_img.add_picture(str(img_path), width=Inches(6.2))
                if alt_text:
                    p_cap = doc.add_paragraph()
                    cap_run = p_cap.add_run(alt_text)
                    _apply_font(cap_run, size_pt=8.5)
                    cap_run.italic = True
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
            i += 2  # skip header & separator
            body_rows: list[list[str]] = []
            while i < n and lines[i].strip().startswith("|"):
                body_rows.append(_split_table_row(lines[i]))
                i += 1

            col_count = len(header_cells)
            tbl = doc.add_table(rows=1 + len(body_rows), cols=col_count)
            tbl.style = "Table Grid"
            for c_idx, h_text in enumerate(header_cells):
                cell = tbl.rows[0].cells[c_idx]
                _shade_cell(cell, "EBF1F6")
                p = cell.paragraphs[0]
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(2)
                _append_inline_runs(p, h_text, base_size_pt=9.0, base_bold=True)

            for r_idx, row_vals in enumerate(body_rows, start=1):
                for c_idx in range(col_count):
                    val = row_vals[c_idx] if c_idx < len(row_vals) else ""
                    cell = tbl.rows[r_idx].cells[c_idx]
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_before = Pt(2)
                    p.paragraph_format.space_after = Pt(2)
                    _append_inline_runs(p, val, base_size_pt=9.0, base_bold=False)

            p_gap = doc.add_paragraph()
            p_gap.paragraph_format.space_before = Pt(0)
            p_gap.paragraph_format.space_after = Pt(4)
            continue

        # Bullet list
        b_match = _BULLET_RE.match(stripped)
        if b_match:
            p = doc.add_paragraph(style="List Bullet")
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

        # Normal paragraph
        p = doc.add_paragraph(style="Normal")
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(4)
        _append_inline_runs(p, stripped, base_size_pt=10.0)
        i += 1

    dst = Path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    return dst
