"""Pydantic v2 contracts and strict JSON serialization utilities for the report pipeline."""

from __future__ import annotations

import json
import math
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Optional

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator


def _normalize_for_strict_json(value: Any) -> Any:
    """Recursively convert values to strict JSON-safe Python primitives."""
    if isinstance(value, BaseModel):
        return _normalize_for_strict_json(value.model_dump(mode="python"))
    if isinstance(value, dict):
        return {str(k): _normalize_for_strict_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_for_strict_json(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.generic):
        raise TypeError(f"NumPy scalar not allowed in strict JSON output: {type(value).__name__}")
    if isinstance(value, np.ndarray):
        raise TypeError("NumPy ndarray not allowed in strict JSON output")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise ValueError(f"Non-finite float not allowed in strict JSON output: {value}")
    return value


def to_strict_json(obj: Any) -> str:
    """Serialize any model or structure with allow_nan=False and sorted keys."""
    normalized = _normalize_for_strict_json(obj)
    return json.dumps(normalized, allow_nan=False, sort_keys=True, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Period Models
# ---------------------------------------------------------------------------


class DateCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    web_min: date
    web_max: date
    box_min: date
    box_max: date
    common_dates: list[date]


class PeriodLabels(BaseModel):
    model_config = ConfigDict(extra="forbid")

    w1_label: str
    w2_label: str
    full_label: str
    slug: str


class PeriodWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: date
    end_date: date
    w1_start: date
    w1_end: date
    w2_start: date
    w2_end: date
    labels: PeriodLabels


# ---------------------------------------------------------------------------
# Site & Registry Configuration Models (knowledge/sites/<site>.yaml)
# ---------------------------------------------------------------------------


class SiteMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: str
    site_display_name: str
    layout_version: str
    valid_from: str
    valid_to: Optional[str] = None
    domain_values: list[str] = Field(default_factory=list)
    detail_prefix_label: Optional[str] = None


def _validate_anchored_regex(pattern: str, context: str) -> None:
    if not (pattern.startswith("^") and pattern.endswith("$")):
        raise ValueError(f"Regex pattern in {context} must be anchored with ^...$: {pattern!r}")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid regex in {context}: {pattern!r} ({exc})") from exc


class BoxRegistryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    box_id: str
    display_name: str
    short_name: Optional[str] = None
    pc_patterns: list[str]
    mob_patterns: list[str]
    role: Optional[str] = None
    source_type: Literal["alg", "btv", "stream", "editorial_event", "category_strip"]
    group: Literal["rec", "other_detail"]
    table_bucket: str
    chart3_group: str
    exit_semantics: Literal["normal", "terminal", "retention_proxy"] = "normal"
    allow_partial_days: bool = False
    display_order_pc: int
    display_order_mob: int

    @model_validator(mode="after")
    def _check_patterns(self) -> "BoxRegistryEntry":
        if self.table_bucket != self.box_id:
            raise ValueError(
                f"BoxRegistryEntry '{self.box_id}': table_bucket ({self.table_bucket!r}) "
                f"bắt buộc phải khớp box_id ({self.box_id!r})."
            )
        for pat in self.pc_patterns:
            _validate_anchored_regex(pat, f"box {self.box_id} pc_patterns")
        for pat in self.mob_patterns:
            _validate_anchored_regex(pat, f"box {self.box_id} mob_patterns")
        return self


class CrossDeviceRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table_bucket: Literal["cross_device_known"] = "cross_device_known"
    chart3_group: str
    pc_patterns: list[str]
    mob_patterns: list[str]

    @model_validator(mode="after")
    def _check_patterns(self) -> "CrossDeviceRule":
        for pat in self.pc_patterns:
            _validate_anchored_regex(pat, "cross_device_known pc_patterns")
        for pat in self.mob_patterns:
            _validate_anchored_regex(pat, "cross_device_known mob_patterns")
        return self


class SpecialUnmappedRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pattern: str
    table_bucket: Literal["unmapped_detail"] = "unmapped_detail"
    chart3_group: str
    note: str = ""

    @model_validator(mode="after")
    def _check_pattern(self) -> "SpecialUnmappedRule":
        _validate_anchored_regex(self.pattern, "special_unmapped_detail")
        return self


_REQUIRED_CHART3_LABEL_KEYS: frozenset[str] = frozenset(
    {"home", "detail_rec", "category", "detail_aux", "other_site"}
)


class Chart3PrefixRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    home_pattern: str
    category_pattern: str
    detail_pattern: str
    detail_aux_fallback_pattern: str
    labels: dict[str, str]

    @model_validator(mode="after")
    def _check_patterns(self) -> "Chart3PrefixRules":
        for field_name in (
            "home_pattern",
            "category_pattern",
            "detail_pattern",
            "detail_aux_fallback_pattern",
        ):
            _validate_anchored_regex(getattr(self, field_name), f"chart3_prefixes.{field_name}")
        missing_keys = sorted(_REQUIRED_CHART3_LABEL_KEYS - set(self.labels.keys()))
        if missing_keys:
            raise ValueError(f"chart3_prefixes.labels thiếu các khóa bắt buộc: {missing_keys}")
        empty_keys = sorted(k for k in _REQUIRED_CHART3_LABEL_KEYS if not str(self.labels[k]).strip())
        if empty_keys:
            raise ValueError(f"chart3_prefixes.labels có giá trị rỗng ở khóa: {empty_keys}")
        return self


class RegistryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cross_device_policy: Literal["separate", "merge"] = "separate"
    cross_device_table_min_view_share_pct: float = 0.5
    boxes: list[BoxRegistryEntry]
    cross_device_known: CrossDeviceRule
    special_unmapped_detail: list[SpecialUnmappedRule] = Field(default_factory=list)
    chart3_prefixes: Chart3PrefixRules


class UiTierPc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: int
    zone: str
    description: str
    boxes: list[str]
    format_summary: str


class UiAdBand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    banner_count: int
    between_tiers: list[int]
    description: str
    protected_by_revenue_constraint: bool = True


class UiFunnelPair(BaseModel):
    model_config = ConfigDict(extra="forbid")

    upstream_box: str
    downstream_box: str
    expect_monotone: bool = True
    separated_by_ad_band: bool = False
    description: str = ""


class UiLayoutPc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["verified", "unknown"] = "unknown"
    source_doc: Optional[str] = None
    tiers: list[UiTierPc] = Field(default_factory=list)
    ad_band: Optional[UiAdBand] = None
    funnel_pairs: list[UiFunnelPair] = Field(default_factory=list)
    conditional_notes: list[str] = Field(default_factory=list)
    allow_layout_claims: bool = True
    allow_funnel_claims: bool = True
    allow_ad_band_claims: bool = True
    notes: str = ""

    @model_validator(mode="after")
    def _lock_unknown_flags(self) -> "UiLayoutPc":
        if self.status == "unknown":
            self.allow_layout_claims = False
            self.allow_funnel_claims = False
            self.allow_ad_band_claims = False
        return self


class UiLayoutMob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["unknown", "verified"] = "unknown"
    allow_layout_claims: bool = False
    allow_funnel_claims: bool = False
    allow_ad_band_claims: bool = False
    notes: str = ""

    @model_validator(mode="after")
    def _lock_unknown_flags(self) -> "UiLayoutMob":
        if self.status == "unknown":
            self.allow_layout_claims = False
            self.allow_funnel_claims = False
            self.allow_ad_band_claims = False
        return self


class UiLayoutConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pc: UiLayoutPc
    mob: UiLayoutMob


class MinVolumeThreshold(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_click_per_day: int
    min_click_w1: int
    caution_click_per_day: int


class QualityGateLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unmapped_view_fail: float
    unmapped_view_warn: float
    unmapped_click_fail: float
    cross_device_view_warn: float
    cross_device_click_warn: float
    other_site_click_warn: float
    others_user_share_warn_pct: float
    others_duration_warn_sec: float
    nan_click_view_fail: int
    nan_click_low_ctr_view_fail: int
    nan_click_low_ctr_patterns: list[str] = Field(default_factory=list)
    last_day_drop_warn: float
    row_inequality_tolerance_pct: float = 0.0

    @model_validator(mode="after")
    def _check_patterns(self) -> "QualityGateLimits":
        for pat in self.nan_click_low_ctr_patterns:
            _validate_anchored_regex(pat, "quality_gate_limits.nan_click_low_ctr_patterns")
        return self


class ThresholdsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ctr_good: float
    ctp_good: float
    near_threshold_margin_pct: float
    min_clicks_for_depth: int
    exposure_matched_max_diff_pct: float
    baseline_flat_threshold_pct: float
    growth_ratio_min_abs_pv_wow_pct: float
    mover_min_abs_contrib_pp: float
    waste_view_min_share_pct: float
    waste_view_max_efficiency: float
    material_wow_pct: float
    min_volume_for_wow: dict[str, MinVolumeThreshold]
    quality_gate_limits: QualityGateLimits


class RatingOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")

    box_id: str
    device: Literal["pc", "mob"]
    verdict_label: str
    applies_when: dict[str, Any]
    reason: str


class LeverRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lever_id: str
    finding_types: list[str]
    device_scope: Literal["pc", "mob", "both"]
    box_ids: list[str] = Field(default_factory=list)
    mover_directions: list[Literal["positive", "negative"]] = Field(default_factory=list)
    title: str
    action: str
    constraints: list[str] = Field(default_factory=list)
    evidence_tag: Literal["[DATA]", "[GIẢ THUYẾT LAYOUT]"]


class ForbiddenClaimPattern(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    pattern: str
    scope: str
    reason: str

    @model_validator(mode="after")
    def _check_compile(self) -> "ForbiddenClaimPattern":
        try:
            re.compile(self.pattern)
        except re.error as exc:
            raise ValueError(f"Invalid forbidden_claim_pattern {self.id}: {exc}") from exc
        return self


class SiteConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata: SiteMetadata
    devices: dict[str, str]
    registry: RegistryConfig
    ui_layout: UiLayoutConfig
    thresholds: ThresholdsConfig
    rating_overrides: list[RatingOverride] = Field(default_factory=list)
    lever_rules: list[LeverRule] = Field(default_factory=list)
    forbidden_claim_patterns: list[ForbiddenClaimPattern] = Field(default_factory=list)
    qa_whitelist_patterns: list[str] = Field(default_factory=list)
    footnotes: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_qa_whitelist_patterns(self) -> "SiteConfig":
        for pat in self.qa_whitelist_patterns:
            try:
                re.compile(pat)
            except re.error as exc:
                raise ValueError(f"Invalid qa_whitelist_patterns regex {pat!r}: {exc}") from exc
        return self


_SIMPLE_PREFIX_RE = re.compile(r"^\^([A-Za-z0-9_-]+)\.\*\$$")


def derive_detail_prefix_label(site_config: SiteConfig) -> str:
    """Derive a human-readable detail box prefix label from metadata or chart3_prefixes.detail_pattern."""
    explicit = site_config.metadata.detail_prefix_label
    if explicit and explicit.strip():
        return explicit.strip()
    detail_pat = site_config.registry.chart3_prefixes.detail_pattern
    m = _SIMPLE_PREFIX_RE.match(detail_pat)
    if m:
        return f"{m.group(1)}*"
    return detail_pat


# ---------------------------------------------------------------------------
# Slide Spec Models (knowledge/slide_spec.yaml)
# ---------------------------------------------------------------------------


class TextBoxSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    left_in: float
    top_in: float
    width_in: float
    height_in: float
    font_pt: float
    bold: bool = False
    color_hex: str = "#1F2937"
    align: Literal["left", "center", "right"] = "left"
    max_bullets: int
    max_chars: int


class TableColumnSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    header: str
    width_in: float
    align: Literal["left", "center", "right"] = "right"


class TableSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    left_in: float
    top_in: float
    width_in: float
    height_in: float
    font_pt: float
    header_font_pt: float
    max_rows: int
    cell_padding_in: float = 0.08
    min_summary_buffer_in: float = 0.25
    columns: list[TableColumnSpec]


class ChartSlotSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    chart_id: str
    left_in: float
    top_in: float
    width_in: float
    height_in: float


class SlideSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slide_number: int
    id: str
    title_template: str
    layout_type: str
    text_boxes: list[TextBoxSpec] = Field(default_factory=list)
    charts: list[ChartSlotSpec] = Field(default_factory=list)
    tables: list[TableSpec] = Field(default_factory=list)


class PaletteSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    header_navy: str
    accent_orange: str
    text_dark: str
    text_muted: str
    good_green: str
    bad_red: str
    neutral_gray: str
    card_bg: str
    border_light: str


class BudgetFormulaSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width_factor: float = 0.56
    vi_diacritic_factor: float = 1.15
    line_height_factor: float = 1.35


class DeckSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slide_width_in: float
    slide_height_in: float
    font_family: str
    dpi: int = 200
    palette: PaletteSpec
    budget_formula: BudgetFormulaSpec
    slides: list[SlideSpec]

    @model_validator(mode="after")
    def _validate_deck(self) -> "DeckSpec":
        if len(self.slides) != 14:
            raise ValueError(f"Expected exactly 14 slides in slide_spec.yaml, got {len(self.slides)}")
        numbers = [s.slide_number for s in self.slides]
        if numbers != list(range(1, 15)):
            raise ValueError(f"Slide numbers must be 1..14 in order, got {numbers}")

        tol = 1e-6
        for slide in self.slides:
            for tb in slide.text_boxes:
                if tb.left_in < 0 or tb.top_in < 0:
                    raise ValueError(f"Slide {slide.slide_number} textbox {tb.name} has negative origin")
                if tb.left_in + tb.width_in > self.slide_width_in + tol:
                    raise ValueError(
                        f"Slide {slide.slide_number} textbox {tb.name} exceeds slide width"
                    )
                if tb.top_in + tb.height_in > self.slide_height_in + tol:
                    raise ValueError(
                        f"Slide {slide.slide_number} textbox {tb.name} exceeds slide height"
                    )
            for ch in slide.charts:
                if ch.left_in + ch.width_in > self.slide_width_in + tol:
                    raise ValueError(f"Slide {slide.slide_number} chart {ch.name} exceeds slide width")
                if ch.top_in + ch.height_in > self.slide_height_in + tol:
                    raise ValueError(
                        f"Slide {slide.slide_number} chart {ch.name} exceeds slide height"
                    )
            for tbl in slide.tables:
                if tbl.left_in + tbl.width_in > self.slide_width_in + tol:
                    raise ValueError(f"Slide {slide.slide_number} table {tbl.name} exceeds slide width")
                if tbl.top_in + tbl.height_in > self.slide_height_in + tol:
                    raise ValueError(
                        f"Slide {slide.slide_number} table {tbl.name} exceeds slide height"
                    )
                col_sum = sum(c.width_in for c in tbl.columns)
                if abs(col_sum - tbl.width_in) > 0.05:
                    raise ValueError(
                        f"Slide {slide.slide_number} table {tbl.name} column widths ({col_sum:.2f}) "
                        f"must match table width ({tbl.width_in:.2f})"
                    )
        return self


# ---------------------------------------------------------------------------
# Data Quality & Source Audit Models
# ---------------------------------------------------------------------------


class SourceFileInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: Literal["web", "box"]
    path: str
    filename: str
    sha256: str
    row_count: int
    mtime_iso: str
    overwritten_rows: int = 0


class QualityIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate: int
    severity: Literal["WARN", "FAIL"]
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class BoxNanStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    box_name: str
    device: str
    total_rows: int
    nan_click_rows: int
    nan_click_rate_pct: float
    max_view_when_nan_click: float


class BucketSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    bucket: str
    rows: int
    total_view: float
    total_click: float
    view_share_detail_pct: Optional[float] = None
    click_share_detail_pct: Optional[float] = None
    click_share_site_pct: Optional[float] = None
    box_names: list[str] = Field(default_factory=list)


class DataQualityReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: str
    passed: bool
    verify_strict: bool = False
    raw_web_rows: int
    raw_box_rows: int
    filtered_web_rows: int
    filtered_box_rows: int
    web_others_rows: int
    unique_box_names: int
    date_coverage: DateCoverage
    selected_period: Optional[PeriodWindow] = None
    source_files: list[SourceFileInfo] = Field(default_factory=list)
    issues: list[QualityIssue] = Field(default_factory=list)
    nan_click_stats: list[BoxNanStats] = Field(default_factory=list)
    bucket_summaries: list[BucketSummary] = Field(default_factory=list)
    isolated_rows: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Downstream Analytics, Claims, QA & Manifest Contracts (Days 2-6)
# ---------------------------------------------------------------------------


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact_id: str
    metric: str
    device: str
    box_id: Optional[str] = None
    period: Literal["full", "w1", "w2", "wow"]
    value: Optional[float] = None
    formatted: str
    abs_formatted: Optional[str] = None
    signed_formatted: Optional[str] = None
    direction: Optional[Literal["up", "down", "flat"]] = None
    eligible: bool = True
    robust: Optional[bool] = None
    entity: str = "site"
    weekday_vi: Optional[str] = None
    evidence_level: Literal["data", "layout_hypothesis", "unverified"] = "data"
    caution_volume: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def raw_value(self) -> Optional[float]:
        return self.value

    @property
    def formatted_value(self) -> str:
        return self.formatted


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding_id: str
    finding_type: str
    device: str
    box_id: Optional[str] = None
    category: Literal["traffic_baseline", "structural", "mover", "outlier", "quality"]
    salience: float
    fact_ids: list[str]
    robust: Optional[bool] = None
    lever_id: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TrafficSummaryRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    pv_per_day_w1: float
    pv_per_day_w2: float
    pv_per_day_full: float
    pv_wow_pct: Optional[float] = None
    user_per_day_w1: float
    user_per_day_w2: float
    user_per_day_full: float
    user_wow_pct: Optional[float] = None
    duration_w1_sec: float
    duration_w2_sec: float
    duration_full_sec: float
    duration_wow_pct: Optional[float] = None


class DetailOverviewRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    view_per_day_w1: float
    view_per_day_w2: float
    view_per_day_full: float
    view_wow_pct: Optional[float] = None
    click_per_day_w1: float
    click_per_day_w2: float
    click_per_day_full: float
    click_wow_pct: Optional[float] = None
    ctr_w1_pct: Optional[float] = None
    ctr_w2_pct: Optional[float] = None
    ctr_full_pct: Optional[float] = None
    ctr_wow_pct: Optional[float] = None
    click_per_site_pv_w1_pct: Optional[float] = None
    click_per_site_pv_w2_pct: Optional[float] = None
    click_per_site_pv_full_pct: Optional[float] = None


class InternalShareRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    chart3_group: str
    total_click_14d: float
    click_per_day: float
    click_share_pct: Optional[float] = None
    cols4_total_click_14d: float


class AlgComparisonRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    group_key: Literal["alg", "non_alg"]
    group_label: str
    click_w1: float
    click_w2: float
    click_per_day_w1: float
    click_per_day_w2: float
    click_wow_pct: Optional[float] = None
    ctr_w1_pct: Optional[float] = None
    ctr_w2_pct: Optional[float] = None
    ctr_wow_pct: Optional[float] = None
    ctp_w1_pct: Optional[float] = None
    ctp_w2_pct: Optional[float] = None
    ctp_wow_pct: Optional[float] = None
    click_w1_legacy: float
    click_w2_legacy: float
    click_wow_pct_legacy: Optional[float] = None
    ctp_w1_pct_legacy: Optional[float] = None
    ctp_w2_pct_legacy: Optional[float] = None
    ctp_wow_pct_legacy: Optional[float] = None


class UserClickAuditRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    web_user_click_total_14d: Optional[float] = None
    web_user_click_per_day: Optional[float] = None
    box_user_click_any_rec_total_14d: Optional[float] = None
    box_user_click_any_rec_per_day: Optional[float] = None
    daily_records: list[dict[str, Any]] = Field(default_factory=list)


class BoxKpiRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    box_id: str
    display_name: str
    table_bucket: str
    view_per_day: float
    view_share_pct: float
    user_box_days_view_per_day: float
    click_per_day: float
    click_wow_pct: Optional[float] = None
    ctr_pct: Optional[float] = None
    ctp_pct: Optional[float] = None
    ctp_wow_pct: Optional[float] = None
    exit_view_pct: Optional[float] = None
    exit_view_pct_legacy: Optional[float] = None
    click_depth: Optional[float] = None
    click_depth_legacy: Optional[float] = None
    tier: Literal["Đạt ngưỡng", "Chưa đạt ngưỡng", "Ngoài bảng chính"]
    verdict: str
    sub_label: Optional[str] = None
    margin_to_threshold_pct: Optional[float] = None
    near_threshold: bool = False
    eligible_for_wow: bool = True
    robust: Optional[bool] = None
    contrib_pp: float = 0.0
    efficiency_ratio: Optional[float] = None
    days_present: int = 14
    click_share_pct: float = 0.0
    total_view_14d: float = 0.0
    total_click_14d: float = 0.0
    click_w1: float = 0.0
    click_w2: float = 0.0
    show_in_kpi_table: bool = True
    is_caution_volume: bool = False


class BoxRobustnessRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    box_id: str
    click_w1: float
    click_w2: float
    click_wow_pct: Optional[float] = None
    days_up: int
    days_down: int
    days_flat: int
    leave_one_pair_out_wow_pct: Optional[float] = None
    dominant_weekday_vi: str
    dominant_w1_date: str
    dominant_w2_date: str
    dominant_day_label: str
    dominant_click_diff: float
    robust: bool


class BoxOutlierRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    box_id: str
    display_name: str
    date: str
    week_index: Literal[1, 2]
    weekday_vi: str
    click_value: float
    other_week_same_weekday_click: float
    week_share_pct: float
    rel_diff_pct: float
    abs_diff_clicks: float
    box_weekday_outlier: bool = True


class BtvVsAlgRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    btv_box_id: str
    alg_box_id: str
    btv_ctr_pct: Optional[float] = None
    alg_ctr_pct: Optional[float] = None
    ctr_ratio: Optional[float] = None
    btv_ctp_pct: Optional[float] = None
    alg_ctp_pct: Optional[float] = None
    ctp_ratio: Optional[float] = None
    btv_uv_per_day: float
    alg_uv_per_day: float
    uv_diff_pct: Optional[float] = None
    exposure_matched: bool
    btv_view_share_pct: float
    alg_view_share_pct: float


class FunnelRetentionRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: Literal["pc"] = "pc"
    upstream_box_id: str
    downstream_box_id: str
    upstream_uv_per_day: float
    downstream_uv_per_day: float
    upstream_view_share_pct: float
    funnel_drop_pct: Optional[float] = None
    retention_pct: Optional[float] = None
    non_monotone: bool = False
    separated_by_ad_band: bool = False


class MoverGroupEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    box_id: str
    display_name: str
    contrib_pp: float
    click_wow_pct: Optional[float] = None
    robust: bool
    salience: float
    eligible_for_wow: bool
    caution_volume: bool = False
    group: Literal["positive", "negative", "stable"]


class DeviceMoversSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str
    positive_movers: list[MoverGroupEntry] = Field(default_factory=list)
    negative_movers: list[MoverGroupEntry] = Field(default_factory=list)
    stable: list[MoverGroupEntry] = Field(default_factory=list)
    positive_empty: bool = False
    negative_empty: bool = False
    cross_device_contrib_pp: float = 0.0
    unmapped_contrib_pp: float = 0.0
    total_contrib_pp: float = 0.0


class MetricsBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: str
    period: PeriodWindow
    baseline_state: dict[str, Literal["flat", "up", "down"]]
    kpi_rows: list[BoxKpiRow] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    reconciliation: dict[str, Any] = Field(default_factory=dict)
    applied_overrides: list[dict[str, Any]] = Field(default_factory=list)
    traffic_summary: list[TrafficSummaryRow] = Field(default_factory=list)
    detail_overview: list[DetailOverviewRow] = Field(default_factory=list)
    internal_share: list[InternalShareRow] = Field(default_factory=list)
    alg_comparison: list[AlgComparisonRow] = Field(default_factory=list)
    user_click_audit: list[UserClickAuditRow] = Field(default_factory=list)
    robustness: list[BoxRobustnessRow] = Field(default_factory=list)
    outliers: list[BoxOutlierRow] = Field(default_factory=list)
    btv_vs_alg: list[BtvVsAlgRow] = Field(default_factory=list)
    funnel_retention: list[FunnelRetentionRow] = Field(default_factory=list)
    movers: dict[str, DeviceMoversSummary] = Field(default_factory=dict)
    growth_ratio: dict[str, Optional[float]] = Field(default_factory=dict)
    top_findings: list[Finding] = Field(default_factory=list)


class StructuredClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_type: str
    fact_ids: list[str]
    hedge_level: Literal["firm", "cautious"] = "firm"
    lever_id: Optional[str] = None


class StructuredSlideDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slide_id: str
    section_key: str
    claims: list[StructuredClaim] = Field(default_factory=list)
    free_commentary: Optional[str] = None


class QaIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate: str
    slide_id: str
    message: str
    fact_ids: list[str] = Field(default_factory=list)


class QaResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    issues: list[QaIssue] = Field(default_factory=list)


class RunManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_timestamp_iso: str
    site_id: str
    dataset_tag: Literal["REAL", "SYNTHETIC"] = "REAL"
    period: PeriodWindow
    source_files: list[SourceFileInfo]
    config_hashes: dict[str, str]
    narrative_source: Literal["gemini", "fallback", "charts_only"]
    model_id: Optional[str] = None
    applied_overrides: list[dict[str, Any]] = Field(default_factory=list)
    bucket_totals: list[BucketSummary] = Field(default_factory=list)
    nm_fact_count: int = 0
    quality_warnings: list[QualityIssue] = Field(default_factory=list)
    audit_dir: str
    llm_sections_succeeded: int = 0
    llm_sections_total: int = 0
    fallback_sections: list[str] = Field(default_factory=list)
    token_usage: dict[str, int] = Field(default_factory=dict)
    qa_summary: dict[str, Any] = Field(default_factory=dict)


from report_agent.store.transform_schemas import AggregateSpec, ComputedColumnRule, RawTransformSpec, TableSourceSpec, TableTransformSpec  # noqa: E402, F401

