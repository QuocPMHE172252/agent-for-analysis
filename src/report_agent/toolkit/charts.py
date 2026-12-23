"""Declarative, Canva-ready dynamic chart engine (OO Matplotlib API, Zero LLM Math)."""

from __future__ import annotations

import math
import re
import textwrap
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union

import matplotlib
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter
import numpy as np
from PIL import Image
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator
import yaml

from report_agent.data.local_provider import load_site_config
from report_agent.formatting import (
    NM_STR,
    format_int,
    format_pct,
    format_signed_pct,
    format_signed_pp,
    pct_change,
)
from report_agent.period import WEEKDAY_SHORT_VI
from report_agent.schemas import SiteConfig
from report_agent.toolkit.envelope import (
    ToolLedger,
    ToolResult,
    get_standard_caveats,
    sanitize_json_value,
)
from report_agent.toolkit.query import query_data

ChartType = Literal[
    "line_trend",
    "waterfall_contrib",
    "grouped_bar",
    "horizontal_bar",
    "stacked_bar",
]
ValueFormat = Literal["auto", "int", "pct", "pp", "float1", "float2"]

_ROOT_DIR = Path(__file__).resolve().parents[3]
_DEFAULT_SLIDE_SPEC_PATH = _ROOT_DIR / "knowledge" / "slide_spec.yaml"
_DEFAULT_SITES_DIR = _ROOT_DIR / "knowledge" / "sites"

_DPI = 200
_FONT_FAMILY = "Segoe UI"
_FALLBACK_FONTS = ["Segoe UI", "DejaVu Sans"]
_FACET_RATIO_THRESHOLD = 4.0
_STACKED_MIN_LABEL_PCT = 6.0

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_CALL_ID_RE = re.compile(r"\bc-\d{3,}\b", re.IGNORECASE)
_INTERNAL_REFS_RE = re.compile(
    r"\b(?:decompose_change|compare_periods|query_data|get_schema|get_site_context|save_memo|plot_chart|box_daily|site_daily)\b",
    re.IGNORECASE,
)

_CACHEABLE_TOOLS: frozenset[str] = frozenset({"query_data", "compare_periods", "decompose_change"})

_RATE_TO_PP_KEY: dict[str, str] = {
    "ctr_pct": "ctr_pp",
    "ctp_pct": "ctp_pp",
    "exit_view_pct": "exit_view_pp",
}

_METRIC_LABELS_VI: dict[str, str] = {
    "clicks": "Lượt click",
    "clicks_per_day": "Click/ngày",
    "click_per_day_delta": "Chênh lệch click/ngày",
    "click_wow_pct": "Click WoW (%)",
    "views": "Lượt view",
    "views_per_day": "View/ngày",
    "view_wow_pct": "View WoW (%)",
    "user_views": "User View (user-box-days)",
    "user_views_per_day": "User View/ngày",
    "user_clicks": "User Click (user-box-days)",
    "ctr_pct": "CTR (%)",
    "ctr_pp": "CTR (pp)",
    "ctp_pct": "CTP (%)",
    "ctp_pp": "CTP (pp)",
    "exit_view_pct": "Exit View (%)",
    "exit_view_pp": "Exit View (pp)",
    "click_depth": "Click Depth",
    "contrib_pp": "Đóng góp (pp)",
    "pageviews": "Pageviews",
    "pageviews_per_day": "Pageviews/ngày",
    "users": "Users (user-days)",
    "users_per_day": "Users/ngày",
    "duration_sec": "Thời gian đọc (s)",
}

_METRIC_UNITS_VI: dict[str, str] = {
    "clicks": "click",
    "clicks_per_day": "click/ngày",
    "click_per_day_delta": "click/ngày",
    "click_wow_pct": "%",
    "views": "view",
    "views_per_day": "view/ngày",
    "view_wow_pct": "%",
    "user_views_per_day": "user-box-days/ngày",
    "ctr_pct": "%",
    "ctr_pp": "pp",
    "ctp_pct": "%",
    "ctp_pp": "pp",
    "exit_view_pct": "%",
    "exit_view_pp": "pp",
    "click_depth": "bài/phiên",
    "contrib_pp": "pp",
    "pageviews": "pageview",
    "pageviews_per_day": "pageview/ngày",
    "users_per_day": "user-days/ngày",
    "duration_sec": "giây",
}

_DEFAULT_PALETTE: dict[str, Any] = {
    "header_navy": "#0B3D91",
    "accent_orange": "#D95F02",
    "pc_blue": "#1F77B4",
    "period_a_blue": "#60A5FA",
    "good_green": "#1E7E34",
    "bad_red": "#C00000",
    "neutral_gray": "#6C757D",
    "text_dark": "#1F2937",
    "text_muted": "#6C757D",
    "grid_light": "#E2E8F0",
    "border_light": "#CBD5E1",
    "card_bg": "#F8FAFC",
    "amber_highlight": "#FDE68A",
    "post_split_shade": "#FEF3C7",
    "categorical": [
        "#0B3D91",
        "#D95F02",
        "#0D9488",
        "#7C3AED",
        "#2563EB",
        "#6C757D",
    ],
}


def load_chart_palette(slide_spec_path: Optional[Union[Path, str]] = None) -> dict[str, Any]:
    """Load chart color palette from knowledge/slide_spec.yaml (cwd-independent) with safe defaults."""
    palette: dict[str, Any] = {
        k: (list(v) if isinstance(v, list) else v) for k, v in _DEFAULT_PALETTE.items()
    }
    spec_path = Path(slide_spec_path) if slide_spec_path is not None else _DEFAULT_SLIDE_SPEC_PATH
    if not spec_path.exists():
        return palette
    try:
        raw = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    except Exception:
        return palette
    if isinstance(raw, dict) and isinstance(raw.get("palette"), dict):
        for key, value in raw["palette"].items():
            if isinstance(value, str) and value.strip().startswith("#"):
                palette[str(key)] = value.strip()
    return palette


class PlotChartRequest(BaseModel):
    """Flat 16-parameter declarative specification for plot_chart."""

    model_config = ConfigDict(extra="forbid")

    chart_type: ChartType
    title: str
    site_id: str = "thanhnien"
    source_call_id: Optional[str] = None
    sql: Optional[str] = None
    x_field: Optional[str] = None
    y_fields: Optional[list[str]] = None
    series_field: Optional[str] = None
    split_date: Optional[str] = None
    highlight_x: Optional[list[str]] = None
    top_n: Optional[int] = None
    value_format: ValueFormat = "auto"
    subtitle: Optional[str] = None
    footnote: Optional[str] = None
    run_id: Optional[str] = None
    out_dir: str = "out"

    @field_validator("site_id")
    @classmethod
    def _validate_site_id(cls, val: str) -> str:
        clean = str(val).strip()
        if not _SITE_ID_RE.match(clean):
            raise ValueError(
                f"site_id không hợp lệ '{val}'. Chỉ chấp nhận chữ thường, số, '-' và '_'."
            )
        return clean

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, val: Optional[str]) -> Optional[str]:
        if val is None:
            return None
        clean = str(val).strip()
        if not clean:
            return None
        if not _RUN_ID_RE.match(clean):
            raise ValueError(
                f"run_id không hợp lệ '{val}'. Chỉ chấp nhận chữ, số, '-' và '_'."
            )
        return clean

    @field_validator("title")
    @classmethod
    def _validate_title(cls, val: str) -> str:
        clean = str(val).strip()
        if len(clean) < 12 or len(clean.split()) < 3:
            raise ValueError(
                "title phải là câu kết luận takeaway (>= 12 ký tự và >= 3 từ)."
            )
        return clean

    @field_validator("top_n", mode="before")
    @classmethod
    def _reject_bool_top_n(cls, val: Any) -> Any:
        if isinstance(val, bool):
            raise ValueError("top_n phải là số nguyên từ 2 đến 15 (không được truyền bool).")
        return val

    @field_validator("top_n")
    @classmethod
    def _validate_top_n(cls, val: Optional[int]) -> Optional[int]:
        if val is None:
            return None
        if val < 2 or val > 15:
            raise ValueError(f"top_n phải nằm trong khoảng [2, 15], nhận {val}.")
        return int(val)

    @field_validator("split_date")
    @classmethod
    def _validate_split_date(cls, val: Optional[str]) -> Optional[str]:
        if val is None:
            return None
        clean = str(val).strip()
        if not clean:
            return None
        try:
            return date.fromisoformat(clean).isoformat()
        except ValueError as exc:
            raise ValueError(
                f"split_date không đúng định dạng YYYY-MM-DD: {val!r}."
            ) from exc

    @field_validator("y_fields")
    @classmethod
    def _validate_y_fields(cls, val: Optional[list[str]]) -> Optional[list[str]]:
        if val is None:
            return None
        cleaned = [str(item).strip() for item in val if str(item).strip()]
        if not cleaned:
            raise ValueError("y_fields không được là danh sách rỗng.")
        return cleaned

    @field_validator("source_call_id", "sql", "x_field", "series_field", "subtitle", "footnote")
    @classmethod
    def _strip_optional_str(cls, val: Optional[str]) -> Optional[str]:
        if val is None:
            return None
        clean = str(val).strip()
        return clean or None

    @field_validator("highlight_x")
    @classmethod
    def _strip_highlight_x(cls, val: Optional[list[str]]) -> Optional[list[str]]:
        if val is None:
            return None
        cleaned = [str(item).strip() for item in val if str(item).strip()]
        return cleaned or None

    @model_validator(mode="after")
    def _validate_source_xor(self) -> "PlotChartRequest":
        has_call_id = bool(self.source_call_id)
        has_sql = bool(self.sql)
        if has_call_id == has_sql:
            raise ValueError(
                "Phải truyền đúng 1 trong 2 nguồn dữ liệu (XOR): 'source_call_id' HOẶC 'sql'."
            )
        return self


def _finalize(result: ToolResult, ledger: Optional[ToolLedger]) -> ToolResult:
    if ledger is not None:
        ledger.record(result)
    return result


def _load_site_cfg(
    site_id: str,
    site_config_path: Optional[Union[Path, str]] = None,
) -> Optional[SiteConfig]:
    cfg_path = (
        Path(site_config_path)
        if site_config_path is not None
        else (_DEFAULT_SITES_DIR / f"{site_id}.yaml")
    )
    if not cfg_path.exists():
        return None
    try:
        return load_site_config(cfg_path)
    except Exception:
        return None


def _localize_entity(
    raw_val: Any,
    site_cfg: Optional[SiteConfig],
    *,
    prefer_short: bool = False,
) -> str:
    text = str(raw_val).strip()
    low = text.lower()
    if low == "pc":
        if site_cfg and "pc" in site_cfg.devices:
            return str(site_cfg.devices["pc"])
        return "PC (Desktop)"
    if low == "mob":
        if site_cfg and "mob" in site_cfg.devices:
            return str(site_cfg.devices["mob"])
        return "Mobile Web"
    if low == "others":
        return "Khác"
    if low == "cross_device_known":
        return "Cross-device (đã biết)"
    if low in {"unmapped", "unmapped_detail"}:
        return "Box chưa map"
    if site_cfg is not None:
        for box in site_cfg.registry.boxes:
            if box.box_id == text:
                if prefer_short and box.short_name:
                    return box.short_name
                return box.display_name
    return text


def _device_short_tag(device: str) -> str:
    low = str(device).strip().lower()
    if low == "pc":
        return "PC"
    if low == "mob":
        return "Mob"
    return str(device).strip().upper()


def _metric_label(metric: str) -> str:
    return _METRIC_LABELS_VI.get(metric, metric)


def _metric_unit(metric: str) -> str:
    return _METRIC_UNITS_VI.get(metric, "")


def _strip_internal_refs(text: Optional[str]) -> str:
    """Remove call IDs (c-0001) and internal tool/table names from boss-facing text."""
    if not text:
        return ""
    cleaned = _CALL_ID_RE.sub("", text)
    cleaned = _INTERNAL_REFS_RE.sub("", cleaned)
    # Remove orphaned Vietnamese/English source tags left empty after stripping
    cleaned = re.sub(
        r"\(\s*(?:nguồn|source|bảng|table|từ|from|via)?\s*[:;,\-–—·]*\s*\)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\[\s*\]", "", cleaned)
    # Remove leftover leading/trailing punctuation fragments around empty strips
    cleaned = re.sub(
        r"(?i)\b(?:nguồn|source)\s*:\s*(?=[·|;,\.]|$)",
        "",
        cleaned,
    )
    cleaned = re.sub(r"(?i)\btừ\s+bảng\s*(?=[·|;,\.\)]|$)", "", cleaned)
    cleaned = re.sub(r"(?:\s*[·|]\s*){2,}", " · ", cleaned)
    cleaned = re.sub(r"\(\s*[,;:–—·]+\s*|\(\s*-(?!\d)\s*", "(", cleaned)
    cleaned = re.sub(r"\s*[,;:\-–—·]+\s*\)", ")", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = cleaned.strip(" ·|;,-–—")
    # If nothing meaningful remains besides bare label words, return empty
    if re.fullmatch(r"(?i)(?:nguồn|source|từ|từ bảng|bảng|via|theo|dữ liệu)\s*:?\s*", cleaned):
        return ""
    return cleaned.strip()


def _replace_raw_box_ids(text: Optional[str], site_cfg: Optional[SiteConfig]) -> str:
    """Replace raw box_id tokens in boss-facing text with Vietnamese short_name/display_name."""
    if not text:
        return ""
    if site_cfg is None:
        return text

    entries: list[tuple[str, str, str]] = [
        (b.box_id, b.short_name or b.display_name, b.display_name)
        for b in site_cfg.registry.boxes
    ]
    entries.append(("cross_device_known", "Cross-device (đã biết)", "Cross-device (đã biết)"))
    entries.sort(key=lambda item: len(item[0]), reverse=True)

    result = text
    for bid, label, disp in entries:
        if not bid or not label:
            continue
        pattern = re.compile(
            rf"`(?P<tick>{re.escape(bid)})`|(?<![A-Za-z0-9_])(?P<bare>{re.escape(bid)})(?![A-Za-z0-9_])",
            re.IGNORECASE,
        )

        def _sub(match: re.Match[str], _label: str = label, _disp: str = disp) -> str:
            bare = match.group("bare")
            if bare is not None and bare != bare.lower():
                win_start = max(0, match.start() - len(_disp) - 4)
                win_end = min(len(result), match.end() + len(_disp) + 4)
                if _disp.lower() in result[win_start:win_end].lower():
                    return match.group(0)
            return _label

        result = pattern.sub(_sub, result)
        dup_pat = re.compile(
            rf"{re.escape(label)}\s*\(\s*{re.escape(label)}\s*\)",
            re.IGNORECASE,
        )
        result = dup_pat.sub(label, result)
    return result


def _format_period_span_vi(period_dict: Optional[dict[str, Any]]) -> str:
    if not isinstance(period_dict, dict):
        return ""
    f_str = period_dict.get("from")
    t_str = period_dict.get("to")
    if not f_str or not t_str:
        return ""
    try:
        d_from = date.fromisoformat(str(f_str))
        d_to = date.fromisoformat(str(t_str))
    except ValueError:
        return f"{f_str}–{t_str}"
    if d_from.year == d_to.year and d_from.month == d_to.month:
        return f"{d_from:%d}–{d_to:%d/%m/%Y}"
    if d_from.year == d_to.year:
        return f"{d_from:%d/%m}–{d_to:%d/%m/%Y}"
    return f"{d_from:%d/%m/%Y}–{d_to:%d/%m/%Y}"


def _format_value(
    value: Optional[float],
    value_format: ValueFormat,
    metric: str = "",
    *,
    signed: bool = False,
) -> str:
    if value is None or (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
        return NM_STR
    fmt = value_format
    if fmt == "auto":
        m_low = metric.lower()
        if m_low.endswith("_pp") or m_low == "contrib_pp":
            fmt = "pp"
        elif m_low.endswith("_pct") or "share" in m_low or "rate" in m_low:
            fmt = "pct"
        elif "depth" in m_low:
            fmt = "float2"
        elif "duration" in m_low:
            fmt = "float1"
        elif "delta" in m_low and any(k in m_low for k in ("click", "view", "pageview")):
            fmt = "int" if (abs(value) >= 10 or float(value).is_integer()) else "float2"
        elif "delta" in m_low and abs(value) < 10000 and not float(value).is_integer():
            fmt = "float2"
        elif abs(value) >= 10 or float(value).is_integer():
            fmt = "int"
        else:
            fmt = "float2"

    if fmt == "int":
        s = format_int(value)
        if signed and value > 0:
            return f"+{s}"
        return s
    if fmt == "pct":
        return format_signed_pct(value) if signed else format_pct(value)
    if fmt == "pp":
        return format_signed_pp(value)
    if fmt == "float1":
        return f"{value:+,.1f}" if signed else f"{value:,.1f}"
    # float2
    return f"{value:+,.2f}" if signed else f"{value:,.2f}"


def _to_float_or_none(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(fval) or math.isinf(fval):
        return None
    return 0.0 if fval == 0.0 else fval


def _is_iso_date(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    s = val.strip()[:10]
    if not _ISO_DATE_RE.match(s):
        return False
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _short_date_label(raw: str, *, include_weekday: bool = True) -> str:
    s = str(raw).strip()[:10]
    try:
        d = date.fromisoformat(s)
    except ValueError:
        return str(raw)
    if include_weekday:
        return f"{WEEKDAY_SHORT_VI[d.weekday()]}\n{d:%d/%m}"
    return f"{d:%d/%m}"


def _wrap_label(label: str, width: int = 16, max_lines: int = 2) -> str:
    text = str(label).strip()
    if len(text) <= width:
        return text
    lines = textwrap.wrap(text, width=width, break_long_words=False, break_on_hyphens=False)
    if not lines:
        return text
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = lines[: max_lines - 1]
    tail = " ".join(lines[max_lines - 1 :])
    if len(tail) > width:
        tail = tail[: max(1, width - 1)].rstrip() + "…"
    head.append(tail)
    return "\n".join(head)


def _thousands_fmt() -> FuncFormatter:
    return FuncFormatter(lambda x, _: f"{int(round(x)):,}")


def _build_rc_params(palette: dict[str, Any]) -> dict[str, Any]:
    return {
        "font.family": "sans-serif",
        "font.sans-serif": _FALLBACK_FONTS,
        "axes.unicode_minus": False,
        "figure.dpi": _DPI,
        "savefig.dpi": _DPI,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "axes.edgecolor": palette["border_light"],
        "axes.labelcolor": palette["text_dark"],
        "xtick.color": palette["text_dark"],
        "ytick.color": palette["text_dark"],
        "text.color": palette["text_dark"],
        "grid.color": palette["grid_light"],
        "grid.linestyle": "--",
        "grid.linewidth": 0.65,
    }


def _apply_header_and_footer(
    fig: Figure,
    title: str,
    subtitle: str,
    footnote: str,
    palette: dict[str, Any],
    *,
    top_margin: float = 0.80,
    bottom_margin: float = 0.16,
) -> None:
    fig.text(
        0.02,
        0.965,
        title,
        ha="left",
        va="top",
        fontsize=11.5,
        fontweight="bold",
        color=palette["header_navy"],
    )
    if subtitle:
        fig.text(
            0.02,
            0.915,
            subtitle,
            ha="left",
            va="top",
            fontsize=8.5,
            color=palette["text_muted"],
        )
    if footnote:
        fig.text(
            0.02,
            0.015,
            footnote,
            ha="left",
            va="bottom",
            fontsize=7.3,
            color=palette["text_muted"],
        )
    fig.subplots_adjust(top=top_margin, bottom=bottom_margin)


def _style_axis(ax: Any, palette: dict[str, Any], *, grid_axis: str = "y") -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(palette["border_light"])
    ax.spines["bottom"].set_color(palette["border_light"])
    ax.grid(True, axis=grid_axis, color=palette["grid_light"], linestyle="--", linewidth=0.65)
    ax.set_axisbelow(True)
    ax.tick_params(labelsize=8.2, colors=palette["text_dark"])


def _series_color(name: str, idx: int, palette: dict[str, Any]) -> str:
    low = str(name).strip().lower()
    if low in {"pc", "pc (desktop)"}:
        return palette["pc_blue"]
    if low in {"mob", "mobile", "mobile web"}:
        return palette["accent_orange"]
    cat = palette["categorical"]
    return cat[idx % len(cat)]


# ---------------------------------------------------------------------------
# Adapters: decompose_change, compare_periods, query_data
# ---------------------------------------------------------------------------


def _apply_top_n_fold(
    items: list[dict[str, Any]],
    top_n: Optional[int],
    *,
    has_contrib_pp: bool = False,
) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]], int]:
    """Keep exact top_n items with largest |y|; fold remaining k items into 'Nhóm còn lại (k box)'."""
    if top_n is None or len(items) <= top_n:
        return items, None, 0
    ranked = sorted(items, key=lambda d: (-abs(float(d["y"])), str(d["x"])))
    kept = ranked[:top_n]
    rest = ranked[top_n:]
    other_y = sum(float(d["y"]) for d in rest)
    other_item: dict[str, Any] = {
        "x": "other_grouped",
        "label": f"Nhóm còn lại ({len(rest)} box)",
        "y": other_y,
        "folded_labels": [str(d["label"]) for d in rest[:5]],
    }
    if has_contrib_pp:
        other_item["contrib_pp"] = sum(float(d.get("contrib_pp") or 0.0) for d in rest)
    return kept, other_item, len(rest)


def _format_folded_footnote(
    folded_count: int,
    other_item: Optional[dict[str, Any]],
    *,
    noun: str = "box",
) -> str:
    labels = list((other_item or {}).get("folded_labels") or [])
    if not labels:
        return f"Nhóm còn lại gộp {folded_count} {noun} biến động nhỏ nhất."
    suffix = ", …" if folded_count > len(labels) else ""
    return f"Nhóm còn lại gộp {folded_count} {noun}: {', '.join(labels)}{suffix}."


def _adapt_decompose_change(
    data: dict[str, Any],
    req: PlotChartRequest,
    site_cfg: Optional[SiteConfig],
) -> dict[str, Any]:
    if req.chart_type not in {"waterfall_contrib", "horizontal_bar"}:
        raise ValueError(
            f"Nguồn decompose_change chỉ hỗ trợ chart_type 'waterfall_contrib' hoặc 'horizontal_bar', nhận '{req.chart_type}'."
        )

    metric = req.y_fields[0] if req.y_fields else "click_per_day_delta"
    if metric not in {"click_per_day_delta", "contrib_pp"}:
        raise ValueError(
            f"Metric '{metric}' không được hỗ trợ cho decompose_change (chỉ hỗ trợ 'click_per_day_delta', 'contrib_pp')."
        )

    movers = data.get("movers")
    if not isinstance(movers, list) or not movers:
        raise ValueError("Dữ liệu decompose_change không có danh sách movers để vẽ.")

    prefer_short = len(movers) >= 5
    items: list[dict[str, Any]] = []
    for m in movers:
        y_val = _to_float_or_none(m.get(metric))
        if y_val is None:
            continue
        bid = str(m.get("box_id", ""))
        label = _localize_entity(bid, site_cfg, prefer_short=prefer_short)
        if label == bid and m.get("display_name"):
            label = str(m["display_name"])
        items.append(
            {
                "x": bid,
                "label": label,
                "y": y_val,
                "contrib_pp": _to_float_or_none(m.get("contrib_pp")),
            }
        )

    total_delta = float(data.get("total_detail_click_per_day_delta") or 0.0)
    total_pp = float(data.get("total_contrib_pp") or 0.0)
    target_total = total_delta if metric == "click_per_day_delta" else total_pp

    # Close residual (unmapped_detail) so waterfall sum error is exactly 0.0
    sum_movers_y = sum(float(it["y"]) for it in items)
    sum_movers_pp = sum(float(it["contrib_pp"] or 0.0) for it in items)
    residual_y = target_total - sum_movers_y
    residual_pp = total_pp - sum_movers_pp
    has_unmapped = abs(residual_y) > 1e-6
    if has_unmapped:
        items.append(
            {
                "x": "unmapped",
                "label": "Box chưa map",
                "y": residual_y,
                "contrib_pp": residual_pp,
            }
        )

    kept, other_item, folded_count = _apply_top_n_fold(items, req.top_n, has_contrib_pp=True)

    summary_values: dict[str, Any] = {
        "total_a": _to_float_or_none(data.get("total_detail_click_per_day_a")),
        "total_b": _to_float_or_none(data.get("total_detail_click_per_day_b")),
        "net_delta": total_delta,
        "net_wow_pct": _to_float_or_none(data.get("total_detail_click_wow_pct")),
        "total_contrib_pp": total_pp,
    }
    if other_item is not None:
        summary_values["other_grouped_sum"] = float(other_item["y"])

    device_label = _localize_entity(data.get("device", ""), site_cfg)
    p_a_str = _format_period_span_vi(data.get("period_a"))
    p_b_str = _format_period_span_vi(data.get("period_b"))
    auto_subtitle_parts = [f"{_metric_label(metric)}"]
    if p_a_str and p_b_str:
        auto_subtitle_parts[0] = f"{_metric_label(metric)} ({p_a_str} → {p_b_str})"
    if device_label:
        auto_subtitle_parts.append(device_label)
    auto_subtitle = " · ".join(auto_subtitle_parts)

    extra_notes: list[str] = []
    if folded_count > 0:
        extra_notes.append(_format_folded_footnote(folded_count, other_item, noun="box"))
    if has_unmapped:
        extra_notes.append("Đã khép kín phần chênh lệch từ box chưa map.")

    if req.chart_type == "waterfall_contrib":
        combined = list(kept)
        negatives = sorted([it for it in combined if float(it["y"]) < 0.0], key=lambda d: float(d["y"]))
        positives = sorted([it for it in combined if float(it["y"]) > 0.0], key=lambda d: -float(d["y"]))
        zeros = [it for it in combined if float(it["y"]) == 0.0]

        ordered: list[dict[str, Any]] = []
        ordered.extend(negatives)
        if other_item is not None:
            ordered.append(other_item)
        ordered.extend(zeros)
        ordered.extend(positives)
        ordered.append(
            {
                "x": "total",
                "label": "Tổng biến động ròng",
                "y": target_total,
                "contrib_pp": total_pp,
                "is_total": True,
            }
        )

        points = [
            {
                "x": str(it["x"]),
                "label": str(it["label"]),
                "y": float(it["y"]),
                "contrib_pp": _to_float_or_none(it.get("contrib_pp")),
                **({"is_total": True} if it.get("is_total") else {}),
            }
            for it in ordered
        ]
        plotted_data: dict[str, Any] = {
            "metric": metric,
            "unit": _metric_unit(metric),
            "categories": [p["label"] for p in points],
            "series": [{"name": metric, "points": points}],
            "summary_values": sanitize_json_value(summary_values),
        }
        return {
            "plotted_data": plotted_data,
            "auto_subtitle": auto_subtitle,
            "extra_footnote_parts": extra_notes,
            "skipped_nm_labels": [],
            "row_count": len(points),
            "period_a": data.get("period_a"),
            "period_b": data.get("period_b"),
        }

    # horizontal_bar from decompose_change
    hb_items = list(kept) + ([other_item] if other_item is not None else [])
    hb_items.sort(key=lambda d: -float(d["y"]))
    points = [
        {
            "x": str(it["x"]),
            "label": str(it["label"]),
            "y": float(it["y"]),
            "contrib_pp": _to_float_or_none(it.get("contrib_pp")),
        }
        for it in hb_items
    ]
    plotted_data = {
        "metric": metric,
        "unit": _metric_unit(metric),
        "categories": [p["label"] for p in points],
        "series": [{"name": metric, "points": points}],
        "summary_values": sanitize_json_value(summary_values),
    }
    return {
        "plotted_data": plotted_data,
        "auto_subtitle": auto_subtitle,
        "extra_footnote_parts": extra_notes,
        "skipped_nm_labels": [],
        "row_count": len(points),
        "period_a": data.get("period_a"),
        "period_b": data.get("period_b"),
    }


def _row_label_for_compare(
    row: dict[str, Any],
    group_by: str,
    site_cfg: Optional[SiteConfig],
    *,
    disambiguate_device: bool,
    prefer_short: bool,
) -> tuple[str, str]:
    dev = str(row.get("device", "")).strip()
    if group_by == "box":
        bid = str(row.get("box_id", "")).strip()
        label = _localize_entity(bid, site_cfg, prefer_short=prefer_short)
        if label == bid and row.get("display_name"):
            label = str(row["display_name"])
        if disambiguate_device and dev:
            tag = _device_short_tag(dev)
            return f"{bid}_{dev}", f"{label} ({tag})"
        return bid, label
    label = _localize_entity(dev, site_cfg)
    return dev, label


def _adapt_compare_periods(
    data: dict[str, Any],
    req: PlotChartRequest,
    site_cfg: Optional[SiteConfig],
) -> dict[str, Any]:
    if req.chart_type not in {"grouped_bar", "horizontal_bar"}:
        raise ValueError(
            f"Nguồn compare_periods chỉ hỗ trợ chart_type 'grouped_bar' hoặc 'horizontal_bar', nhận '{req.chart_type}'."
        )

    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Dữ liệu compare_periods rỗng, không có dòng nào để vẽ.")

    group_by = str(data.get("group_by", "box"))
    distinct_devices = sorted({str(r.get("device", "")).strip() for r in rows if r.get("device")})
    box_ids_seen = [str(r.get("box_id", "")).strip() for r in rows if r.get("box_id")]
    has_dup_box = len(box_ids_seen) != len(set(box_ids_seen))
    disambiguate_device = (group_by == "box") and (len(distinct_devices) > 1 or has_dup_box)
    prefer_short = len(rows) >= 5

    p_a_dict = data.get("period_a") or {}
    p_b_dict = data.get("period_b") or {}
    p_a_str = _format_period_span_vi(p_a_dict)
    p_b_str = _format_period_span_vi(p_b_dict)
    label_a = f"Kỳ A ({p_a_str})" if p_a_str else "Kỳ A"
    label_b = f"Kỳ B ({p_b_str})" if p_b_str else "Kỳ B"
    dev_subtitle = ", ".join(_localize_entity(d, site_cfg) for d in distinct_devices) if distinct_devices else ""

    if req.chart_type == "grouped_bar":
        # Pick 1 or 2 metrics strictly from period_a / period_b (uniform across site/device/box)
        sample_pa = rows[0].get("period_a") or {}
        sample_pb = rows[0].get("period_b") or {}
        available_keys = sorted(set(sample_pa.keys()) & set(sample_pb.keys()))
        if req.y_fields:
            metrics = list(req.y_fields)
            if len(metrics) > 2:
                raise ValueError(
                    "grouped_bar chỉ hỗ trợ tối đa 2 metric trong y_fields (1 panel hoặc 1x2 panel)."
                )
        else:
            default_metric = "pageviews_per_day" if group_by == "site" else "clicks_per_day"
            if default_metric in available_keys:
                metrics = [default_metric]
            elif available_keys:
                metrics = [available_keys[0]]
            else:
                raise ValueError("Không tìm thấy metric hợp lệ trong period_a/period_b của compare_periods.")

        for m in metrics:
            missing_rows = [
                i
                for i, r in enumerate(rows)
                if m not in (r.get("period_a") or {}) or m not in (r.get("period_b") or {})
            ]
            if missing_rows:
                raise ValueError(
                    f"Metric '{m}' không có trong period_a/period_b của compare_periods (group_by='{group_by}'). "
                    f"Các key hiện có: {available_keys}."
                )

        categories: list[str] = []
        x_keys: list[str] = []
        for r in rows:
            xk, lbl = _row_label_for_compare(
                r,
                group_by,
                site_cfg,
                disambiguate_device=disambiguate_device,
                prefer_short=prefer_short,
            )
            x_keys.append(xk)
            categories.append(lbl)

        panels: list[dict[str, Any]] = []
        all_series_for_ledger: list[dict[str, Any]] = []
        for m in metrics:
            is_rate = m in _RATE_TO_PP_KEY
            pa_pts: list[dict[str, Any]] = []
            pb_pts: list[dict[str, Any]] = []
            badges: list[dict[str, Any]] = []
            for r, xk, lbl in zip(rows, x_keys, categories):
                va = _to_float_or_none((r.get("period_a") or {}).get(m))
                vb = _to_float_or_none((r.get("period_b") or {}).get(m))
                pa_pts.append({"x": xk, "label": lbl, "y": va})
                pb_pts.append({"x": xk, "label": lbl, "y": vb})

                if is_rate:
                    pp_key = _RATE_TO_PP_KEY[m]
                    dpp_dict = r.get("delta_pp") or {}
                    if pp_key in dpp_dict:
                        delta_val = _to_float_or_none(dpp_dict.get(pp_key))
                    elif va is not None and vb is not None:
                        delta_val = vb - va
                    else:
                        delta_val = None
                    badge_txt = format_signed_pp(delta_val) if delta_val is not None else NM_STR
                    badges.append({"x": xk, "text": badge_txt, "delta_pp": delta_val})
                else:
                    eligible = r.get("eligible_for_wow", True)
                    if eligible is False:
                        badges.append({"x": xk, "text": NM_STR, "delta_pct": None})
                    else:
                        dpct_dict = r.get("delta_pct") or {}
                        if m in dpct_dict:
                            delta_pct = _to_float_or_none(dpct_dict.get(m))
                        elif va is not None and vb is not None and va != 0:
                            delta_pct = pct_change(va, vb)
                        else:
                            delta_pct = None
                        badge_txt = format_signed_pct(delta_pct) if delta_pct is not None else NM_STR
                        badges.append({"x": xk, "text": badge_txt, "delta_pct": delta_pct})

            panel_obj = {
                "metric": m,
                "label": _metric_label(m),
                "unit": _metric_unit(m),
                "is_rate": is_rate,
                "period_a_label": label_a,
                "period_b_label": label_b,
                "period_a_points": pa_pts,
                "period_b_points": pb_pts,
                "badges": badges,
            }
            panels.append(panel_obj)
            all_series_for_ledger.append({"name": f"{m} ({label_a})", "points": pa_pts})
            all_series_for_ledger.append({"name": f"{m} ({label_b})", "points": pb_pts})

        subtitle_parts = [f"{label_a} vs {label_b}"]
        if dev_subtitle:
            subtitle_parts.append(dev_subtitle)
        auto_subtitle = " · ".join(subtitle_parts)

        plotted_data: dict[str, Any] = {
            "metric": metrics[0] if len(metrics) == 1 else " + ".join(metrics),
            "unit": _metric_unit(metrics[0]) if len(metrics) == 1 else "",
            "period_labels": [label_a, label_b],
            "categories": categories,
            "panels": panels,
            "series": all_series_for_ledger,
        }
        return {
            "plotted_data": plotted_data,
            "auto_subtitle": auto_subtitle,
            "extra_footnote_parts": [],
            "skipped_nm_labels": [],
            "row_count": len(rows),
            "period_a": p_a_dict,
            "period_b": p_b_dict,
        }

    # horizontal_bar from compare_periods
    default_hb = "pageviews_per_day" if group_by == "site" else "click_wow_pct"
    metric = req.y_fields[0] if req.y_fields else default_hb

    def _extract_hb_val(row: dict[str, Any], key: str) -> Optional[float]:
        for bucket in ("delta_pct", "delta_pp"):
            d = row.get(bucket)
            if isinstance(d, dict) and key in d:
                return _to_float_or_none(d.get(key))
        if key in row:
            return _to_float_or_none(row.get(key))
        for bucket in ("delta", "combined", "period_b", "period_a"):
            d = row.get(bucket)
            if isinstance(d, dict) and key in d:
                return _to_float_or_none(d.get(key))
        return None

    # Validate that the metric exists on at least one row
    key_exists = any(
        (
            metric in r
            or metric in (r.get("delta_pct") or {})
            or metric in (r.get("delta_pp") or {})
            or metric in (r.get("delta") or {})
            or metric in (r.get("combined") or {})
            or metric in (r.get("period_b") or {})
            or metric in (r.get("period_a") or {})
        )
        for r in rows
    )
    if not key_exists:
        available_all = sorted(
            set(rows[0].keys())
            | set((rows[0].get("period_b") or {}).keys())
            | set((rows[0].get("delta_pct") or {}).keys())
            | set((rows[0].get("delta_pp") or {}).keys())
        )
        raise ValueError(
            f"Metric '{metric}' không tồn tại trong dữ liệu compare_periods. Các key hiện có: {available_all}."
        )

    items: list[dict[str, Any]] = []
    skipped_nm: list[str] = []
    for r in rows:
        xk, lbl = _row_label_for_compare(
            r,
            group_by,
            site_cfg,
            disambiguate_device=disambiguate_device,
            prefer_short=prefer_short,
        )
        val = _extract_hb_val(r, metric)
        if val is None:
            skipped_nm.append(lbl)
            continue
        items.append({"x": xk, "label": lbl, "y": val})

    if not items:
        raise ValueError(f"Tất cả dòng đều có giá trị n/m cho metric '{metric}', không thể vẽ biểu đồ.")

    kept, other_item, folded_count = _apply_top_n_fold(items, req.top_n)
    hb_items = list(kept) + ([other_item] if other_item is not None else [])
    hb_items.sort(key=lambda d: -float(d["y"]))

    summary_values: dict[str, Any] = {}
    if other_item is not None:
        summary_values["other_grouped_sum"] = float(other_item["y"])

    extra_notes: list[str] = []
    if folded_count > 0:
        extra_notes.append(_format_folded_footnote(folded_count, other_item, noun="mục"))
    if skipped_nm:
        extra_notes.append(f"Bỏ qua nhóm n/m: {', '.join(skipped_nm)}.")

    subtitle_parts = [_metric_label(metric)]
    if p_a_str and p_b_str:
        subtitle_parts[0] = f"{_metric_label(metric)} ({p_a_str} → {p_b_str})"
    if dev_subtitle:
        subtitle_parts.append(dev_subtitle)
    auto_subtitle = " · ".join(subtitle_parts)

    points = [{"x": str(it["x"]), "label": str(it["label"]), "y": float(it["y"])} for it in hb_items]
    plotted_data = {
        "metric": metric,
        "unit": _metric_unit(metric),
        "categories": [p["label"] for p in points],
        "series": [{"name": metric, "points": points}],
        "summary_values": sanitize_json_value(summary_values),
    }
    return {
        "plotted_data": plotted_data,
        "auto_subtitle": auto_subtitle,
        "extra_footnote_parts": extra_notes,
        "skipped_nm_labels": skipped_nm,
        "row_count": len(points),
        "period_a": p_a_dict,
        "period_b": p_b_dict,
    }


def _infer_query_fields(
    columns: list[str],
    rows: list[dict[str, Any]],
    req: PlotChartRequest,
) -> tuple[str, list[str], Optional[str]]:
    col_set = set(columns)

    # Validate explicit fields first
    if req.x_field and req.x_field not in col_set:
        raise ValueError(f"Cột x_field='{req.x_field}' không tồn tại. Các cột hiện có: {columns}.")
    if req.series_field and req.series_field not in col_set:
        raise ValueError(
            f"Cột series_field='{req.series_field}' không tồn tại. Các cột hiện có: {columns}."
        )
    if req.y_fields:
        missing_y = [y for y in req.y_fields if y not in col_set]
        if missing_y:
            raise ValueError(f"Cột y_fields {missing_y} không tồn tại. Các cột hiện có: {columns}.")

    def _is_numeric_col(col: str) -> bool:
        saw_val = False
        for r in rows[:20]:
            v = r.get(col)
            if v is None:
                continue
            if isinstance(v, bool):
                return False
            if isinstance(v, (int, float, np.integer, np.floating)):
                saw_val = True
            else:
                return False
        return saw_val

    numeric_cols = [c for c in columns if _is_numeric_col(c)]
    non_numeric_cols = [c for c in columns if c not in numeric_cols]

    x_field = req.x_field
    if not x_field:
        candidates = [c for c in non_numeric_cols if c != req.series_field]
        date_cands = [
            c for c in candidates if any(tok in c.lower() for tok in ("date", "ngay", "day"))
        ]
        if len(date_cands) == 1:
            x_field = date_cands[0]
        elif len(candidates) == 1:
            x_field = candidates[0]
        else:
            raise ValueError(
                f"Không thể tự suy cột x_field duy nhất từ {columns}. Vui lòng truyền x_field rõ ràng."
            )

    y_fields = req.y_fields
    if not y_fields:
        y_cands = [c for c in numeric_cols if c not in {x_field, req.series_field}]
        if len(y_cands) == 1:
            y_fields = [y_cands[0]]
        else:
            raise ValueError(
                f"Không thể tự suy cột y_fields duy nhất từ {columns}. Vui lòng truyền y_fields rõ ràng."
            )

    return x_field, list(y_fields), req.series_field


def _adapt_query_data(
    data: dict[str, Any],
    req: PlotChartRequest,
    site_cfg: Optional[SiteConfig],
) -> dict[str, Any]:
    columns = list(data.get("columns") or [])
    rows = list(data.get("rows") or [])
    if not rows or not columns:
        raise ValueError("Kết quả truy vấn rỗng, không có dữ liệu để vẽ biểu đồ.")

    x_field, y_fields, series_field = _infer_query_fields(columns, rows, req)

    if req.chart_type == "line_trend":
        raw_x_vals: list[str] = []
        seen_x: set[str] = set()
        for r in rows:
            xv = str(r.get(x_field, "")).strip()
            if xv and xv not in seen_x:
                seen_x.add(xv)
                raw_x_vals.append(xv)
        if all(_is_iso_date(xv) for xv in raw_x_vals):
            raw_x_vals = sorted(raw_x_vals, key=lambda s: s[:10])
            x_keys = [xv[:10] for xv in raw_x_vals]
            is_date_axis = True
        else:
            x_keys = raw_x_vals
            is_date_axis = False

        if len(x_keys) < 2:
            raise ValueError("Biểu đồ line_trend cần ít nhất 2 mốc trên trục X.")

        # Validate highlight_x strictly against X domain
        highlight_set: set[str] = set()
        if req.highlight_x:
            x_key_set = set(x_keys)
            invalid_hl = []
            for h in req.highlight_x:
                hk = h[:10] if is_date_axis and _is_iso_date(h) else h
                if hk not in x_key_set:
                    invalid_hl.append(h)
                else:
                    highlight_set.add(hk)
            if invalid_hl:
                raise ValueError(
                    f"highlight_x chứa mốc không tồn tại trong dữ liệu: {invalid_hl}. "
                    f"Các mốc hiện có: {x_keys[:20]}" + ("…" if len(x_keys) > 20 else "") + "."
                )

        series_map: dict[str, dict[str, Optional[float]]] = {}
        series_order: list[str] = []
        if series_field:
            if len(y_fields) > 1:
                raise ValueError("Khi dùng series_field trên line_trend, chỉ truyền 1 cột trong y_fields.")
            y_col = y_fields[0]
            for r in rows:
                s_raw = str(r.get(series_field, "")).strip()
                s_name = _localize_entity(s_raw, site_cfg)
                if s_name not in series_map:
                    series_map[s_name] = {}
                    series_order.append(s_name)
                xv = str(r.get(x_field, "")).strip()
                xk = xv[:10] if is_date_axis else xv
                yv = _to_float_or_none(r.get(y_col))
                if xk in series_map[s_name] and yv is not None:
                    prev = series_map[s_name][xk]
                    series_map[s_name][xk] = (prev + yv) if prev is not None else yv
                else:
                    series_map[s_name][xk] = yv
            metric_desc = y_col
        else:
            for y_col in y_fields:
                s_name = _metric_label(y_col)
                series_map[s_name] = {}
                series_order.append(s_name)
                for r in rows:
                    xv = str(r.get(x_field, "")).strip()
                    xk = xv[:10] if is_date_axis else xv
                    yv = _to_float_or_none(r.get(y_col))
                    if xk in series_map[s_name] and yv is not None:
                        prev = series_map[s_name][xk]
                        series_map[s_name][xk] = (prev + yv) if prev is not None else yv
                    else:
                        series_map[s_name][xk] = yv
            metric_desc = y_fields[0] if len(y_fields) == 1 else " + ".join(y_fields)

        include_wd = len(x_keys) <= 14
        x_labels = [
            _short_date_label(xk, include_weekday=include_wd) if is_date_axis else _localize_entity(xk, site_cfg)
            for xk in x_keys
        ]
        series_payload: list[dict[str, Any]] = []
        for s_name in series_order:
            pts = []
            for xk, x_lbl in zip(x_keys, x_labels):
                pts.append(
                    {
                        "x": xk,
                        "label": x_lbl.replace("\n", " "),
                        "y": series_map[s_name].get(xk),
                        "highlighted": xk in highlight_set,
                    }
                )
            series_payload.append({"name": s_name, "points": pts})

        auto_sub = f"Chuỗi {len(x_keys)} mốc"
        if is_date_axis:
            auto_sub = f"{_short_date_label(x_keys[0], include_weekday=False)} – {_short_date_label(x_keys[-1], include_weekday=False)} ({len(x_keys)} ngày)"
        if len(series_order) > 1:
            auto_sub += " · " + " & ".join(series_order)

        has_split = bool(
            req.split_date
            and is_date_axis
            and any(idx > 0 and xk >= req.split_date for idx, xk in enumerate(x_keys))
        )
        line_extra_notes: list[str] = []
        if has_split and highlight_set:
            user_fn_low = (req.footnote or "").lower()
            if "dải vàng" not in user_fn_low and "vàng đậm" not in user_fn_low:
                line_extra_notes.append(
                    "Vùng vàng nhạt: giai đoạn sau mốc chia · Dải vàng đậm: ngày nổi bật."
                )

        return {
            "plotted_data": {
                "metric": metric_desc,
                "unit": _metric_unit(y_fields[0]) if len(y_fields) == 1 else "",
                "categories": x_keys,
                "is_date_axis": is_date_axis,
                "series": series_payload,
            },
            "auto_subtitle": auto_sub,
            "extra_footnote_parts": line_extra_notes,
            "skipped_nm_labels": [],
            "row_count": len(rows),
            "period_a": None,
            "period_b": None,
        }

    if req.chart_type == "waterfall_contrib":
        y_col = y_fields[0]
        prefer_short = len(rows) >= 5
        items: list[dict[str, Any]] = []
        for r in rows:
            xv = str(r.get(x_field, "")).strip()
            yv = _to_float_or_none(r.get(y_col))
            if yv is None:
                continue
            items.append(
                {"x": xv, "label": _localize_entity(xv, site_cfg, prefer_short=prefer_short), "y": yv}
            )
        if not items:
            raise ValueError(f"Không có giá trị số hợp lệ trong cột '{y_col}'.")
        total_val = sum(float(it["y"]) for it in items)
        kept, other_item, folded_count = _apply_top_n_fold(items, req.top_n)
        negatives = sorted([it for it in kept if float(it["y"]) < 0.0], key=lambda d: float(d["y"]))
        positives = sorted([it for it in kept if float(it["y"]) > 0.0], key=lambda d: -float(d["y"]))
        zeros = [it for it in kept if float(it["y"]) == 0.0]
        ordered = negatives + ([other_item] if other_item else []) + zeros + positives
        ordered.append({"x": "total", "label": "Tổng biến động ròng", "y": total_val, "is_total": True})

        summary_values: dict[str, Any] = {"net_delta": total_val}
        if other_item is not None:
            summary_values["other_grouped_sum"] = float(other_item["y"])
        extra_notes = (
            [_format_folded_footnote(folded_count, other_item, noun="mục")]
            if folded_count > 0
            else []
        )
        points = [
            {
                "x": str(it["x"]),
                "label": str(it["label"]),
                "y": float(it["y"]),
                **({"is_total": True} if it.get("is_total") else {}),
            }
            for it in ordered
        ]
        return {
            "plotted_data": {
                "metric": y_col,
                "unit": _metric_unit(y_col),
                "categories": [p["label"] for p in points],
                "series": [{"name": y_col, "points": points}],
                "summary_values": sanitize_json_value(summary_values),
            },
            "auto_subtitle": _metric_label(y_col),
            "extra_footnote_parts": extra_notes,
            "skipped_nm_labels": [],
            "row_count": len(points),
            "period_a": None,
            "period_b": None,
        }

    if req.chart_type == "horizontal_bar":
        y_col = y_fields[0]
        prefer_short = len(rows) >= 5
        items = []
        skipped_nm: list[str] = []
        for r in rows:
            xv = str(r.get(x_field, "")).strip()
            lbl = _localize_entity(xv, site_cfg, prefer_short=prefer_short)
            yv = _to_float_or_none(r.get(y_col))
            if yv is None:
                skipped_nm.append(lbl)
                continue
            items.append({"x": xv, "label": lbl, "y": yv})
        if not items:
            raise ValueError(f"Tất cả dòng đều có giá trị null/n/m cho cột '{y_col}'.")
        kept, other_item, folded_count = _apply_top_n_fold(items, req.top_n)
        hb_items = list(kept) + ([other_item] if other_item else [])
        hb_items.sort(key=lambda d: -float(d["y"]))
        summary_values = {"other_grouped_sum": float(other_item["y"])} if other_item else {}
        extra_notes = []
        if folded_count > 0:
            extra_notes.append(_format_folded_footnote(folded_count, other_item, noun="mục"))
        if skipped_nm:
            extra_notes.append(f"Bỏ qua nhóm n/m: {', '.join(skipped_nm)}.")
        points = [{"x": str(it["x"]), "label": str(it["label"]), "y": float(it["y"])} for it in hb_items]
        return {
            "plotted_data": {
                "metric": y_col,
                "unit": _metric_unit(y_col),
                "categories": [p["label"] for p in points],
                "series": [{"name": y_col, "points": points}],
                "summary_values": sanitize_json_value(summary_values),
            },
            "auto_subtitle": _metric_label(y_col),
            "extra_footnote_parts": extra_notes,
            "skipped_nm_labels": skipped_nm,
            "row_count": len(points),
            "period_a": None,
            "period_b": None,
        }

    if req.chart_type == "grouped_bar":
        prefer_short = len(rows) >= 5
        x_keys: list[str] = []
        seen_x = set()
        for r in rows:
            xv = str(r.get(x_field, "")).strip()
            if xv not in seen_x:
                seen_x.add(xv)
                x_keys.append(xv)
        x_labels = [_localize_entity(xk, site_cfg, prefer_short=prefer_short) for xk in x_keys]

        if series_field:
            if len(y_fields) > 1:
                raise ValueError("Khi dùng series_field trên grouped_bar, chỉ truyền 1 cột trong y_fields.")
            y_col = y_fields[0]
            s_order: list[str] = []
            s_map: dict[str, dict[str, Optional[float]]] = {}
            for r in rows:
                s_name = _localize_entity(str(r.get(series_field, "")).strip(), site_cfg)
                if s_name not in s_map:
                    s_map[s_name] = {}
                    s_order.append(s_name)
                xv = str(r.get(x_field, "")).strip()
                s_map[s_name][xv] = _to_float_or_none(r.get(y_col))
            if len(s_order) != 2:
                raise ValueError(
                    f"grouped_bar từ truy vấn yêu cầu đúng 2 nhóm trong series_field để so sánh cặp, nhận {len(s_order)}."
                )
            sa, sb = s_order[0], s_order[1]
            pa_pts = [{"x": xk, "label": lbl, "y": s_map[sa].get(xk)} for xk, lbl in zip(x_keys, x_labels)]
            pb_pts = [{"x": xk, "label": lbl, "y": s_map[sb].get(xk)} for xk, lbl in zip(x_keys, x_labels)]
            panels = [
                {
                    "metric": y_col,
                    "label": _metric_label(y_col),
                    "unit": _metric_unit(y_col),
                    "is_rate": y_col in _RATE_TO_PP_KEY or y_col.endswith("_pct"),
                    "period_a_label": sa,
                    "period_b_label": sb,
                    "period_a_points": pa_pts,
                    "period_b_points": pb_pts,
                    "badges": [],
                }
            ]
            plotted_data = {
                "metric": y_col,
                "unit": _metric_unit(y_col),
                "categories": x_labels,
                "panels": panels,
                "series": [
                    {"name": sa, "points": pa_pts},
                    {"name": sb, "points": pb_pts},
                ],
            }
        else:
            if len(y_fields) != 2:
                raise ValueError(
                    "grouped_bar từ truy vấn cần series_field (2 nhóm) hoặc đúng 2 cột số trong y_fields."
                )
            ya, yb = y_fields[0], y_fields[1]
            la, lb = _metric_label(ya), _metric_label(yb)
            pa_pts = []
            pb_pts = []
            for xk, lbl in zip(x_keys, x_labels):
                row_m = next((r for r in rows if str(r.get(x_field, "")).strip() == xk), {})
                pa_pts.append({"x": xk, "label": lbl, "y": _to_float_or_none(row_m.get(ya))})
                pb_pts.append({"x": xk, "label": lbl, "y": _to_float_or_none(row_m.get(yb))})
            panels = [
                {
                    "metric": f"{ya}_vs_{yb}",
                    "label": f"{la} vs {lb}",
                    "unit": _metric_unit(ya),
                    "is_rate": False,
                    "period_a_label": la,
                    "period_b_label": lb,
                    "period_a_points": pa_pts,
                    "period_b_points": pb_pts,
                    "badges": [],
                }
            ]
            plotted_data = {
                "metric": f"{ya}_vs_{yb}",
                "unit": _metric_unit(ya),
                "categories": x_labels,
                "panels": panels,
                "series": [
                    {"name": la, "points": pa_pts},
                    {"name": lb, "points": pb_pts},
                ],
            }
        return {
            "plotted_data": plotted_data,
            "auto_subtitle": f"{_metric_label(y_fields[0])}",
            "extra_footnote_parts": [],
            "skipped_nm_labels": [],
            "row_count": len(rows),
            "period_a": None,
            "period_b": None,
        }

    # stacked_bar
    stack_mode = "percent_100" if req.value_format in {"auto", "pct"} else "absolute"
    x_keys = []
    seen_x = set()
    for r in rows:
        xv = str(r.get(x_field, "")).strip()
        if xv not in seen_x:
            seen_x.add(xv)
            x_keys.append(xv)
    x_labels = [_localize_entity(xk, site_cfg, prefer_short=len(x_keys) >= 5) for xk in x_keys]

    series_order = []
    matrix: dict[str, dict[str, float]] = {}
    if series_field:
        y_col = y_fields[0]
        for r in rows:
            s_name = _localize_entity(str(r.get(series_field, "")).strip(), site_cfg)
            if s_name not in matrix:
                matrix[s_name] = {xk: 0.0 for xk in x_keys}
                series_order.append(s_name)
            xv = str(r.get(x_field, "")).strip()
            yv = _to_float_or_none(r.get(y_col)) or 0.0
            matrix[s_name][xv] += max(0.0, yv)
        metric_name = y_col
    else:
        for y_col in y_fields:
            s_name = _metric_label(y_col)
            matrix[s_name] = {xk: 0.0 for xk in x_keys}
            series_order.append(s_name)
            for r in rows:
                xv = str(r.get(x_field, "")).strip()
                yv = _to_float_or_none(r.get(y_col)) or 0.0
                matrix[s_name][xv] += max(0.0, yv)
        metric_name = " + ".join(y_fields)

    totals_by_x: dict[str, float] = {
        xk: sum(matrix[s][xk] for s in series_order) for xk in x_keys
    }
    series_payload = []
    for s_name in series_order:
        pts = []
        for xk, lbl in zip(x_keys, x_labels):
            raw_v = matrix[s_name][xk]
            tot = totals_by_x[xk]
            share_pct = (raw_v / tot * 100.0) if tot > 0.0 else 0.0
            pts.append(
                {
                    "x": xk,
                    "label": lbl,
                    "raw_value": raw_v,
                    "share_pct": share_pct,
                    "y": share_pct if stack_mode == "percent_100" else raw_v,
                }
            )
        series_payload.append({"name": s_name, "points": pts})

    return {
        "plotted_data": {
            "metric": metric_name,
            "stack_mode": stack_mode,
            "unit": "%" if stack_mode == "percent_100" else _metric_unit(y_fields[0]),
            "categories": x_labels,
            "totals": [totals_by_x[xk] for xk in x_keys],
            "series": series_payload,
        },
        "auto_subtitle": (
            f"Cơ cấu tỷ trọng 100% ({_metric_label(metric_name)})"
            if stack_mode == "percent_100"
            else f"Tổng giá trị tuyệt đối ({_metric_label(metric_name)})"
        ),
        "extra_footnote_parts": [],
        "skipped_nm_labels": [],
        "row_count": len(rows),
        "period_a": None,
        "period_b": None,
    }


# ---------------------------------------------------------------------------
# OO-API Renderers (NEVER use matplotlib.pyplot)
# ---------------------------------------------------------------------------


def _compute_line_ref_indices(
    x_keys: Sequence[str],
    is_date_axis: bool,
    split_date: Optional[str],
    hl_indices: Sequence[int],
) -> list[int]:
    """Return indices for same-weekday prior-week (t - 7d) reference dates behind post-split highlights."""
    if not is_date_axis or not split_date or not hl_indices:
        return []
    try:
        split_dt = date.fromisoformat(str(split_date).strip()[:10])
    except ValueError:
        return []

    key_to_idx = {str(xk).strip()[:10]: i for i, xk in enumerate(x_keys)}
    hl_set = set(hl_indices)
    ref_set: set[int] = set()
    for hi in hl_indices:
        if hi < 0 or hi >= len(x_keys):
            continue
        try:
            hi_dt = date.fromisoformat(str(x_keys[hi]).strip()[:10])
        except ValueError:
            continue
        if hi_dt >= split_dt:
            ref_key = (hi_dt - timedelta(days=7)).isoformat()
            ref_idx = key_to_idx.get(ref_key)
            if ref_idx is not None and ref_idx not in hl_set:
                ref_set.add(ref_idx)
    return sorted(ref_set)


def _render_line_trend(
    plotted_data: dict[str, Any],
    req: PlotChartRequest,
    title: str,
    subtitle: str,
    footnote: str,
    palette: dict[str, Any],
) -> tuple[Figure, tuple[float, float], str, Optional[str]]:
    x_keys: list[str] = plotted_data["categories"]
    is_date_axis: bool = bool(plotted_data.get("is_date_axis", False))
    series_list: list[dict[str, Any]] = plotted_data["series"]
    n_pts = len(x_keys)
    x_idx = np.arange(n_pts, dtype=float)

    peaks: list[float] = []
    for s in series_list:
        vals = [abs(float(p["y"])) for p in s["points"] if p.get("y") is not None]
        peaks.append(max(vals) if vals else 0.0)
    pos_peaks = [p for p in peaks if p > 0.0]
    auto_facet = (
        len(series_list) >= 2
        and len(pos_peaks) >= 2
        and (max(pos_peaks) / min(pos_peaks)) >= _FACET_RATIO_THRESHOLD
    )

    if auto_facet:
        figsize = (8.0, 5.4)
        layout_str = f"{len(series_list)}x1"
        fig = Figure(figsize=figsize, dpi=_DPI, facecolor="white")
        axes = [
            fig.add_subplot(len(series_list), 1, i + 1)
            for i in range(len(series_list))
        ]
        for ax in axes[:-1]:
            ax.tick_params(labelbottom=False)
    else:
        figsize = (8.0, 4.6)
        layout_str = "1x1"
        fig = Figure(figsize=figsize, dpi=_DPI, facecolor="white")
        axes = [fig.add_subplot(1, 1, 1)]

    # Dynamic split_date position
    split_x: Optional[float] = None
    split_marker: Optional[str] = None
    if req.split_date and is_date_axis:
        for idx, xk in enumerate(x_keys):
            if xk >= req.split_date:
                if idx > 0:
                    split_x = idx - 0.5
                    split_marker = f"x={split_x:.1f}"
                break

    hl_indices = [
        i for i, xk in enumerate(x_keys)
        if any(p.get("highlighted") for s in series_list for p in s["points"] if p["x"] == xk)
    ]
    ref_indices = _compute_line_ref_indices(x_keys, is_date_axis, req.split_date, hl_indices)

    # Dynamic X ticks
    if n_pts <= 14:
        tick_idx = list(range(n_pts))
    elif n_pts <= 35:
        step = 2 if n_pts <= 22 else 3
        tick_set = set(range(0, n_pts, step)) | {0, n_pts - 1} | set(hl_indices) | set(ref_indices)
        if split_x is not None:
            after_split = int(math.ceil(split_x))
            if 0 <= after_split < n_pts:
                tick_set.add(after_split)
        tick_idx = sorted(tick_set)
    else:
        step = max(7, int(round(n_pts / 8)))
        tick_set = set(range(0, n_pts, step)) | {0, n_pts - 1} | set(hl_indices) | set(ref_indices)
        tick_idx = sorted(tick_set)

    tick_labels = [
        _short_date_label(x_keys[i], include_weekday=(n_pts <= 14))
        if is_date_axis
        else _wrap_label(str(series_list[0]["points"][i]["label"]), width=12, max_lines=2)
        for i in tick_idx
    ]

    hl_set = set(hl_indices)
    metric_name = str(plotted_data.get("metric", ""))

    def _compute_line_ylim(vals: list[float]) -> tuple[float, float]:
        if not vals:
            return (0.0, 1.0)
        min_v = min(vals)
        max_v = max(vals)
        y_span = max(max_v - min_v, abs(max_v) * 0.15, 1.0)
        lower = max(0.0, min_v - y_span * 0.14) if min_v >= 0.0 else (min_v - y_span * 0.14)
        upper = max_v + y_span * 0.22
        return (lower, upper)

    # Precompute global ylim and collision-free label offsets when sharing a single axis
    global_vals = [
        float(p["y"])
        for s in series_list
        for p in s["points"]
        if p.get("y") is not None and not math.isnan(float(p["y"]))
    ]
    global_ylim = _compute_line_ylim(global_vals)
    global_span = (
        max(max(global_vals) - min(global_vals), abs(max(global_vals)) * 0.15, 1.0)
        if global_vals
        else 1.0
    )

    shared_offsets: dict[tuple[int, int], tuple[float, float]] = {}
    if not auto_facet and len(series_list) > 1:
        # Collect every (s_idx, y) that will be annotated at each x index
        points_by_xi: dict[int, list[tuple[int, float]]] = {}
        for s_idx, s in enumerate(series_list):
            ys_s = [
                float(p["y"]) if p.get("y") is not None else math.nan
                for p in s["points"]
            ]
            valid_pairs_s = [(i, ys_s[i]) for i in range(n_pts) if not math.isnan(ys_s[i])]
            if not valid_pairs_s:
                continue
            max_i_s = max(valid_pairs_s, key=lambda t: t[1])[0]
            lbl_idx_s = sorted(hl_set) if hl_set else [max_i_s]
            labeled_s = set(lbl_idx_s)
            ref_idx_s = [
                ri
                for ri in ref_indices
                if ri not in labeled_s and not any(abs(ri - li) <= 1 for li in labeled_s)
            ]
            for xi in lbl_idx_s + ref_idx_s:
                if not math.isnan(ys_s[xi]):
                    points_by_xi.setdefault(xi, []).append((s_idx, ys_s[xi]))

        collision_thresh = global_span * 0.10
        for xi, entries in points_by_xi.items():
            # Sort descending by y so upper points are placed above and lower points below
            entries_sorted = sorted(entries, key=lambda item: (-item[1], item[0]))
            clusters: list[list[tuple[int, float]]] = []
            for entry in entries_sorted:
                if not clusters or (clusters[-1][-1][1] - entry[1]) >= collision_thresh:
                    clusters.append([entry])
                else:
                    clusters[-1].append(entry)

            for cluster in clusters:
                c_len = len(cluster)
                if c_len == 1:
                    s_idx_c = cluster[0][0]
                    shared_offsets[(s_idx_c, xi)] = (0.0, 9.0)
                elif c_len == 2:
                    ox_top = -6.0 if 0 < xi < n_pts - 1 else 0.0
                    ox_bot = 6.0 if 0 < xi < n_pts - 1 else 0.0
                    shared_offsets[(cluster[0][0], xi)] = (ox_top, 10.0)
                    shared_offsets[(cluster[1][0], xi)] = (ox_bot, -13.0)
                else:
                    shared_offsets[(cluster[0][0], xi)] = (0.0, 11.0)
                    shared_offsets[(cluster[-1][0], xi)] = (0.0, -14.0)
                    for k in range(1, c_len - 1):
                        if k % 2 == 1:
                            ox = -18.0 if xi > 0 else 18.0
                            oy = 11.0 + 11.0 * ((k + 1) // 2)
                        else:
                            ox = 18.0 if xi < n_pts - 1 else -18.0
                            oy = -14.0 - 11.0 * (k // 2)
                        shared_offsets[(cluster[k][0], xi)] = (ox, oy)

    def _draw_series_on_ax(ax: Any, s: dict[str, Any], s_idx: int) -> None:
        color = _series_color(s["name"], s_idx, palette)
        ys = np.array(
            [float(p["y"]) if p.get("y") is not None else np.nan for p in s["points"]],
            dtype=float,
        )
        ax.plot(
            x_idx,
            ys,
            color=color,
            linewidth=2.2,
            marker="o",
            markersize=4.8,
            markerfacecolor="white",
            markeredgecolor=color,
            markeredgewidth=1.4,
            label=s["name"],
            zorder=4,
        )
        valid_pairs = [(i, float(ys[i])) for i in range(n_pts) if not np.isnan(ys[i])]
        if not valid_pairs:
            return
        max_i, _ = max(valid_pairs, key=lambda t: t[1])
        label_indices = sorted(hl_set | {max_i}) if auto_facet or len(series_list) == 1 else sorted(hl_set)
        if not label_indices:
            label_indices = [max_i]

        for li in label_indices:
            yv = ys[li]
            if np.isnan(yv):
                continue
            if li in hl_set:
                ax.scatter(
                    [x_idx[li]],
                    [yv],
                    s=72,
                    color=palette["bad_red"],
                    edgecolor="white",
                    linewidth=1.3,
                    zorder=6,
                )
            txt = _format_value(float(yv), req.value_format, metric_name)
            ha = "left" if li == 0 else ("right" if li == n_pts - 1 else "center")
            if (s_idx, li) in shared_offsets:
                offset_x, offset_y = shared_offsets[(s_idx, li)]
            else:
                offset_x = 0.0
                offset_y = 8.0 if (li == max_i or li in hl_set) else -12.0
                if not auto_facet and len(series_list) > 1 and s_idx % 2 == 1:
                    offset_y = -13.0
            ax.annotate(
                txt,
                xy=(x_idx[li], yv),
                xytext=(offset_x, offset_y),
                textcoords="offset points",
                ha=ha,
                va="bottom" if offset_y > 0 else "top",
                fontsize=7.9,
                fontweight="bold" if (li in hl_set or li == max_i) else "normal",
                color=palette["bad_red"] if li in hl_set else color,
                bbox=dict(boxstyle="round,pad=0.16", facecolor="white", edgecolor="none", alpha=0.82),
                zorder=7,
            )

        # Neutral text-only annotation for auto t - 7d reference points (never changes highlighted flag or marker)
        labeled_set = set(label_indices)
        for ri in ref_indices:
            if ri in labeled_set or any(abs(ri - li) <= 1 for li in labeled_set):
                continue
            yv = ys[ri]
            if np.isnan(yv):
                continue
            txt = _format_value(float(yv), req.value_format, metric_name)
            ha = "left" if ri == 0 else ("right" if ri == n_pts - 1 else "center")
            if (s_idx, ri) in shared_offsets:
                offset_x, offset_y = shared_offsets[(s_idx, ri)]
            else:
                offset_x = 0.0
                offset_y = -13.0 if (not auto_facet and len(series_list) > 1 and s_idx % 2 == 1) else 8.0
            ax.annotate(
                txt,
                xy=(x_idx[ri], float(yv)),
                xytext=(offset_x, offset_y),
                textcoords="offset points",
                ha=ha,
                va="bottom" if offset_y > 0 else "top",
                fontsize=7.6,
                fontweight="normal",
                color=palette["text_muted"],
                bbox=dict(boxstyle="round,pad=0.16", facecolor="white", edgecolor="none", alpha=0.88),
                zorder=6,
            )

    for i, ax in enumerate(axes):
        _style_axis(ax, palette, grid_axis="y")
        if split_x is not None:
            ax.axvspan(split_x, n_pts - 0.5, color=palette["post_split_shade"], alpha=0.45, zorder=0)
            ax.axvline(split_x, color=palette["bad_red"], linestyle="--", linewidth=1.2, alpha=0.85, zorder=2)
        for hi in hl_indices:
            ax.axvspan(hi - 0.36, hi + 0.36, color=palette["amber_highlight"], alpha=0.55, zorder=1)
        ax.set_xlim(-0.5, n_pts - 0.5)
        ax.yaxis.set_major_formatter(_thousands_fmt() if req.value_format in {"auto", "int"} else FuncFormatter(lambda v, _: _format_value(v, req.value_format, metric_name)))

        if auto_facet:
            _draw_series_on_ax(ax, series_list[i], i)
            s_vals = [
                float(p["y"])
                for p in series_list[i]["points"]
                if p.get("y") is not None and not math.isnan(float(p["y"]))
            ]
            ax.set_ylim(*_compute_line_ylim(s_vals))
            ax.set_title(series_list[i]["name"], loc="left", fontsize=9.0, fontweight="bold", color=_series_color(series_list[i]["name"], i, palette), pad=4)
        else:
            for si, s in enumerate(series_list):
                _draw_series_on_ax(ax, s, si)
            ax.set_ylim(*global_ylim)
            if len(series_list) > 1:
                ax.legend(
                    loc="lower left",
                    bbox_to_anchor=(0.0, 1.02),
                    frameon=False,
                    fontsize=8.0,
                    ncol=min(3, len(series_list)),
                    borderaxespad=0.0,
                )

    axes[-1].set_xticks(tick_idx)
    axes[-1].set_xticklabels(tick_labels, fontsize=7.8)

    if auto_facet:
        fig.subplots_adjust(left=0.10, right=0.97, hspace=0.22)
    else:
        fig.subplots_adjust(left=0.10, right=0.97)
    has_top_legend = (not auto_facet) and (len(series_list) > 1)
    top_margin = 0.81 if auto_facet else ((0.73 if len(series_list) > 3 else 0.76) if has_top_legend else 0.79)
    _apply_header_and_footer(
        fig,
        title,
        subtitle,
        footnote,
        palette,
        top_margin=top_margin,
        bottom_margin=0.15 if auto_facet else 0.17,
    )
    return fig, figsize, layout_str, split_marker


def _render_waterfall_contrib(
    plotted_data: dict[str, Any],
    req: PlotChartRequest,
    title: str,
    subtitle: str,
    footnote: str,
    palette: dict[str, Any],
) -> tuple[Figure, tuple[float, float], str, Optional[str]]:
    points: list[dict[str, Any]] = plotted_data["series"][0]["points"]
    metric = str(plotted_data.get("metric", ""))
    n_bars = len(points)
    figsize = (8.6, 4.9) if n_bars >= 9 else (8.0, 4.6)
    fig = Figure(figsize=figsize, dpi=_DPI, facecolor="white")
    ax = fig.add_subplot(1, 1, 1)
    _style_axis(ax, palette, grid_axis="y")

    x_pos = np.arange(n_bars, dtype=float)

    running = 0.0
    bottoms: list[float] = []
    heights: list[float] = []
    colors: list[str] = []
    tops_for_lim: list[float] = [0.0]
    bottoms_for_lim: list[float] = [0.0]

    prev_end: Optional[float] = None
    for idx, pt in enumerate(points):
        val = float(pt["y"])
        is_total = bool(pt.get("is_total", False))
        if is_total:
            bottom = min(0.0, val)
            height = abs(val)
            color = palette["header_navy"]
            end_val = val
        else:
            start = running
            end_val = running + val
            bottom = min(start, end_val)
            height = abs(val)
            if pt["x"] == "other_grouped":
                color = palette["neutral_gray"]
            elif val < 0.0:
                color = palette["bad_red"]
            elif val > 0.0:
                color = palette["good_green"]
            else:
                color = palette["neutral_gray"]
            running = end_val

        if prev_end is not None and not is_total:
            ax.plot(
                [idx - 0.66, idx - 0.34],
                [prev_end, prev_end],
                color=palette["neutral_gray"],
                linestyle="--",
                linewidth=0.85,
                alpha=0.75,
                zorder=1,
            )
        elif prev_end is not None and is_total:
            ax.plot(
                [idx - 0.66, idx - 0.34],
                [prev_end, prev_end],
                color=palette["header_navy"],
                linestyle="--",
                linewidth=0.9,
                alpha=0.75,
                zorder=1,
            )

        bottoms.append(bottom)
        heights.append(height)
        colors.append(color)
        tops_for_lim.append(bottom + height)
        bottoms_for_lim.append(bottom)
        prev_end = end_val

    ax.bar(x_pos, heights, bottom=bottoms, width=0.66, color=colors, edgecolor="white", linewidth=0.6, zorder=3)
    ax.axhline(0.0, color=palette["text_dark"], linewidth=0.9, zorder=2)

    y_min = min(bottoms_for_lim)
    y_max = max(tops_for_lim)
    y_span = max(y_max - y_min, 1.0)
    ax.set_ylim(y_min - y_span * 0.22, y_max + y_span * 0.24)
    label_gap = y_span * 0.025

    for idx, pt in enumerate(points):
        val = float(pt["y"])
        is_total = bool(pt.get("is_total", False))
        val_txt = _format_value(val, req.value_format, metric, signed=True)
        pp_val = pt.get("contrib_pp")
        if metric != "contrib_pp" and pp_val is not None:
            txt = f"{val_txt}\n({format_signed_pp(pp_val)})"
        else:
            txt = val_txt

        if val < 0.0:
            y_txt = bottoms[idx] - label_gap
            va = "top"
        else:
            y_txt = bottoms[idx] + heights[idx] + label_gap
            va = "bottom"

        ax.text(
            x_pos[idx],
            y_txt,
            txt,
            ha="center",
            va=va,
            fontsize=7.0 if n_bars >= 7 else 7.6,
            fontweight="bold" if is_total else "normal",
            color=palette["header_navy"] if is_total else (palette["bad_red"] if val < 0 else (palette["good_green"] if val > 0 else palette["neutral_gray"])),
            zorder=5,
        )

    if n_bars >= 9:
        wrap_w = 11
        max_lines = 3
        x_fontsize = 7.1
        x_labels = [_wrap_label(str(pt["label"]), width=wrap_w, max_lines=max_lines) for pt in points]
        ax.set_xticks(x_pos)
        max_line_chars = max(
            (len(line) for lbl in x_labels for line in lbl.splitlines()),
            default=0,
        )
        slot_pt = figsize[0] * (0.98 - 0.10) * 72.0 / max(n_bars, 1)
        needs_rotation = (max_line_chars * (x_fontsize * 0.56)) > (slot_pt * 0.92)
        if needs_rotation:
            ax.set_xticklabels(
                x_labels,
                fontsize=x_fontsize,
                rotation=20,
                ha="right",
                rotation_mode="anchor",
            )
            bottom_margin = 0.22
        else:
            ax.set_xticklabels(x_labels, fontsize=x_fontsize)
            bottom_margin = 0.20
    else:
        wrap_w = 13 if n_bars >= 6 else 18
        x_labels = [_wrap_label(str(pt["label"]), width=wrap_w, max_lines=2) for pt in points]
        ax.set_xticks(x_pos)
        ax.set_xticklabels(x_labels, fontsize=7.6 if n_bars >= 7 else 8.1)
        bottom_margin = 0.18
    ax.set_xlim(-0.55, n_bars - 0.45)
    ax.set_ylabel(_metric_label(metric), fontsize=8.0, color=palette["text_muted"], labelpad=6)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _format_value(v, req.value_format, metric)))

    has_pos = any(
        (not bool(pt.get("is_total", False))) and pt["x"] != "other_grouped" and float(pt["y"]) > 0.0
        for pt in points
    )
    has_neg = any(
        (not bool(pt.get("is_total", False))) and pt["x"] != "other_grouped" and float(pt["y"]) < 0.0
        for pt in points
    )
    has_other = any(
        (not bool(pt.get("is_total", False)))
        and (pt["x"] == "other_grouped" or (colors[i] == palette["neutral_gray"] and heights[i] > 0.0))
        for i, pt in enumerate(points)
    )
    has_total = any(bool(pt.get("is_total", False)) for pt in points)

    legend_handles: list[Patch] = []
    if has_pos:
        legend_handles.append(Patch(facecolor=palette["good_green"], label="Tăng"))
    if has_neg:
        legend_handles.append(Patch(facecolor=palette["bad_red"], label="Giảm"))
    if has_other:
        legend_handles.append(Patch(facecolor=palette["neutral_gray"], label="Nhóm còn lại"))
    if has_total:
        legend_handles.append(Patch(facecolor=palette["header_navy"], label="Tổng ròng"))
    if legend_handles:
        ax.legend(
            handles=legend_handles,
            loc="upper right",
            frameon=True,
            facecolor="white",
            edgecolor=palette["grid_light"],
            fontsize=7.4,
            ncol=len(legend_handles),
        )

    fig.subplots_adjust(left=0.10, right=0.98)
    _apply_header_and_footer(fig, title, subtitle, footnote, palette, top_margin=0.80, bottom_margin=bottom_margin)
    return fig, figsize, "1x1", None


def _render_grouped_bar(
    plotted_data: dict[str, Any],
    req: PlotChartRequest,
    title: str,
    subtitle: str,
    footnote: str,
    palette: dict[str, Any],
    site_cfg: Optional[SiteConfig] = None,
) -> tuple[Figure, tuple[float, float], str, Optional[str]]:
    panels: list[dict[str, Any]] = plotted_data["panels"]
    n_panels = len(panels)
    figsize = (8.4, 4.6) if n_panels == 2 else (8.0, 4.6)
    layout_str = f"1x{n_panels}"
    fig = Figure(figsize=figsize, dpi=_DPI, facecolor="white")

    for p_idx, panel in enumerate(panels):
        ax = fig.add_subplot(1, n_panels, p_idx + 1)
        _style_axis(ax, palette, grid_axis="y")
        pa_pts = panel["period_a_points"]
        pb_pts = panel["period_b_points"]
        badges = panel.get("badges") or []
        labels = [str(p["label"]) for p in pa_pts]
        n_cats = len(labels)
        x_pos = np.arange(n_cats, dtype=float)
        width = 0.34 if n_cats <= 6 else 0.38

        va = [float(p["y"]) if p.get("y") is not None else 0.0 for p in pa_pts]
        vb = [float(p["y"]) if p.get("y") is not None else 0.0 for p in pb_pts]
        min_v = min(min(va, default=0.0), min(vb, default=0.0), 0.0)
        max_v = max(max(va, default=0.0), max(vb, default=0.0), 0.0)
        has_neg = min_v < 0.0

        m_name = str(panel["metric"])
        thresh_val: Optional[float] = None
        if m_name == "ctr_pct" and max_v >= 1.0:
            thresh_val = float(site_cfg.thresholds.ctr_good) if site_cfg is not None else 2.0
        elif m_name == "ctp_pct" and max_v >= 1.0:
            thresh_val = float(site_cfg.thresholds.ctp_good) if site_cfg is not None else 10.0

        if has_neg:
            y_span = max(max_v - min_v, 1e-6)
            y_low = min(min_v - y_span * 0.24, min_v * 1.32)
            y_high = max(max_v * 1.32, y_span * 0.22)
            if thresh_val is not None:
                y_high = max(y_high, thresh_val * 1.18)
            ax.set_ylim(y_low, y_high)
            ax.axhline(0.0, color=palette["text_dark"], linewidth=0.9, zorder=2)
            label_pad = y_span * 0.025
        else:
            top_bound = max(max_v, 1e-6)
            y_low = 0.0
            y_high = top_bound * 1.30
            if thresh_val is not None:
                y_high = max(y_high, thresh_val * 1.18)
            ax.set_ylim(y_low, y_high)
            y_span = y_high
            label_pad = top_bound * 0.02

        bars_a = ax.bar(
            x_pos - width / 2,
            va,
            width=width,
            color=palette["period_a_blue"],
            edgecolor="white",
            linewidth=0.6,
            label=panel["period_a_label"],
            zorder=3,
        )
        bars_b = ax.bar(
            x_pos + width / 2,
            vb,
            width=width,
            color=palette["header_navy"],
            edgecolor="white",
            linewidth=0.6,
            label=panel["period_b_label"],
            zorder=3,
        )

        if thresh_val is not None:
            ax.axhline(
                thresh_val,
                color=palette["accent_orange"],
                linestyle="--",
                linewidth=1.1,
                alpha=0.85,
                zorder=2,
            )
            ax.annotate(
                f"Ngưỡng chuẩn {thresh_val:.1f}%",
                xy=(0.99, thresh_val),
                xycoords=("axes fraction", "data"),
                xytext=(0, 3),
                textcoords="offset points",
                ha="right",
                va="bottom",
                fontsize=7.0,
                fontweight="bold",
                color=palette["accent_orange"],
                bbox=dict(boxstyle="round,pad=0.14", facecolor="white", edgecolor="none", alpha=0.80),
                zorder=6,
            )

        eff_fmt: ValueFormat = req.value_format
        if eff_fmt == "auto" and panel.get("is_rate"):
            eff_fmt = "pct"

        for i in range(n_cats):
            ya_raw = pa_pts[i].get("y")
            yb_raw = pb_pts[i].get("y")
            ta = _format_value(ya_raw, eff_fmt, m_name, signed=has_neg)
            tb = _format_value(yb_raw, eff_fmt, m_name, signed=has_neg)
            fs_bar = 7.0 if n_panels == 2 else 7.5
            if va[i] < 0.0:
                ax.text(bars_a[i].get_x() + width / 2, va[i] - label_pad, ta, ha="center", va="top", fontsize=fs_bar, color=palette["text_dark"])
            else:
                ax.text(bars_a[i].get_x() + width / 2, va[i] + label_pad, ta, ha="center", va="bottom", fontsize=fs_bar, color=palette["text_dark"])
            if vb[i] < 0.0:
                ax.text(bars_b[i].get_x() + width / 2, vb[i] - label_pad, tb, ha="center", va="top", fontsize=fs_bar, fontweight="bold", color=palette["header_navy"])
            else:
                ax.text(bars_b[i].get_x() + width / 2, vb[i] + label_pad, tb, ha="center", va="bottom", fontsize=fs_bar, fontweight="bold", color=palette["header_navy"])

            if i < len(badges) and badges[i].get("text"):
                b_txt = str(badges[i]["text"])
                b_color = palette["neutral_gray"]
                if b_txt.startswith("+"):
                    b_color = palette["good_green"]
                elif b_txt.startswith("-"):
                    b_color = palette["bad_red"]
                top_pair = max(va[i], vb[i], 0.0)
                badge_offset = y_span * 0.125 if has_neg else max(max_v, 1e-6) * 0.125
                ax.text(
                    x_pos[i],
                    top_pair + badge_offset,
                    b_txt,
                    ha="center",
                    va="bottom",
                    fontsize=7.2,
                    fontweight="bold",
                    color=b_color,
                    bbox=dict(boxstyle="round,pad=0.18", facecolor=palette["card_bg"], edgecolor=palette["grid_light"], linewidth=0.6),
                    zorder=5,
                )

        if n_panels == 2:
            ax.set_title(panel["label"], loc="left", fontsize=9.2, fontweight="bold", color=palette["text_dark"], pad=6)
        ax.set_xticks(x_pos)
        ax.set_xticklabels([_wrap_label(lbl, width=14 if n_cats >= 4 else 18, max_lines=2) for lbl in labels], fontsize=7.6 if n_cats >= 6 else 8.1)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _, _fmt=eff_fmt, _m=m_name: _format_value(v, _fmt, _m)))
        if p_idx == 0:
            ax.legend(loc="upper left", frameon=True, facecolor="white", edgecolor=palette["grid_light"], fontsize=7.6, ncol=2)

    if n_panels == 2:
        fig.subplots_adjust(left=0.08, right=0.98, wspace=0.25)
        _apply_header_and_footer(fig, title, subtitle, footnote, palette, top_margin=0.77, bottom_margin=0.18)
    else:
        fig.subplots_adjust(left=0.10, right=0.98)
        _apply_header_and_footer(fig, title, subtitle, footnote, palette, top_margin=0.80, bottom_margin=0.18)
    return fig, figsize, layout_str, None


def _render_horizontal_bar(
    plotted_data: dict[str, Any],
    req: PlotChartRequest,
    title: str,
    subtitle: str,
    footnote: str,
    palette: dict[str, Any],
) -> tuple[Figure, tuple[float, float], str, Optional[str]]:
    points: list[dict[str, Any]] = plotted_data["series"][0]["points"]
    metric = str(plotted_data.get("metric", ""))
    n_rows = len(points)
    fig_h = min(8.6, max(4.0, 1.5 + 0.42 * n_rows))
    figsize = (8.0, fig_h)
    fig = Figure(figsize=figsize, dpi=_DPI, facecolor="white")
    ax = fig.add_subplot(1, 1, 1)
    _style_axis(ax, palette, grid_axis="x")

    vals = [float(p["y"]) for p in points]
    labels = [str(p["label"]) for p in points]
    y_pos = np.arange(n_rows, dtype=float)
    is_diverging = any(v < 0.0 for v in vals)

    if is_diverging:
        colors = [
            palette["neutral_gray"] if p["x"] == "other_grouped"
            else (palette["good_green"] if float(p["y"]) >= 0.0 else palette["bad_red"])
            for p in points
        ]
    else:
        colors = [
            palette["neutral_gray"] if p["x"] == "other_grouped" else palette["header_navy"]
            for p in points
        ]

    ax.barh(y_pos, vals, height=0.62, color=colors, edgecolor="white", linewidth=0.5, zorder=3)
    ax.invert_yaxis()
    ax.set_yticks(y_pos)
    ax.set_yticklabels([_wrap_label(lbl, width=26, max_lines=2) for lbl in labels], fontsize=8.0)

    min_v = min(vals)
    max_v = max(vals)
    if is_diverging:
        ax.axvline(0.0, color=palette["text_dark"], linewidth=0.9, zorder=2)
        neg_bound = min(min_v, 0.0)
        pos_bound = max(max_v, 0.0)
        span = max(pos_bound - neg_bound, 1.0)
        ax.set_xlim(neg_bound - span * 0.25, pos_bound + span * 0.25)
        gap = span * 0.02
    else:
        span = max(max_v, 1.0)
        ax.set_xlim(0.0, max_v + span * 0.24)
        gap = span * 0.02

    for i, v in enumerate(vals):
        txt = _format_value(v, req.value_format, metric, signed=is_diverging)
        if v < 0.0:
            ax.text(v - gap, y_pos[i], txt, ha="right", va="center", fontsize=7.6, color=palette["bad_red"], fontweight="bold")
        else:
            ax.text(v + gap, y_pos[i], txt, ha="left", va="center", fontsize=7.6, color=palette["good_green"] if is_diverging else palette["header_navy"], fontweight="bold")

    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: _format_value(v, req.value_format, metric)))
    fig.subplots_adjust(left=0.28, right=0.96)
    _apply_header_and_footer(fig, title, subtitle, footnote, palette, top_margin=0.80, bottom_margin=0.14)
    return fig, figsize, "1x1", None


def _render_stacked_bar(
    plotted_data: dict[str, Any],
    req: PlotChartRequest,
    title: str,
    subtitle: str,
    footnote: str,
    palette: dict[str, Any],
) -> tuple[Figure, tuple[float, float], str, Optional[str]]:
    figsize = (8.0, 4.6)
    fig = Figure(figsize=figsize, dpi=_DPI, facecolor="white")
    ax = fig.add_subplot(1, 1, 1)
    _style_axis(ax, palette, grid_axis="y")

    stack_mode = plotted_data.get("stack_mode", "percent_100")
    categories: list[str] = plotted_data["categories"]
    series_list: list[dict[str, Any]] = plotted_data["series"]
    totals: list[float] = plotted_data.get("totals") or []
    n_cats = len(categories)
    x_pos = np.arange(n_cats, dtype=float)
    bottoms = np.zeros(n_cats, dtype=float)

    thin_series_notes: dict[str, str] = {}
    for s_idx, s in enumerate(series_list):
        color = _series_color(s["name"], s_idx, palette)
        vals = np.array([float(p["y"]) for p in s["points"]], dtype=float)
        shares = [float(p["share_pct"]) for p in s["points"]]
        ax.bar(
            x_pos,
            vals,
            bottom=bottoms,
            width=0.60 if n_cats <= 6 else 0.66,
            color=color,
            edgecolor="white",
            linewidth=0.7,
            label=s["name"],
            zorder=3,
        )
        max_share = max(shares, default=0.0)
        if max_share < _STACKED_MIN_LABEL_PCT:
            avg_s = sum(shares) / len(shares) if shares else 0.0
            thin_series_notes[s["name"]] = f"{s['name']} (~{avg_s:.1f}%)"
        for i in range(n_cats):
            sh = shares[i]
            if sh >= _STACKED_MIN_LABEL_PCT:
                mid_y = bottoms[i] + vals[i] / 2.0
                lbl = f"{sh:.1f}%" if stack_mode == "percent_100" else _format_value(vals[i], req.value_format)
                ax.text(
                    x_pos[i],
                    mid_y,
                    lbl,
                    ha="center",
                    va="center",
                    fontsize=7.3,
                    fontweight="bold",
                    color="white",
                    zorder=5,
                )
        bottoms = bottoms + vals

    if stack_mode == "percent_100":
        ax.set_ylim(0.0, 108.0)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{int(round(v))}%"))
    else:
        max_tot = max(totals, default=1.0)
        ax.set_ylim(0.0, max_tot * 1.20)
        for i, tot in enumerate(totals):
            ax.text(x_pos[i], tot + max_tot * 0.02, _format_value(tot, req.value_format), ha="center", va="bottom", fontsize=7.6, fontweight="bold", color=palette["header_navy"])
        ax.yaxis.set_major_formatter(_thousands_fmt())

    ax.set_xticks(x_pos)
    ax.set_xticklabels([_wrap_label(c, width=14, max_lines=2) for c in categories], fontsize=8.0)

    handles, leg_labels = ax.get_legend_handles_labels()
    updated_labels = [thin_series_notes.get(lbl, lbl) for lbl in leg_labels]
    ax.legend(handles, updated_labels, loc="upper center", bbox_to_anchor=(0.5, 1.12), frameon=False, fontsize=7.8, ncol=min(4, max(1, len(updated_labels))))

    fig.subplots_adjust(left=0.10, right=0.98)
    _apply_header_and_footer(fig, title, subtitle, footnote, palette, top_margin=0.74, bottom_margin=0.18)
    return fig, figsize, "1x1", None


# ---------------------------------------------------------------------------
# Public Entry Point: plot_chart
# ---------------------------------------------------------------------------


def _default_run_id(site_id: str, period_a: Optional[dict[str, Any]], period_b: Optional[dict[str, Any]]) -> str:
    if isinstance(period_a, dict) and isinstance(period_b, dict):
        af = str(period_a.get("from", "")).replace("-", "")
        bt = str(period_b.get("to", "")).replace("-", "")
        if af and bt and _RUN_ID_RE.match(f"{site_id}_memo_{af}_{bt}"):
            return f"{site_id}_memo_{af}_{bt}"
    return f"{site_id}_memo"


def _error_result(
    call_id: str,
    params: dict[str, Any],
    error_msg: str,
    ledger: Optional[ToolLedger],
) -> ToolResult:
    return _finalize(
        ToolResult(
            status="error",
            call_id=call_id,
            tool="plot_chart",
            params=params,
            error=error_msg,
            definitions=[],
            caveats=get_standard_caveats(),
        ),
        ledger,
    )


def plot_chart(
    chart_type: ChartType,
    title: str,
    site_id: str = "thanhnien",
    source_call_id: Optional[str] = None,
    sql: Optional[str] = None,
    x_field: Optional[str] = None,
    y_fields: Optional[list[str]] = None,
    series_field: Optional[str] = None,
    split_date: Optional[str] = None,
    highlight_x: Optional[list[str]] = None,
    top_n: Optional[int] = None,
    value_format: ValueFormat = "auto",
    subtitle: Optional[str] = None,
    footnote: Optional[str] = None,
    run_id: Optional[str] = None,
    out_dir: str = "out",
    *,
    ledger: Optional[ToolLedger] = None,
    store_root: Optional[Union[Path, str]] = None,
    site_config_path: Optional[Union[Path, str]] = None,
    slide_spec_path: Optional[Union[Path, str]] = None,
) -> ToolResult:
    """Validate declarative spec, run Zero LLM Math gate, render 200 DPI PNG via OO API, and log plotted_data."""
    raw_params = sanitize_json_value(
        {
            "chart_type": chart_type,
            "title": title,
            "site_id": site_id,
            "source_call_id": source_call_id,
            "sql": sql,
            "x_field": x_field,
            "y_fields": y_fields,
            "series_field": series_field,
            "split_date": split_date,
            "highlight_x": highlight_x,
            "top_n": top_n,
            "value_format": value_format,
            "subtitle": subtitle,
            "footnote": footnote,
            "run_id": run_id,
            "out_dir": out_dir,
        }
    )

    try:
        req = PlotChartRequest(
            chart_type=chart_type,
            title=title,
            site_id=site_id,
            source_call_id=source_call_id,
            sql=sql,
            x_field=x_field,
            y_fields=y_fields,
            series_field=series_field,
            split_date=split_date,
            highlight_x=highlight_x,
            top_n=top_n,
            value_format=value_format,
            subtitle=subtitle,
            footnote=footnote,
            run_id=run_id,
            out_dir=out_dir,
        )
    except ValidationError as exc:
        call_id = ledger.next_call_id() if ledger is not None else "c-0001"
        msgs = "; ".join(err.get("msg", str(err)) for err in exc.errors())
        return _error_result(call_id, raw_params, f"Tham số plot_chart không hợp lệ: {msgs}", ledger)

    # Resolve source data BEFORE allocating plot_chart's call_id (so sql query gets earlier call_id)
    source_mode: str
    resolved_source_call_id: str
    source_tool: str
    source_data: Any

    if req.sql is not None:
        source_mode = "sql"
        q_res = query_data(
            req.site_id,
            req.sql,
            ledger=ledger,
            store_root=store_root,
        )
        if q_res.status != "ok":
            call_id = ledger.next_call_id() if ledger is not None else "c-0001"
            return _error_result(call_id, raw_params, f"Truy vấn SQL để vẽ biểu đồ thất bại: {q_res.error}", ledger)
        if q_res.truncated:
            call_id = ledger.next_call_id() if ledger is not None else "c-0001"
            return _error_result(
                call_id,
                raw_params,
                "Kết quả SQL bị cắt (truncated=True). Hãy thu hẹp khoảng ngày hoặc GROUP BY để đủ toàn bộ dữ liệu trước khi vẽ.",
                ledger,
            )
        resolved_source_call_id = q_res.call_id
        source_tool = "query_data"
        source_data = q_res.data
    else:
        source_mode = "ledger"
        assert req.source_call_id is not None
        if ledger is None:
            return _error_result(
                "c-0001",
                raw_params,
                "Không có ToolLedger để tra cứu source_call_id. Vui lòng truyền ledger hoặc dùng sql.",
                ledger,
            )
        entry = ledger.get_entry(req.source_call_id)
        if entry is None:
            call_id = ledger.next_call_id()
            return _error_result(
                call_id,
                raw_params,
                f"Không tìm thấy source_call_id='{req.source_call_id}' trong ToolLedger. Hãy chạy lại truy vấn hoặc truyền sql.",
                ledger,
            )
        if entry.status != "ok":
            call_id = ledger.next_call_id()
            return _error_result(
                call_id,
                raw_params,
                f"source_call_id='{req.source_call_id}' có trạng thái '{entry.status}', không thể dùng để vẽ.",
                ledger,
            )
        if entry.tool not in _CACHEABLE_TOOLS:
            call_id = ledger.next_call_id()
            return _error_result(
                call_id,
                raw_params,
                f"Tool '{entry.tool}' của source_call_id='{req.source_call_id}' không được hỗ trợ để vẽ (chỉ hỗ trợ query_data, compare_periods, decompose_change).",
                ledger,
            )
        if entry.tool == "query_data" and entry.truncated:
            call_id = ledger.next_call_id()
            return _error_result(
                call_id,
                raw_params,
                f"Kết quả của source_call_id='{req.source_call_id}' bị cắt (truncated=True). Hãy thu hẹp câu SQL và chạy lại trước khi vẽ.",
                ledger,
            )
        cached = ledger.get_data(req.source_call_id)
        if cached is None:
            call_id = ledger.next_call_id()
            return _error_result(
                call_id,
                raw_params,
                f"Dữ liệu của source_call_id='{req.source_call_id}' không còn trong bộ nhớ đệm (in-memory cache). Hãy gọi lại truy vấn hoặc truyền sql.",
                ledger,
            )
        resolved_source_call_id = req.source_call_id
        source_tool = entry.tool
        source_data = cached

    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    site_cfg = _load_site_cfg(req.site_id, site_config_path=site_config_path)
    site_display_name = site_cfg.metadata.site_display_name if site_cfg is not None else req.site_id

    try:
        if source_tool == "decompose_change":
            adapted = _adapt_decompose_change(source_data, req, site_cfg)
        elif source_tool == "compare_periods":
            adapted = _adapt_compare_periods(source_data, req, site_cfg)
        else:
            adapted = _adapt_query_data(source_data, req, site_cfg)
    except ValueError as exc:
        return _error_result(call_id, raw_params, str(exc), ledger)

    plotted_data = sanitize_json_value(adapted["plotted_data"])

    # Strip call_ids and internal tool/table names and localize raw box_ids from every boss-facing text
    clean_title = _replace_raw_box_ids(_strip_internal_refs(req.title), site_cfg)
    if len(clean_title) < 12 or len(clean_title.split()) < 3:
        return _error_result(
            call_id,
            raw_params,
            "title sau khi loại bỏ mã kỹ thuật/tên công cụ nội bộ quá ngắn (< 12 ký tự hoặc < 3 từ).",
            ledger,
        )
    clean_user_subtitle = _replace_raw_box_ids(_strip_internal_refs(req.subtitle), site_cfg)
    clean_user_footnote = _replace_raw_box_ids(_strip_internal_refs(req.footnote), site_cfg)

    # Zero LLM Math Gate BEFORE writing any PNG (lazy import avoids memo <-> toolkit cycle)
    from report_agent.memo.verify_numbers import verify_numbers

    check_ledger = ToolLedger(session_id="plot-chart-verify")
    if ledger is not None:
        check_ledger.entries = list(ledger.entries)
    check_ledger.record(
        ToolResult(
            status="ok",
            call_id=call_id,
            tool="plot_chart",
            params={},
            data={"plotted_data": plotted_data},
            row_count=adapted["row_count"],
        )
    )
    user_text_to_verify = "\n".join(
        part for part in (clean_title, clean_user_subtitle, clean_user_footnote) if part
    )
    verify_rep = verify_numbers(user_text_to_verify, check_ledger, strict=False)
    if not verify_rep["ok"]:
        bad_tokens = [item["token"] for item in verify_rep["unmatched"]]
        return _error_result(
            call_id,
            raw_params,
            (
                f"Vi phạm Zero LLM Math trên text biểu đồ — các con số chưa có trong ToolLedger/plotted_data: {bad_tokens}. "
                "Vui lòng gọi calc() trước hoặc chỉnh lại tiêu đề/chú thích (không ghi file PNG)."
            ),
            ledger,
        )

    final_subtitle = clean_user_subtitle or str(adapted["auto_subtitle"])
    if clean_user_footnote:
        final_footnote = clean_user_footnote
        for note in adapted["extra_footnote_parts"]:
            clean_note = note.strip().rstrip(".")
            if clean_note and clean_note not in final_footnote:
                final_footnote = f"{final_footnote.rstrip('.')} · {clean_note}."
    else:
        fn_parts = [f"Nguồn: Dữ liệu Box Rec {site_display_name}"]
        fn_parts.extend(n.strip().rstrip(".") for n in adapted["extra_footnote_parts"] if n and n.strip())
        final_footnote = " · ".join(fn_parts) + "."
    final_footnote = _replace_raw_box_ids(_strip_internal_refs(final_footnote), site_cfg)
    final_subtitle = _replace_raw_box_ids(_strip_internal_refs(final_subtitle), site_cfg)

    # Render PNG using thread-safe OO API (Figure + FigureCanvasAgg inside rc_context)
    palette = load_chart_palette(slide_spec_path=slide_spec_path)
    resolved_run_id = req.run_id or _default_run_id(req.site_id, adapted.get("period_a"), adapted.get("period_b"))
    chart_id = f"{call_id.replace('-', '')}_{req.chart_type}"
    relative_path = f"charts/{chart_id}.png"
    chart_path = Path(req.out_dir) / resolved_run_id / "charts" / f"{chart_id}.png"
    chart_path.parent.mkdir(parents=True, exist_ok=True)

    renderer_map = {
        "line_trend": _render_line_trend,
        "waterfall_contrib": _render_waterfall_contrib,
        "grouped_bar": _render_grouped_bar,
        "horizontal_bar": _render_horizontal_bar,
        "stacked_bar": _render_stacked_bar,
    }
    with matplotlib.rc_context(_build_rc_params(palette)):
        if req.chart_type == "grouped_bar":
            fig, figsize, layout_str, split_marker = _render_grouped_bar(
                plotted_data,
                req,
                clean_title,
                final_subtitle,
                final_footnote,
                palette,
                site_cfg=site_cfg,
            )
        else:
            fig, figsize, layout_str, split_marker = renderer_map[req.chart_type](
                plotted_data,
                req,
                clean_title,
                final_subtitle,
                final_footnote,
                palette,
            )
        canvas = FigureCanvasAgg(fig)
        canvas.draw()
        fig.savefig(
            chart_path,
            dpi=_DPI,
            facecolor="white",
            bbox_inches="tight",
            pad_inches=0.18,
        )

    # Read actual pixel dimensions and close file handle immediately on Windows
    with Image.open(chart_path) as im:
        w_px, h_px = im.size

    render_spec = (
        f"figsize={figsize[0]:.1f}x{figsize[1]:.1f}in @ {_DPI}dpi, "
        f"actual={w_px}x{h_px}px ({_FONT_FAMILY})"
    )
    markdown_embed = f"![{clean_title}]({relative_path})"

    data_out: dict[str, Any] = {
        "chart_id": chart_id,
        "chart_type": req.chart_type,
        "site_id": req.site_id,
        "run_id": resolved_run_id,
        "chart_path": chart_path.resolve().as_posix(),
        "relative_path": relative_path,
        "markdown_embed": markdown_embed,
        "title": clean_title,
        "subtitle": final_subtitle,
        "footnote": final_footnote,
        "source_mode": source_mode,
        "source_call_id": resolved_source_call_id,
        "render_spec": render_spec,
        "layout": layout_str,
        "plotted_data": plotted_data,
    }
    if split_marker is not None:
        data_out["split_marker"] = split_marker

    return _finalize(
        ToolResult(
            status="ok",
            call_id=call_id,
            tool="plot_chart",
            params=raw_params,
            data=sanitize_json_value(data_out),
            definitions=[
                "Mọi giá trị hiển thị trên biểu đồ đều được ghi vào plotted_data và ToolLedger.",
                "Chuẩn hóa dấu phẩy phân cách hàng nghìn cho số lượng; 2 chữ số thập phân cho % và pp.",
            ],
            caveats=get_standard_caveats(),
            row_count=int(adapted["row_count"]),
            truncated=False,
        ),
        ledger,
    )
