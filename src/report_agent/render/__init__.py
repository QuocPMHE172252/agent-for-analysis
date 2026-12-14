"""Rendering, claim formatting, template generation, slide building, and audit export package."""

from report_agent.render.audit_exporter import AuditExportResult, export_audit_bundle
from report_agent.render.claim_renderer import (
    DEFAULT_EMPTY_PERIOD_NOTES,
    SUPPORTED_CLAIM_TYPES,
    RenderedDraft,
    load_period_notes,
    render_slide_draft,
)
from report_agent.render.docx_builder import build_docx_report
from report_agent.render.slide_builder import (
    build_presentation,
    estimate_row_lines,
    estimate_table_height_in,
    resolve_kpi_cell_color,
)
from report_agent.render.template_generator import ensure_template, generate_template

__all__ = [
    "AuditExportResult",
    "DEFAULT_EMPTY_PERIOD_NOTES",
    "RenderedDraft",
    "SUPPORTED_CLAIM_TYPES",
    "build_docx_report",
    "build_presentation",
    "ensure_template",
    "estimate_row_lines",
    "estimate_table_height_in",
    "export_audit_bundle",
    "generate_template",
    "load_period_notes",
    "render_slide_draft",
    "resolve_kpi_cell_color",
]
