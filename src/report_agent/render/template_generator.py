"""Programmatic 16:9 PowerPoint template generator driven strictly by knowledge/slide_spec.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

from report_agent.data.local_provider import load_slide_spec
from report_agent.schemas import DeckSpec, SlideSpec, TextBoxSpec

ROOT_DIR = Path(__file__).resolve().parents[3]
DEFAULT_SLIDE_SPEC_PATH = ROOT_DIR / "knowledge" / "slide_spec.yaml"
DEFAULT_TEMPLATE_PATH = ROOT_DIR / "templates" / "template.pptx"

_ALIGN_MAP = {
    "left": PP_ALIGN.LEFT,
    "center": PP_ALIGN.CENTER,
    "right": PP_ALIGN.RIGHT,
}


def parse_hex_color(hex_str: str) -> RGBColor:
    """Convert '#RRGGBB' hex string into python-pptx RGBColor."""
    cleaned = hex_str.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Mã màu hex không hợp lệ: {hex_str!r}")
    return RGBColor.from_string(cleaned.upper())


def _clamp_box(
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    deck_spec: DeckSpec,
) -> tuple[float, float, float, float]:
    """Clamp rectangle coordinates to stay strictly within slide bounds."""
    l_clamped = max(0.0, left_in)
    t_clamped = max(0.0, top_in)
    w_clamped = min(width_in, max(0.01, deck_spec.slide_width_in - l_clamped))
    h_clamped = min(height_in, max(0.01, deck_spec.slide_height_in - t_clamped))
    return l_clamped, t_clamped, w_clamped, h_clamped


def _add_rect(
    slide,
    *,
    name: str,
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    fill_hex: str,
    border_hex: Optional[str] = None,
    border_pt: float = 0.75,
    deck_spec: DeckSpec,
):
    l_in, t_in, w_in, h_in = _clamp_box(left_in, top_in, width_in, height_in, deck_spec)
    shape = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE,
        Inches(l_in),
        Inches(t_in),
        Inches(w_in),
        Inches(h_in),
    )
    shape.name = name
    shape.fill.solid()
    shape.fill.fore_color.rgb = parse_hex_color(fill_hex)
    if border_hex:
        shape.line.color.rgb = parse_hex_color(border_hex)
        shape.line.width = Pt(border_pt)
    else:
        shape.line.fill.background()
    shape.text_frame.text = ""
    return shape


def _add_textbox(
    slide,
    *,
    name: str,
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    font_family: str,
    font_pt: float,
    color_hex: str,
    bold: bool = False,
    align: str = "left",
    anchor: MSO_ANCHOR = MSO_ANCHOR.TOP,
    text: str = "",
    deck_spec: DeckSpec,
):
    l_in, t_in, w_in, h_in = _clamp_box(left_in, top_in, width_in, height_in, deck_spec)
    shape = slide.shapes.add_textbox(
        Inches(l_in),
        Inches(t_in),
        Inches(w_in),
        Inches(h_in),
    )
    shape.name = name
    tf = shape.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = Inches(0.05)
    tf.margin_right = Inches(0.05)
    tf.margin_top = Inches(0.03)
    tf.margin_bottom = Inches(0.03)

    para = tf.paragraphs[0]
    para.alignment = _ALIGN_MAP.get(align, PP_ALIGN.LEFT)
    if text:
        run = para.add_run()
        run.text = text
        run.font.name = font_family
        run.font.size = Pt(font_pt)
        run.font.bold = bold
        run.font.color.rgb = parse_hex_color(color_hex)
    return shape


def _add_named_spec_textbox(slide, tb: TextBoxSpec, deck_spec: DeckSpec) -> None:
    _add_textbox(
        slide,
        name=tb.name,
        left_in=tb.left_in,
        top_in=tb.top_in,
        width_in=tb.width_in,
        height_in=tb.height_in,
        font_family=deck_spec.font_family,
        font_pt=tb.font_pt,
        color_hex=tb.color_hex,
        bold=tb.bold,
        align=tb.align,
        text="",
        deck_spec=deck_spec,
    )


def _apply_cover_or_closing_chrome(slide, slide_spec: SlideSpec, deck_spec: DeckSpec) -> None:
    pal = deck_spec.palette
    bg_fill = slide.background.fill
    bg_fill.solid()
    bg_fill.fore_color.rgb = parse_hex_color(pal.header_navy)

    if slide_spec.layout_type == "cover":
        _add_rect(
            slide,
            name="cover_accent_bar",
            left_in=0.55,
            top_in=2.05,
            width_in=0.10,
            height_in=4.15,
            fill_hex=pal.accent_orange,
            deck_spec=deck_spec,
        )
    else:
        _add_rect(
            slide,
            name="closing_accent_rule",
            left_in=(deck_spec.slide_width_in - 4.00) / 2.0,
            top_in=3.48,
            width_in=4.00,
            height_in=0.06,
            fill_hex=pal.accent_orange,
            deck_spec=deck_spec,
        )

    _add_rect(
        slide,
        name="bottom_accent_stripe",
        left_in=0.0,
        top_in=deck_spec.slide_height_in - 0.20,
        width_in=deck_spec.slide_width_in,
        height_in=0.20,
        fill_hex=pal.accent_orange,
        deck_spec=deck_spec,
    )

    for tb in slide_spec.text_boxes:
        _add_named_spec_textbox(slide, tb, deck_spec)


def _apply_content_chrome(slide, slide_spec: SlideSpec, deck_spec: DeckSpec) -> None:
    pal = deck_spec.palette
    bg_fill = slide.background.fill
    bg_fill.solid()
    bg_fill.fore_color.rgb = parse_hex_color("#FFFFFF")

    # Header bar (0.00" .. 0.78") + orange accent stripe (0.78" .. 0.83")
    _add_rect(
        slide,
        name="header_navy_bar",
        left_in=0.0,
        top_in=0.0,
        width_in=deck_spec.slide_width_in,
        height_in=0.78,
        fill_hex=pal.header_navy,
        deck_spec=deck_spec,
    )
    _add_rect(
        slide,
        name="header_accent_stripe",
        left_in=0.0,
        top_in=0.78,
        width_in=deck_spec.slide_width_in,
        height_in=0.05,
        fill_hex=pal.accent_orange,
        deck_spec=deck_spec,
    )
    _add_textbox(
        slide,
        name="slide_title",
        left_in=0.45,
        top_in=0.14,
        width_in=deck_spec.slide_width_in - 0.90,
        height_in=0.50,
        font_family=deck_spec.font_family,
        font_pt=19.0,
        color_hex="#FFFFFF",
        bold=True,
        align="left",
        anchor=MSO_ANCHOR.MIDDLE,
        text="",
        deck_spec=deck_spec,
    )

    # Layout-specific card containers derived directly from slide_spec.text_boxes
    layout = slide_spec.layout_type
    if layout in {"two_cards", "section_divider_with_method"}:
        for tb in slide_spec.text_boxes:
            _add_rect(
                slide,
                name=f"card_bg_{tb.name}",
                left_in=tb.left_in - 0.12,
                top_in=tb.top_in - 0.36,
                width_in=tb.width_in + 0.24,
                height_in=tb.height_in + 0.44,
                fill_hex=pal.card_bg,
                border_hex=pal.border_light,
                deck_spec=deck_spec,
            )
            header_shape = _add_rect(
                slide,
                name=f"card_header_{tb.name}",
                left_in=tb.left_in - 0.12,
                top_in=tb.top_in - 0.36,
                width_in=tb.width_in + 0.24,
                height_in=0.32,
                fill_hex=pal.header_navy,
                deck_spec=deck_spec,
            )
            tf = header_shape.text_frame
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = Inches(0.12)
    elif layout == "executive_two_col":
        accent_map = {
            "tier_good": pal.good_green,
            "tier_neutral": pal.accent_orange,
            "tier_weak": pal.bad_red,
            "rec_priority_1": pal.header_navy,
            "rec_priority_2": pal.header_navy,
        }
        for tb in slide_spec.text_boxes:
            _add_rect(
                slide,
                name=f"card_bg_{tb.name}",
                left_in=tb.left_in - 0.10,
                top_in=tb.top_in - 0.30,
                width_in=tb.width_in + 0.20,
                height_in=tb.height_in + 0.36,
                fill_hex=pal.card_bg,
                border_hex=pal.border_light,
                deck_spec=deck_spec,
            )
            _add_rect(
                slide,
                name=f"card_accent_{tb.name}",
                left_in=tb.left_in - 0.10,
                top_in=tb.top_in - 0.30,
                width_in=0.06,
                height_in=tb.height_in + 0.36,
                fill_hex=accent_map.get(tb.name, pal.header_navy),
                deck_spec=deck_spec,
            )
            _add_textbox(
                slide,
                name=f"card_header_{tb.name}",
                left_in=tb.left_in,
                top_in=tb.top_in - 0.27,
                width_in=tb.width_in,
                height_in=0.26,
                font_family=deck_spec.font_family,
                font_pt=11.0,
                color_hex=accent_map.get(tb.name, pal.header_navy),
                bold=True,
                align="left",
                anchor=MSO_ANCHOR.MIDDLE,
                text="",
                deck_spec=deck_spec,
            )
    elif layout == "three_pillars":
        pillar_colors = {
            "pillar_1": pal.header_navy,
            "pillar_2": pal.accent_orange,
            "pillar_3": "#0D9488",
        }
        for tb in slide_spec.text_boxes:
            _add_rect(
                slide,
                name=f"card_bg_{tb.name}",
                left_in=tb.left_in - 0.10,
                top_in=tb.top_in - 0.50,
                width_in=tb.width_in + 0.20,
                height_in=tb.height_in + 0.60,
                fill_hex=pal.card_bg,
                border_hex=pal.border_light,
                deck_spec=deck_spec,
            )
            header_shape = _add_rect(
                slide,
                name=f"card_header_{tb.name}",
                left_in=tb.left_in - 0.10,
                top_in=tb.top_in - 0.50,
                width_in=tb.width_in + 0.20,
                height_in=0.44,
                fill_hex=pillar_colors.get(tb.name, pal.header_navy),
                deck_spec=deck_spec,
            )
            tf = header_shape.text_frame
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = Inches(0.10)
    elif layout in {"chart_left_insights_right", "chart_top_insights_bottom"}:
        for tb in slide_spec.text_boxes:
            if tb.name == "insights_body":
                _add_rect(
                    slide,
                    name=f"card_bg_{tb.name}",
                    left_in=tb.left_in - 0.08,
                    top_in=tb.top_in - 0.06,
                    width_in=tb.width_in + 0.16,
                    height_in=tb.height_in + 0.12,
                    fill_hex=pal.card_bg,
                    border_hex=pal.border_light,
                    deck_spec=deck_spec,
                )

    for tb in slide_spec.text_boxes:
        _add_named_spec_textbox(slide, tb, deck_spec)

    # Footer bar strictly below lowest footnote bottom (6.72 + 0.45 = 7.17")
    _add_rect(
        slide,
        name="footer_divider",
        left_in=0.40,
        top_in=7.175,
        width_in=deck_spec.slide_width_in - 0.80,
        height_in=0.012,
        fill_hex=pal.border_light,
        deck_spec=deck_spec,
    )
    _add_textbox(
        slide,
        name="footer_source",
        left_in=0.40,
        top_in=7.19,
        width_in=9.50,
        height_in=0.26,
        font_family=deck_spec.font_family,
        font_pt=8.5,
        color_hex=pal.text_muted,
        bold=False,
        align="left",
        anchor=MSO_ANCHOR.MIDDLE,
        text="Báo cáo Hiệu quả Hệ thống Box Rec — Nguồn: Metabase Export",
        deck_spec=deck_spec,
    )
    _add_textbox(
        slide,
        name="footer_page",
        left_in=deck_spec.slide_width_in - 2.33,
        top_in=7.19,
        width_in=1.93,
        height_in=0.26,
        font_family=deck_spec.font_family,
        font_pt=8.5,
        color_hex=pal.header_navy,
        bold=True,
        align="right",
        anchor=MSO_ANCHOR.MIDDLE,
        text=f"{slide_spec.slide_number} / {len(deck_spec.slides)}",
        deck_spec=deck_spec,
    )


def generate_template(
    deck_spec: Optional[DeckSpec] = None,
    *,
    slide_spec_path: Optional[Union[str, Path]] = None,
    output_path: Union[str, Path] = DEFAULT_TEMPLATE_PATH,
) -> Path:
    """Generate 14-slide 16:9 template.pptx from knowledge/slide_spec.yaml."""
    spec = deck_spec
    if spec is None:
        spec_p = Path(slide_spec_path) if slide_spec_path is not None else DEFAULT_SLIDE_SPEC_PATH
        spec = load_slide_spec(spec_p)

    prs = Presentation()
    prs.slide_width = Inches(spec.slide_width_in)
    prs.slide_height = Inches(spec.slide_height_in)
    blank_layout = prs.slide_layouts[6]

    for slide_spec in spec.slides:
        slide = prs.slides.add_slide(blank_layout)
        if slide_spec.layout_type in {"cover", "closing"}:
            _apply_cover_or_closing_chrome(slide, slide_spec, spec)
        else:
            _apply_content_chrome(slide, slide_spec, spec)

    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_p))
    return out_p


def ensure_template(
    deck_spec: Optional[DeckSpec] = None,
    *,
    slide_spec_path: Optional[Union[str, Path]] = None,
    output_path: Union[str, Path] = DEFAULT_TEMPLATE_PATH,
    force: bool = False,
) -> Path:
    """Ensure template.pptx exists and is up to date relative to slide_spec.yaml."""
    out_p = Path(output_path)
    spec_p = Path(slide_spec_path) if slide_spec_path is not None else DEFAULT_SLIDE_SPEC_PATH
    needs_regen = force or (not out_p.exists())
    if not needs_regen and spec_p.exists():
        needs_regen = spec_p.stat().st_mtime > out_p.stat().st_mtime
    if needs_regen:
        return generate_template(deck_spec=deck_spec, slide_spec_path=spec_p, output_path=out_p)
    return out_p


if __name__ == "__main__":
    generated = generate_template()
    print(f"Generated template: {generated}")
