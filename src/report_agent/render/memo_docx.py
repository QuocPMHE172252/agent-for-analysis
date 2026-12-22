"""Minimal standalone Markdown -> Word (.docx) renderer for analyst memos (Canva-ready)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

_FONT_NAME = "Segoe UI"
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
_IMAGE_RE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$")
_BULLET_RE = re.compile(r"^[-*]\s+(.*)$")
_ORDERED_RE = re.compile(r"^\d+\.\s+(.*)$")
_INLINE_RE = re.compile(
    r"(\*\*(?!\s)(?:(?!\*\*).)+(?<!\s)\*\*|`[^`]+`|\*(?!\s)(?:[^*\n`]|`[^`\n]+`)+(?<!\s)\*)"
)
_HR_RE = re.compile(r"^[-*_]{3,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$")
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
    cleaned = _PAREN_CALL_IDS_RE.sub("", cleaned)
    cleaned = _BARE_CALL_ID_RE.sub("", cleaned)
    cleaned = re.sub(r"\(\s*[,;:\-–—·]+\s*", "(", cleaned)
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
            run = paragraph.add_run(text[pos : match.start()])
            _apply_font(run, size_pt=base_size_pt, bold=base_bold)
            if base_italic:
                run.italic = True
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
            run = paragraph.add_run(token[1:-1])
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
        run = paragraph.add_run(text[pos:])
        _apply_font(run, size_pt=base_size_pt, bold=base_bold)
        if base_italic:
            run.italic = True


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
) -> Path:
    """Render minimal Canva-friendly Markdown memo into an A4 Segoe UI Word document."""
    doc = Document()
    _configure_document_styles(doc)

    base = Path(base_dir) if base_dir is not None else Path.cwd()
    dst = Path(output_path)
    resolved_root = Path(root_dir) if root_dir is not None else None
    rendered_md = _strip_audit_refs_markdown(markdown) if strip_audit_refs else markdown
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

        # Normal paragraph
        p = doc.add_paragraph(style="Normal")
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(4)
        _append_inline_runs(p, stripped, base_size_pt=10.0)
        i += 1

    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    return dst
