"""Deterministic analytics engine package."""

from report_agent.analytics.engine import (
    classify_box,
    compute_alg_comparison,
    compute_box_kpi_rows,
    compute_detail_overview,
    compute_internal_share,
    compute_traffic_summary,
    extract_user_click_audit,
    run_analytics_part1,
    verify_partition_and_reconcile,
)

__all__ = [
    "classify_box",
    "compute_alg_comparison",
    "compute_box_kpi_rows",
    "compute_detail_overview",
    "compute_internal_share",
    "compute_traffic_summary",
    "extract_user_click_audit",
    "run_analytics_part1",
    "verify_partition_and_reconcile",
]
