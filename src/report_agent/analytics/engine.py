"""Deterministic Analytics Engine (Part 1: Partitioning, KPI Tables, and 2-Tier Classification)."""

from __future__ import annotations

import math
from datetime import timedelta
from typing import Any, Literal, Optional

import pandas as pd

from report_agent.data.base import LoadedDataset
from report_agent.data.local_provider import BoxRegistryClassifier, build_detail_mask
from report_agent.formatting import (
    compute_direction,
    format_abs_pct,
    format_abs_pp,
    format_decimal,
    format_duration_sec,
    format_int,
    format_pct,
    format_ratio_x,
    format_signed_pct,
    format_signed_pp,
    pct_change,
    round_half_even,
    safe_div,
    to_py_float,
    to_py_int,
)
from report_agent.period import WEEKDAY_NAMES_VI
from report_agent.schemas import (
    AlgComparisonRow,
    BoxKpiRow,
    BoxOutlierRow,
    BoxRobustnessRow,
    BtvVsAlgRow,
    DetailOverviewRow,
    DeviceMoversSummary,
    Fact,
    Finding,
    FunnelRetentionRow,
    InternalShareRow,
    MetricsBundle,
    MoverGroupEntry,
    PeriodWindow,
    RatingOverride,
    SiteConfig,
    TrafficSummaryRow,
    UserClickAuditRow,
    derive_detail_prefix_label,
)

_DEVICES: tuple[str, ...] = ("pc", "mob")
_ALLOWED_OVERRIDE_KEYS: set[str] = {
    "tier",
    "min_ctr_pct",
    "max_ctr_pct",
    "min_ctp_pct",
    "max_ctp_pct",
    "near_threshold",
}
_NON_DETAIL_BUCKETS: set[str] = {"non_detail_home", "non_detail_category", "non_detail_other"}


def _col_sum(df: pd.DataFrame, col: str) -> float:
    if df.empty or col not in df.columns:
        return 0.0
    val = df[col].sum()
    return float(to_py_float(val, allow_none=False) or 0.0)


def _col_mean(df: pd.DataFrame, col: str) -> Optional[float]:
    if df.empty or col not in df.columns:
        return None
    series = df[col].dropna()
    if series.empty:
        return None
    val = series.mean()
    return to_py_float(val, allow_none=False)


def _detail_df(
    box_df: pd.DataFrame,
    site_config: Optional[SiteConfig] = None,
    device: Optional[str] = None,
) -> pd.DataFrame:
    if site_config is not None:
        mask = build_detail_mask(box_df, site_config)
    elif "table_bucket" in box_df.columns:
        mask = ~box_df["table_bucket"].isin(_NON_DETAIL_BUCKETS)
    else:
        mask = box_df["Box Name"].astype(str).str.startswith("tn_detail_", na=False)
    if device is not None:
        mask = mask & (box_df["Type"] == device)
    return box_df.loc[mask]


# ---------------------------------------------------------------------------
# 1. Partition Integrity & Independent Two-Path Reconciliation
# ---------------------------------------------------------------------------


def verify_partition_and_reconcile(
    box_df: pd.DataFrame,
    site_config: SiteConfig,
) -> dict[str, Any]:
    """Verify 1-to-1 registry partitioning and reconcile Detail KPI totals with Chart 3."""
    classifier = BoxRegistryClassifier(site_config)
    partitioned = classifier.partition_dataframe(box_df)

    if "table_bucket" in box_df.columns and not (box_df["table_bucket"] == partitioned["table_bucket"]).all():
        raise ValueError("Cột table_bucket hiện có không khớp với kết quả phân hoạch từ Single Box Registry.")
    if "chart3_group" in box_df.columns and not (box_df["chart3_group"] == partitioned["chart3_group"]).all():
        raise ValueError("Cột chart3_group hiện có không khớp với kết quả phân hoạch từ Single Box Registry.")

    main_buckets = {b.table_bucket for b in site_config.registry.boxes}
    rec_buckets = {b.table_bucket for b in site_config.registry.boxes if b.group == "rec"}
    aux_buckets = {b.table_bucket for b in site_config.registry.boxes if b.group == "other_detail"}
    allowed_detail_buckets = main_buckets | {"cross_device_known", "unmapped_detail"}

    is_detail = build_detail_mask(partitioned, site_config)
    bad_detail = partitioned.loc[is_detail & ~partitioned["table_bucket"].isin(allowed_detail_buckets)]
    if not bad_detail.empty:
        detail_label = derive_detail_prefix_label(site_config)
        raise ValueError(
            f"Phát hiện dòng {detail_label} rơi ngoài bucket hợp lệ: "
            f"{bad_detail['Box Name'].unique().tolist()}"
        )
    bad_non_detail = partitioned.loc[~is_detail & ~partitioned["table_bucket"].isin(_NON_DETAIL_BUCKETS)]
    if not bad_non_detail.empty:
        raise ValueError(
            f"Phát hiện dòng ngoài Detail rơi sai bucket: "
            f"{bad_non_detail['Box Name'].unique().tolist()}"
        )

    labels = site_config.registry.chart3_prefixes.labels
    detail_rec_label = labels["detail_rec"]
    detail_aux_label = labels["detail_aux"]

    reconciliation: dict[str, Any] = {
        "partition_rows": to_py_int(len(partitioned)),
        "unique_box_names": to_py_int(partitioned["Box Name"].nunique()),
        "devices": {},
        "passed": True,
    }

    tol = 1e-6
    for dev in _DEVICES:
        dev_all = partitioned[partitioned["Type"] == dev]
        dev_detail = dev_all[is_detail.loc[dev_all.index]]

        direct_view = _col_sum(dev_detail, "Total View")
        direct_click = _col_sum(dev_detail, "Total Click")

        main_df = dev_detail[dev_detail["table_bucket"].isin(main_buckets)]
        cd_df = dev_detail[dev_detail["table_bucket"] == "cross_device_known"]
        unm_df = dev_detail[dev_detail["table_bucket"] == "unmapped_detail"]
        other_site_df = dev_all[dev_all["table_bucket"] == "non_detail_other"]

        main_view = _col_sum(main_df, "Total View")
        main_click = _col_sum(main_df, "Total Click")
        cd_view = _col_sum(cd_df, "Total View")
        cd_click = _col_sum(cd_df, "Total Click")
        unm_view = _col_sum(unm_df, "Total View")
        unm_click = _col_sum(unm_df, "Total Click")
        other_site_click = _col_sum(other_site_df, "Total Click")

        bucket_sum_view = main_view + cd_view + unm_view
        bucket_sum_click = main_click + cd_click + unm_click

        view_diff = abs(direct_view - bucket_sum_view)
        click_diff = abs(direct_click - bucket_sum_click)
        if view_diff > tol or click_diff > tol:
            raise ValueError(
                f"[{dev.upper()}] Lệch đối soát toàn Detail (direct vs buckets): "
                f"view_diff={view_diff}, click_diff={click_diff}"
            )

        # Path 2: Chart 3 ("Box rec ở Detail" & "Box phụ ở Detail") vs KPI Table buckets
        rec7_df = dev_detail[dev_detail["table_bucket"].isin(rec_buckets)]
        aux2_df = dev_detail[dev_detail["table_bucket"].isin(aux_buckets)]

        rec7_click = _col_sum(rec7_df, "Total Click")
        aux2_click = _col_sum(aux2_df, "Total Click")
        unm_rec_click = _col_sum(unm_df[unm_df["chart3_group"] == detail_rec_label], "Total Click")
        unm_aux_click = _col_sum(unm_df[unm_df["chart3_group"] == detail_aux_label], "Total Click")

        chart3_rec_click = _col_sum(dev_all[dev_all["chart3_group"] == detail_rec_label], "Total Click")
        chart3_aux_click = _col_sum(dev_all[dev_all["chart3_group"] == detail_aux_label], "Total Click")

        rec_diff = abs(chart3_rec_click - (rec7_click + cd_click + unm_rec_click))
        aux_diff = abs(chart3_aux_click - (aux2_click + unm_aux_click))
        if rec_diff > tol or aux_diff > tol:
            raise ValueError(
                f"[{dev.upper()}] Lệch đối soát Hình 3 ↔ Bảng KPI: rec_diff={rec_diff}, aux_diff={aux_diff}"
            )

        # Exact per-day and rounded display sum across the 7 rec boxes (for Slide 10 footnote)
        rec7_per_day_exact = rec7_click / 14.0
        rec7_rounded_sum_per_day = sum(
            int(round_half_even(_col_sum(rec7_df[rec7_df["table_bucket"] == b], "Total Click") / 14.0, 0))
            for b in rec_buckets
        )
        cd_per_day_exact = cd_click / 14.0
        cd_rounded_per_day = int(round_half_even(cd_per_day_exact, 0))
        chart3_rec_per_day_exact = chart3_rec_click / 14.0
        chart3_rec_rounded_per_day = int(round_half_even(chart3_rec_per_day_exact, 0))

        reconciliation["devices"][dev] = {
            "direct_detail_view": direct_view,
            "direct_detail_click": direct_click,
            "bucket_sum_view": bucket_sum_view,
            "bucket_sum_click": bucket_sum_click,
            "detail_view_diff": view_diff,
            "detail_click_diff": click_diff,
            "bucket_totals": {
                "main_9": {"view": main_view, "click": main_click},
                "cross_device_known": {
                    "view": cd_view,
                    "click": cd_click,
                    "view_share_detail_pct": safe_div(cd_view, direct_view, scale=100.0) or 0.0,
                },
                "unmapped_detail": {
                    "view": unm_view,
                    "click": unm_click,
                    "boxes": sorted(unm_df["Box Name"].unique().tolist()),
                },
                "non_detail_other": {
                    "view": _col_sum(other_site_df, "Total View"),
                    "click": other_site_click,
                },
            },
            "chart3_vs_kpi": {
                "rec_box_count": to_py_int(len(rec_buckets)),
                "rec7_click_14d": rec7_click,
                "cross_device_click_14d": cd_click,
                "unmapped_rec_click_14d": unm_rec_click,
                "chart3_detail_rec_click_14d": chart3_rec_click,
                "rec_diff_14d": rec_diff,
                "aux2_click_14d": aux2_click,
                "unmapped_aux_click_14d": unm_aux_click,
                "chart3_detail_aux_click_14d": chart3_aux_click,
                "aux_diff_14d": aux_diff,
                "rec7_click_per_day": rec7_per_day_exact,
                "cross_device_click_per_day": cd_per_day_exact,
                "chart3_detail_rec_click_per_day": chart3_rec_per_day_exact,
                "rec7_rounded_sum_per_day": rec7_rounded_sum_per_day,
                "cross_device_rounded_per_day": cd_rounded_per_day,
                "chart3_detail_rec_rounded_per_day": chart3_rec_rounded_per_day,
            },
        }

    return reconciliation


# ---------------------------------------------------------------------------
# 2. Core Summary Tables (Traffic, Detail Overview, Chart 3 Share, ALG, Audit)
# ---------------------------------------------------------------------------


def compute_traffic_summary(
    web_df: pd.DataFrame,
    site_config: SiteConfig,
) -> tuple[list[TrafficSummaryRow], dict[str, Literal["flat", "up", "down"]]]:
    """Compute site-level baseline traffic KPIs and baseline_state per device."""
    flat_thresh = site_config.thresholds.baseline_flat_threshold_pct
    rows: list[TrafficSummaryRow] = []
    baseline_state: dict[str, Literal["flat", "up", "down"]] = {}

    for dev in _DEVICES:
        dev_df = web_df[web_df["Type"] == dev]
        w1 = dev_df[dev_df["week_index"] == 1]
        w2 = dev_df[dev_df["week_index"] == 2]

        pv_w1 = _col_sum(w1, "Pageview") / 7.0
        pv_w2 = _col_sum(w2, "Pageview") / 7.0
        pv_full = _col_sum(dev_df, "Pageview") / 14.0
        pv_wow = pct_change(pv_w1, pv_w2)

        user_w1 = _col_sum(w1, "Total User") / 7.0
        user_w2 = _col_sum(w2, "Total User") / 7.0
        user_full = _col_sum(dev_df, "Total User") / 14.0
        user_wow = pct_change(user_w1, user_w2)

        dur_w1 = _col_mean(w1, "Duration") or 0.0
        dur_w2 = _col_mean(w2, "Duration") or 0.0
        dur_full = _col_mean(dev_df, "Duration") or 0.0
        dur_wow = pct_change(dur_w1, dur_w2)

        if pv_wow is None or abs(pv_wow) < flat_thresh:
            baseline_state[dev] = "flat"
        elif pv_wow >= flat_thresh:
            baseline_state[dev] = "up"
        else:
            baseline_state[dev] = "down"

        rows.append(
            TrafficSummaryRow(
                device=dev,
                pv_per_day_w1=pv_w1,
                pv_per_day_w2=pv_w2,
                pv_per_day_full=pv_full,
                pv_wow_pct=pv_wow,
                user_per_day_w1=user_w1,
                user_per_day_w2=user_w2,
                user_per_day_full=user_full,
                user_wow_pct=user_wow,
                duration_w1_sec=dur_w1,
                duration_w2_sec=dur_w2,
                duration_full_sec=dur_full,
                duration_wow_pct=dur_wow,
            )
        )

    return rows, baseline_state


def compute_detail_overview(
    box_df: pd.DataFrame,
    traffic_summary: list[TrafficSummaryRow],
    site_config: Optional[SiteConfig] = None,
) -> list[DetailOverviewRow]:
    """Compute overall Detail Page KPIs (all detail prefix rows per device)."""
    traffic_by_dev = {row.device: row for row in traffic_summary}
    rows: list[DetailOverviewRow] = []

    for dev in _DEVICES:
        det = _detail_df(box_df, site_config, device=dev)
        w1 = det[det["week_index"] == 1]
        w2 = det[det["week_index"] == 2]

        v_w1_sum = _col_sum(w1, "Total View")
        v_w2_sum = _col_sum(w2, "Total View")
        v_full_sum = _col_sum(det, "Total View")

        c_w1_sum = _col_sum(w1, "Total Click")
        c_w2_sum = _col_sum(w2, "Total Click")
        c_full_sum = _col_sum(det, "Total Click")

        v_w1_d = v_w1_sum / 7.0
        v_w2_d = v_w2_sum / 7.0
        v_full_d = v_full_sum / 14.0

        c_w1_d = c_w1_sum / 7.0
        c_w2_d = c_w2_sum / 7.0
        c_full_d = c_full_sum / 14.0

        ctr_w1 = safe_div(c_w1_sum, v_w1_sum, scale=100.0)
        ctr_w2 = safe_div(c_w2_sum, v_w2_sum, scale=100.0)
        ctr_full = safe_div(c_full_sum, v_full_sum, scale=100.0)

        tr = traffic_by_dev.get(dev)
        c_pv_w1 = safe_div(c_w1_d, tr.pv_per_day_w1, scale=100.0) if tr else None
        c_pv_w2 = safe_div(c_w2_d, tr.pv_per_day_w2, scale=100.0) if tr else None
        c_pv_full = safe_div(c_full_d, tr.pv_per_day_full, scale=100.0) if tr else None

        rows.append(
            DetailOverviewRow(
                device=dev,
                view_per_day_w1=v_w1_d,
                view_per_day_w2=v_w2_d,
                view_per_day_full=v_full_d,
                view_wow_pct=pct_change(v_w1_d, v_w2_d),
                click_per_day_w1=c_w1_d,
                click_per_day_w2=c_w2_d,
                click_per_day_full=c_full_d,
                click_wow_pct=pct_change(c_w1_d, c_w2_d),
                ctr_w1_pct=ctr_w1,
                ctr_w2_pct=ctr_w2,
                ctr_full_pct=ctr_full,
                ctr_wow_pct=pct_change(ctr_w1, ctr_w2),
                click_per_site_pv_w1_pct=c_pv_w1,
                click_per_site_pv_w2_pct=c_pv_w2,
                click_per_site_pv_full_pct=c_pv_full,
            )
        )

    return rows


def compute_internal_share(
    box_df: pd.DataFrame,
    site_config: SiteConfig,
) -> list[InternalShareRow]:
    """Compute Chart 3 internal navigation share strictly over the cols_4 denominator."""
    labels = site_config.registry.chart3_prefixes.labels
    cols_4 = [
        labels["home"],
        labels["detail_rec"],
        labels["category"],
        labels["detail_aux"],
    ]

    rows: list[InternalShareRow] = []
    for dev in ("mob", "pc"):
        dev_cols4 = box_df[(box_df["Type"] == dev) & (box_df["chart3_group"].isin(cols_4))]
        cols4_total = _col_sum(dev_cols4, "Total Click")
        for group_label in cols_4:
            grp_df = dev_cols4[dev_cols4["chart3_group"] == group_label]
            grp_click = _col_sum(grp_df, "Total Click")
            rows.append(
                InternalShareRow(
                    device=dev,
                    chart3_group=group_label,
                    total_click_14d=grp_click,
                    click_per_day=grp_click / 14.0,
                    click_share_pct=safe_div(grp_click, cols4_total, scale=100.0),
                    cols4_total_click_14d=cols4_total,
                )
            )
    return rows


def compute_alg_comparison(
    box_df: pd.DataFrame,
    site_config: SiteConfig,
) -> list[AlgComparisonRow]:
    """Compute clean ALG vs non-ALG metrics (excluding cross_device_known) plus *_legacy audit."""
    alg_ids = {b.box_id for b in site_config.registry.boxes if b.source_type == "alg"}
    rows: list[AlgComparisonRow] = []

    for dev in _DEVICES:
        det = _detail_df(box_df, site_config, device=dev)
        clean_pool = det[det["table_bucket"] != "cross_device_known"]

        clean_groups = {
            "alg": (
                "Thuật toán (ALG)",
                clean_pool[clean_pool["table_bucket"].isin(alg_ids)],
                det[det["Box Name"].astype(str).str.contains("_per", na=False)],
            ),
            "non_alg": (
                "Phi-thuật toán (Stream + BTV + Khác)",
                clean_pool[~clean_pool["table_bucket"].isin(alg_ids)],
                det[~det["Box Name"].astype(str).str.contains("_per", na=False)],
            ),
        }

        for group_key in ("alg", "non_alg"):
            label, c_df, l_df = clean_groups[group_key]
            cw1_df = c_df[c_df["week_index"] == 1]
            cw2_df = c_df[c_df["week_index"] == 2]

            c_w1 = _col_sum(cw1_df, "Total Click")
            c_w2 = _col_sum(cw2_df, "Total Click")
            v_w1 = _col_sum(cw1_df, "Total View")
            v_w2 = _col_sum(cw2_df, "Total View")
            uv_w1 = _col_sum(cw1_df, "user_box_days_view")
            uv_w2 = _col_sum(cw2_df, "user_box_days_view")
            uc_w1 = _col_sum(cw1_df, "user_box_days_click")
            uc_w2 = _col_sum(cw2_df, "user_box_days_click")

            ctr_w1 = safe_div(c_w1, v_w1, scale=100.0)
            ctr_w2 = safe_div(c_w2, v_w2, scale=100.0)
            ctp_w1 = safe_div(uc_w1, uv_w1, scale=100.0)
            ctp_w2 = safe_div(uc_w2, uv_w2, scale=100.0)

            lw1_df = l_df[l_df["week_index"] == 1]
            lw2_df = l_df[l_df["week_index"] == 2]
            lc_w1 = _col_sum(lw1_df, "Total Click")
            lc_w2 = _col_sum(lw2_df, "Total Click")
            l_ctp_w1 = safe_div(_col_sum(lw1_df, "user_box_days_click"), _col_sum(lw1_df, "user_box_days_view"), scale=100.0)
            l_ctp_w2 = safe_div(_col_sum(lw2_df, "user_box_days_click"), _col_sum(lw2_df, "user_box_days_view"), scale=100.0)

            rows.append(
                AlgComparisonRow(
                    device=dev,
                    group_key=group_key,
                    group_label=label,
                    click_w1=c_w1,
                    click_w2=c_w2,
                    click_per_day_w1=c_w1 / 7.0,
                    click_per_day_w2=c_w2 / 7.0,
                    click_wow_pct=pct_change(c_w1, c_w2),
                    ctr_w1_pct=ctr_w1,
                    ctr_w2_pct=ctr_w2,
                    ctr_wow_pct=pct_change(ctr_w1, ctr_w2),
                    ctp_w1_pct=ctp_w1,
                    ctp_w2_pct=ctp_w2,
                    ctp_wow_pct=pct_change(ctp_w1, ctp_w2),
                    click_w1_legacy=lc_w1,
                    click_w2_legacy=lc_w2,
                    click_wow_pct_legacy=pct_change(lc_w1, lc_w2),
                    ctp_w1_pct_legacy=l_ctp_w1,
                    ctp_w2_pct_legacy=l_ctp_w2,
                    ctp_wow_pct_legacy=pct_change(l_ctp_w1, l_ctp_w2),
                )
            )

    return rows


def extract_user_click_audit(
    web_df: pd.DataFrame,
    box_df: pd.DataFrame,
) -> list[UserClickAuditRow]:
    """Extract deduplicated daily User Click Any Rec vs Web User Click (NEVER sum across boxes)."""
    has_box_uc = "User Click Any Rec" in box_df.columns
    has_web_uc = "User Click" in web_df.columns

    if has_box_uc:
        nunq_per_day = box_df.groupby(["date_dt", "Type"], dropna=False)["User Click Any Rec"].nunique(dropna=True)
        bad = nunq_per_day[nunq_per_day > 1]
        if not bad.empty:
            first_key = bad.index[0]
            raise ValueError(
                f"Cột 'User Click Any Rec' có nhiều hơn 1 giá trị khác nhau trong cùng (Date, Type)={first_key}."
            )

    rows: list[UserClickAuditRow] = []
    for dev in _DEVICES:
        web_dev = web_df[web_df["Type"] == dev].sort_values("date_dt")
        box_dev = box_df[box_df["Type"] == dev].sort_values("date_dt")

        web_map: dict[str, Optional[float]] = {}
        if has_web_uc and not web_dev.empty:
            for _, r in web_dev.iterrows():
                d_str = r["date_dt"].isoformat()
                val = None if pd.isna(r["User Click"]) else to_py_float(r["User Click"], allow_none=False)
                web_map[d_str] = val

        box_map: dict[str, Optional[float]] = {}
        if has_box_uc and not box_dev.empty:
            dedup = box_dev.drop_duplicates(subset=["date_dt", "Type"], keep="first")
            for _, r in dedup.iterrows():
                d_str = r["date_dt"].isoformat()
                val = (
                    None
                    if pd.isna(r["User Click Any Rec"])
                    else to_py_float(r["User Click Any Rec"], allow_none=False)
                )
                box_map[d_str] = val

        all_dates = sorted(set(web_map.keys()) | set(box_map.keys()))
        daily_records = [
            {
                "date": d_str,
                "web_user_click": web_map.get(d_str),
                "box_user_click_any_rec": box_map.get(d_str),
            }
            for d_str in all_dates
        ]

        web_vals = [v for v in web_map.values() if v is not None]
        box_vals = [v for v in box_map.values() if v is not None]
        web_tot = float(sum(web_vals)) if web_vals else None
        box_tot = float(sum(box_vals)) if box_vals else None

        rows.append(
            UserClickAuditRow(
                device=dev,
                web_user_click_total_14d=web_tot,
                web_user_click_per_day=(web_tot / float(len(web_vals))) if web_tot is not None else None,
                box_user_click_any_rec_total_14d=box_tot,
                box_user_click_any_rec_per_day=(box_tot / float(len(box_vals))) if box_tot is not None else None,
                daily_records=daily_records,
            )
        )

    return rows


# ---------------------------------------------------------------------------
# 3. Two-Tier Classification (tier + near_threshold + rating_overrides + sub_label)
# ---------------------------------------------------------------------------


def _validate_override_rule(ov: RatingOverride) -> None:
    if not ov.reason or not ov.reason.strip():
        raise ValueError(f"rating_override ({ov.device}/{ov.box_id}) bắt buộc phải có reason.")
    if not ov.applies_when:
        raise ValueError(f"rating_override ({ov.device}/{ov.box_id}) bắt buộc phải có applies_when.")
    unknown_keys = set(ov.applies_when.keys()) - _ALLOWED_OVERRIDE_KEYS
    if unknown_keys:
        raise ValueError(
            f"rating_override ({ov.device}/{ov.box_id}) chứa khóa điều kiện không hợp lệ: {sorted(unknown_keys)}"
        )
    if ov.applies_when.get("tier") == "Đạt ngưỡng":
        raise ValueError(
            f"Cấm cấu hình rating_override cho ô đã 'Đạt ngưỡng' ({ov.device}/{ov.box_id})."
        )


def _override_matches(
    ov: RatingOverride,
    *,
    tier: str,
    ctr_pct: Optional[float],
    ctp_pct: Optional[float],
    near_threshold: bool,
) -> bool:
    cond = ov.applies_when
    if "tier" in cond and tier != cond["tier"]:
        return False
    if "min_ctr_pct" in cond:
        if ctr_pct is None or ctr_pct < float(cond["min_ctr_pct"]):
            return False
    if "max_ctr_pct" in cond:
        if ctr_pct is None or ctr_pct > float(cond["max_ctr_pct"]):
            return False
    if "min_ctp_pct" in cond:
        if ctp_pct is None or ctp_pct < float(cond["min_ctp_pct"]):
            return False
    if "max_ctp_pct" in cond:
        if ctp_pct is None or ctp_pct > float(cond["max_ctp_pct"]):
            return False
    if "near_threshold" in cond and near_threshold != bool(cond["near_threshold"]):
        return False
    return True


def classify_box(
    *,
    device: str,
    box_id: str,
    ctr_pct: Optional[float],
    ctp_pct: Optional[float],
    view_share_pct: float,
    efficiency_ratio: Optional[float],
    click_wow_pct: Optional[float],
    eligible_for_wow: bool,
    exit_semantics: Literal["normal", "terminal", "retention_proxy"],
    site_config: SiteConfig,
    is_robust: Optional[bool] = None,
    missing_days: bool = False,
) -> tuple[
    Literal["Đạt ngưỡng", "Chưa đạt ngưỡng"],
    str,
    Optional[str],
    Optional[float],
    bool,
    Optional[dict[str, Any]],
]:
    """Run deterministic 2-tier box classification on unrounded floats.

    Returns (tier, verdict, sub_label, margin_to_threshold_pct, near_threshold, applied_override).
    The optional ``is_robust`` hook connects Day 3 weekday-pair robustness without refactoring.
    """
    thresholds = site_config.thresholds
    ctr_good = float(thresholds.ctr_good)
    ctp_good = float(thresholds.ctp_good)
    near_margin = float(thresholds.near_threshold_margin_pct)

    matching_overrides = [
        ov for ov in site_config.rating_overrides if ov.box_id == box_id and ov.device == device
    ]
    for ov in matching_overrides:
        _validate_override_rule(ov)

    ctr_val = to_py_float(ctr_pct, allow_none=True)
    ctp_val = to_py_float(ctp_pct, allow_none=True)
    v_share = to_py_float(view_share_pct, allow_none=False)
    eff_val = to_py_float(efficiency_ratio, allow_none=True)
    wow_val = to_py_float(click_wow_pct, allow_none=True)
    assert v_share is not None

    if ctr_val is not None and ctp_val is not None:
        tier: Literal["Đạt ngưỡng", "Chưa đạt ngưỡng"] = (
            "Đạt ngưỡng" if (ctr_val >= ctr_good and ctp_val >= ctp_good) else "Chưa đạt ngưỡng"
        )
        margin_val = min((ctr_val - ctr_good) / ctr_good, (ctp_val - ctp_good) / ctp_good) * 100.0
        margin_to_threshold_pct: Optional[float] = 0.0 if margin_val == 0.0 else float(margin_val)
        near_threshold = abs(margin_to_threshold_pct) <= near_margin
    else:
        tier = "Chưa đạt ngưỡng"
        margin_to_threshold_pct = None
        near_threshold = False

    applied_override: Optional[dict[str, Any]] = None
    if tier == "Đạt ngưỡng":
        # Strictly forbid overriding boxes that already pass CTR & CTP thresholds.
        verdict = "Tốt"
    else:
        verdict = "Trung tính (giữ chân)" if exit_semantics == "retention_proxy" else "Yếu"
        for ov in matching_overrides:
            if _override_matches(
                ov,
                tier=tier,
                ctr_pct=ctr_val,
                ctp_pct=ctp_val,
                near_threshold=near_threshold,
            ):
                verdict = ov.verdict_label
                applied_override = {
                    "device": device,
                    "box_id": box_id,
                    "tier": tier,
                    "verdict_label": ov.verdict_label,
                    "applies_when": dict(ov.applies_when),
                    "reason": ov.reason,
                    "ctr_pct": ctr_val,
                    "ctp_pct": ctp_val,
                    "margin_to_threshold_pct": margin_to_threshold_pct,
                    "near_threshold": near_threshold,
                }
                break

    # Sub-label priority order (Section 4.3):
    # 1) not eligible_for_wow -> "thiếu ngày" if missing_days else "ít click"
    # 2) non-retention high view share & low efficiency -> "lãng phí view"
    # 3) eligible & click_wow <= -5% & robust is True -> "suy giảm"
    # 4) eligible & click_wow >= +5% & robust is True -> "tăng rõ"
    sub_label: Optional[str] = None
    if not eligible_for_wow:
        sub_label = "thiếu ngày" if missing_days else "ít click"
    elif (
        exit_semantics != "retention_proxy"
        and v_share >= float(thresholds.waste_view_min_share_pct)
        and eff_val is not None
        and eff_val <= float(thresholds.waste_view_max_efficiency)
    ):
        sub_label = "lãng phí view"
    elif (
        eligible_for_wow
        and wow_val is not None
        and wow_val <= -float(thresholds.material_wow_pct)
        and is_robust is True
    ):
        sub_label = "suy giảm"
    elif (
        eligible_for_wow
        and wow_val is not None
        and wow_val >= float(thresholds.material_wow_pct)
        and is_robust is True
    ):
        sub_label = "tăng rõ"

    return tier, verdict, sub_label, margin_to_threshold_pct, near_threshold, applied_override


# ---------------------------------------------------------------------------
# 4. 12-Column Box KPI Table Builder
# ---------------------------------------------------------------------------


def _build_single_box_row(
    sub_df: pd.DataFrame,
    *,
    device: str,
    box_id: str,
    display_name: str,
    table_bucket: str,
    tot_detail_view_14d: float,
    tot_detail_click_14d: float,
    tot_detail_click_w1: float,
    site_config: SiteConfig,
    is_cross_device: bool,
    exit_semantics: Literal["normal", "terminal", "retention_proxy"] = "normal",
    is_robust: Optional[bool] = None,
    allow_partial_days: bool = False,
) -> tuple[BoxKpiRow, Optional[dict[str, Any]]]:
    w1 = sub_df[sub_df["week_index"] == 1]
    w2 = sub_df[sub_df["week_index"] == 2]

    view_14d = _col_sum(sub_df, "Total View")
    uv_14d = _col_sum(sub_df, "user_box_days_view")
    click_14d = _col_sum(sub_df, "Total Click")
    uc_14d = _col_sum(sub_df, "user_box_days_click")

    click_w1 = _col_sum(w1, "Total Click")
    click_w2 = _col_sum(w2, "Total Click")
    uv_w1 = _col_sum(w1, "user_box_days_view")
    uc_w1 = _col_sum(w1, "user_box_days_click")
    uv_w2 = _col_sum(w2, "user_box_days_view")
    uc_w2 = _col_sum(w2, "user_box_days_click")

    view_per_day = view_14d / 14.0
    uv_per_day = uv_14d / 14.0
    click_per_day = click_14d / 14.0

    view_share_pct = safe_div(view_14d, tot_detail_view_14d, scale=100.0) or 0.0
    click_share_pct = safe_div(click_14d, tot_detail_click_14d, scale=100.0) or 0.0
    efficiency_ratio = safe_div(click_share_pct, view_share_pct)
    contrib_pp = safe_div(click_w2 - click_w1, tot_detail_click_w1, scale=100.0) or 0.0

    ctr_pct = safe_div(click_14d, view_14d, scale=100.0)
    ctp_pct = safe_div(uc_14d, uv_14d, scale=100.0)
    ctp_w1 = safe_div(uc_w1, uv_w1, scale=100.0)
    ctp_w2 = safe_div(uc_w2, uv_w2, scale=100.0)

    days_present = to_py_int(sub_df["date_dt"].nunique()) if not sub_df.empty else 0
    has_full_days = allow_partial_days or (days_present >= 14)
    missing_days = (not allow_partial_days) and (days_present < 14)

    vol_cfg = site_config.thresholds.min_volume_for_wow[device]
    eligible_for_wow = (
        has_full_days
        and click_per_day >= float(vol_cfg.min_click_per_day)
        and click_w1 >= float(vol_cfg.min_click_w1)
        and click_w1 > 0.0
    )
    is_caution_volume = eligible_for_wow and (click_per_day < float(vol_cfg.caution_click_per_day))

    raw_click_wow = pct_change(click_w1, click_w2)
    raw_ctp_wow = pct_change(ctp_w1, ctp_w2)
    click_wow_pct = raw_click_wow if eligible_for_wow else None
    ctp_wow_pct = raw_ctp_wow if eligible_for_wow else None

    # D1: Weighted Exit View (%) vs legacy .mean()
    if view_14d > 0.0 and not sub_df.empty:
        evr_weighted = float((sub_df["Exit View Rate"] * sub_df["Total View"]).sum())
        exit_view_pct = safe_div(evr_weighted, view_14d, scale=100.0)
    else:
        exit_view_pct = None
    mean_evr = _col_mean(sub_df, "Exit View Rate")
    exit_view_pct_legacy = (mean_evr * 100.0) if mean_evr is not None else None

    # D1: Weighted Click Depth (only Total Click > 0; None if 14d clicks < min_clicks_for_depth)
    pos_clicks_df = sub_df[sub_df["Total Click"] > 0]
    pos_click_sum = _col_sum(pos_clicks_df, "Total Click")
    if click_14d >= float(site_config.thresholds.min_clicks_for_depth) and pos_click_sum > 0.0:
        depth_weighted = float((pos_clicks_df["Click Depth Avg"] * pos_clicks_df["Total Click"]).sum())
        click_depth = safe_div(depth_weighted, pos_click_sum)
    else:
        click_depth = None
    click_depth_legacy = _col_mean(sub_df, "Click Depth Avg")

    applied_override: Optional[dict[str, Any]] = None
    if is_cross_device:
        tier: Literal["Đạt ngưỡng", "Chưa đạt ngưỡng", "Ngoài bảng chính"] = "Ngoài bảng chính"
        verdict = "Cross-device"
        sub_label: Optional[str] = None
        margin_to_threshold_pct: Optional[float] = None
        near_threshold = False
        show_in_kpi_table = view_share_pct >= float(site_config.registry.cross_device_table_min_view_share_pct)
    else:
        tier, verdict, sub_label, margin_to_threshold_pct, near_threshold, applied_override = classify_box(
            device=device,
            box_id=box_id,
            ctr_pct=ctr_pct,
            ctp_pct=ctp_pct,
            view_share_pct=view_share_pct,
            efficiency_ratio=efficiency_ratio,
            click_wow_pct=click_wow_pct,
            eligible_for_wow=eligible_for_wow,
            exit_semantics=exit_semantics,
            site_config=site_config,
            is_robust=is_robust,
            missing_days=missing_days,
        )
        show_in_kpi_table = True

    row = BoxKpiRow(
        device=device,
        box_id=box_id,
        display_name=display_name,
        table_bucket=table_bucket,
        view_per_day=view_per_day,
        view_share_pct=view_share_pct,
        user_box_days_view_per_day=uv_per_day,
        click_per_day=click_per_day,
        click_wow_pct=click_wow_pct,
        ctr_pct=ctr_pct,
        ctp_pct=ctp_pct,
        ctp_wow_pct=ctp_wow_pct,
        exit_view_pct=exit_view_pct,
        exit_view_pct_legacy=exit_view_pct_legacy,
        click_depth=click_depth,
        click_depth_legacy=click_depth_legacy,
        tier=tier,
        verdict=verdict,
        sub_label=sub_label,
        margin_to_threshold_pct=margin_to_threshold_pct,
        near_threshold=near_threshold,
        eligible_for_wow=eligible_for_wow,
        robust=is_robust,
        contrib_pp=contrib_pp,
        efficiency_ratio=efficiency_ratio,
        days_present=days_present,
        click_share_pct=click_share_pct,
        total_view_14d=view_14d,
        total_click_14d=click_14d,
        click_w1=click_w1,
        click_w2=click_w2,
        show_in_kpi_table=show_in_kpi_table,
        is_caution_volume=is_caution_volume,
    )
    return row, applied_override


def compute_box_kpi_rows(
    box_df: pd.DataFrame,
    site_config: SiteConfig,
    *,
    robustness_map: Optional[dict[tuple[str, str], bool]] = None,
) -> tuple[list[BoxKpiRow], list[dict[str, Any]]]:
    """Compute the 12-column KPI rows for PC and Mobile (9 main boxes + cross_device_known)."""
    rows: list[BoxKpiRow] = []
    applied_overrides: list[dict[str, Any]] = []

    for dev in _DEVICES:
        det = _detail_df(box_df, site_config, device=dev)
        tot_detail_view_14d = _col_sum(det, "Total View")
        tot_detail_click_14d = _col_sum(det, "Total Click")
        tot_detail_click_w1 = _col_sum(det[det["week_index"] == 1], "Total Click")

        order_attr = "display_order_pc" if dev == "pc" else "display_order_mob"
        ordered_boxes = sorted(site_config.registry.boxes, key=lambda b: getattr(b, order_attr))

        for box in ordered_boxes:
            sub = det[det["table_bucket"] == box.table_bucket]
            is_rob = robustness_map.get((dev, box.box_id)) if robustness_map else None
            row, ov_info = _build_single_box_row(
                sub,
                device=dev,
                box_id=box.box_id,
                display_name=box.display_name,
                table_bucket=box.table_bucket,
                tot_detail_view_14d=tot_detail_view_14d,
                tot_detail_click_14d=tot_detail_click_14d,
                tot_detail_click_w1=tot_detail_click_w1,
                site_config=site_config,
                is_cross_device=False,
                exit_semantics=box.exit_semantics,
                is_robust=is_rob,
                allow_partial_days=box.allow_partial_days,
            )
            rows.append(row)
            if ov_info is not None:
                applied_overrides.append(ov_info)

        cd_sub = det[det["table_bucket"] == "cross_device_known"]
        cd_rob = robustness_map.get((dev, "cross_device_known")) if robustness_map else None
        cd_row, _ = _build_single_box_row(
            cd_sub,
            device=dev,
            box_id="cross_device_known",
            display_name="Cross-device (đã biết)",
            table_bucket="cross_device_known",
            tot_detail_view_14d=tot_detail_view_14d,
            tot_detail_click_14d=tot_detail_click_14d,
            tot_detail_click_w1=tot_detail_click_w1,
            site_config=site_config,
            is_cross_device=True,
            exit_semantics="normal",
            is_robust=cd_rob,
            allow_partial_days=True,
        )
        rows.append(cd_row)

    return rows, applied_overrides


# ---------------------------------------------------------------------------
# 5. Day 2 Part 1 Entrypoint
# ---------------------------------------------------------------------------


def run_analytics_part1(
    dataset: LoadedDataset,
    site_config: SiteConfig,
    *,
    robustness_map: Optional[dict[tuple[str, str], bool]] = None,
) -> MetricsBundle:
    """Execute Day 2 deterministic analytics (reconciliation, KPI tables, 2-tier classification)."""
    reconciliation = verify_partition_and_reconcile(dataset.box_df, site_config)
    traffic_summary, baseline_state = compute_traffic_summary(dataset.web_df, site_config)
    detail_overview = compute_detail_overview(dataset.box_df, traffic_summary, site_config=site_config)
    internal_share = compute_internal_share(dataset.box_df, site_config)
    alg_comparison = compute_alg_comparison(dataset.box_df, site_config)
    user_click_audit = extract_user_click_audit(dataset.web_df, dataset.box_df)
    kpi_rows, applied_overrides = compute_box_kpi_rows(
        dataset.box_df,
        site_config,
        robustness_map=robustness_map,
    )

    return MetricsBundle(
        site_id=dataset.site_id,
        period=dataset.period,
        baseline_state=baseline_state,
        kpi_rows=kpi_rows,
        facts=[],
        findings=[],
        reconciliation=reconciliation,
        applied_overrides=applied_overrides,
        traffic_summary=traffic_summary,
        detail_overview=detail_overview,
        internal_share=internal_share,
        alg_comparison=alg_comparison,
        user_click_audit=user_click_audit,
    )


# ---------------------------------------------------------------------------
# 6. Day 3 Part 2: Robustness, Outliers, Context Metrics, Facts & Salience
# ---------------------------------------------------------------------------


def _box_daily_clicks(
    box_df: pd.DataFrame,
    device: str,
    table_bucket: str,
    site_config: SiteConfig,
) -> dict[Any, float]:
    detail_mask = build_detail_mask(box_df, site_config)
    sub = box_df[
        detail_mask
        & (box_df["Type"] == device)
        & (box_df["table_bucket"] == table_bucket)
    ]
    if sub.empty:
        return {}
    grouped = sub.groupby("date_dt")["Total Click"].sum()
    return {dt: float(to_py_float(val, allow_none=False) or 0.0) for dt, val in grouped.items()}


def compute_box_robustness(
    box_df: pd.DataFrame,
    period: PeriodWindow,
    site_config: SiteConfig,
) -> list[BoxRobustnessRow]:
    """Compute 7 same-weekday-pair robustness and leave-one-pair-out WoW per box."""
    rows: list[BoxRobustnessRow] = []
    for dev in _DEVICES:
        order_attr = "display_order_pc" if dev == "pc" else "display_order_mob"
        ordered_boxes = sorted(site_config.registry.boxes, key=lambda b: getattr(b, order_attr))
        for box in ordered_boxes:
            daily = _box_daily_clicks(box_df, dev, box.table_bucket, site_config)
            pairs: list[tuple[int, Any, Any, float, float, float]] = []
            for offset in range(7):
                d1 = period.w1_start + timedelta(days=offset)
                d2 = period.w2_start + timedelta(days=offset)
                c1 = daily.get(d1, 0.0)
                c2 = daily.get(d2, 0.0)
                pairs.append((offset, d1, d2, c1, c2, c2 - c1))

            w1_tot = sum(p[3] for p in pairs)
            w2_tot = sum(p[4] for p in pairs)
            wow = pct_change(w1_tot, w2_tot)
            days_up = sum(1 for p in pairs if p[4] > p[3])
            days_down = sum(1 for p in pairs if p[4] < p[3])
            days_flat = 7 - days_up - days_down

            dom = max(pairs, key=lambda p: (abs(p[5]), -p[0]))
            lopo_wow = pct_change(w1_tot - dom[3], w2_tot - dom[4])
            dom_wday_vi = WEEKDAY_NAMES_VI[dom[1].weekday()]
            dom_label = f"{dom_wday_vi} ({dom[1]:%d/%m}–{dom[2]:%d/%m})"

            if wow is None or lopo_wow is None or wow == 0.0:
                is_robust = False
            else:
                same_sign = (wow > 0.0 and lopo_wow > 0.0) or (wow < 0.0 and lopo_wow < 0.0)
                retains_magnitude = abs(lopo_wow) >= 0.5 * abs(wow)
                is_robust = bool(
                    same_sign
                    and retains_magnitude
                    and ((days_up >= 5) if wow > 0.0 else (days_down >= 5))
                )

            rows.append(
                BoxRobustnessRow(
                    device=dev,
                    box_id=box.box_id,
                    click_w1=w1_tot,
                    click_w2=w2_tot,
                    click_wow_pct=wow,
                    days_up=days_up,
                    days_down=days_down,
                    days_flat=days_flat,
                    leave_one_pair_out_wow_pct=lopo_wow,
                    dominant_weekday_vi=dom_wday_vi,
                    dominant_w1_date=dom[1].isoformat(),
                    dominant_w2_date=dom[2].isoformat(),
                    dominant_day_label=dom_label,
                    dominant_click_diff=dom[5],
                    robust=is_robust,
                )
            )
    return rows


def detect_box_weekday_outliers(
    box_df: pd.DataFrame,
    period: PeriodWindow,
    kpi_rows: list[BoxKpiRow],
    site_config: SiteConfig,
) -> list[BoxOutlierRow]:
    """Detect same-weekday box-level click spikes without using 14-day z-score."""
    kpi_map = {(r.device, r.box_id): r for r in kpi_rows}
    outliers: list[BoxOutlierRow] = []

    for dev in _DEVICES:
        for box in site_config.registry.boxes:
            kpi = kpi_map[(dev, box.box_id)]
            daily = _box_daily_clicks(box_df, dev, box.table_bucket, site_config)
            w1_tot = sum(daily.get(period.w1_start + timedelta(days=i), 0.0) for i in range(7))
            w2_tot = sum(daily.get(period.w2_start + timedelta(days=i), 0.0) for i in range(7))
            week_delta = abs(w2_tot - w1_tot)

            for offset in range(7):
                d1 = period.w1_start + timedelta(days=offset)
                d2 = period.w2_start + timedelta(days=offset)
                c1 = daily.get(d1, 0.0)
                c2 = daily.get(d2, 0.0)
                candidates: list[tuple[Literal[1, 2], Any, float, float, float]] = [
                    (1, d1, c1, c2, w1_tot),
                    (2, d2, c2, c1, w2_tot),
                ]
                for wk, dt, c_cur, c_oth, w_tot in candidates:
                    if w_tot <= 0.0 or c_cur <= 0.0:
                        continue
                    week_share = (c_cur / w_tot) * 100.0
                    rel_diff = (
                        (abs(c_cur - c_oth) / c_oth) * 100.0
                        if c_oth > 0.0
                        else 100.0
                    )
                    abs_diff = abs(c_cur - c_oth)
                    cond_a = week_share >= 25.0
                    cond_b = rel_diff >= 50.0
                    cond_c = (abs_diff >= 500.0) or (
                        kpi.eligible_for_wow and week_delta > 0.0 and abs_diff >= 0.10 * week_delta
                    )
                    if cond_a and cond_b and cond_c:
                        outliers.append(
                            BoxOutlierRow(
                                device=dev,
                                box_id=box.box_id,
                                display_name=box.display_name,
                                date=dt.isoformat(),
                                week_index=wk,
                                weekday_vi=WEEKDAY_NAMES_VI[dt.weekday()],
                                click_value=c_cur,
                                other_week_same_weekday_click=c_oth,
                                week_share_pct=week_share,
                                rel_diff_pct=rel_diff,
                                abs_diff_clicks=abs_diff,
                                box_weekday_outlier=True,
                            )
                        )

    outliers.sort(key=lambda o: (o.device, o.box_id, o.date))
    return outliers


def compute_btv_vs_alg(
    kpi_rows: list[BoxKpiRow],
    site_config: SiteConfig,
) -> list[BtvVsAlgRow]:
    """Compare related_btv vs related_alg per device with 10% UV exposure-match check."""
    btv_box = next((b for b in site_config.registry.boxes if b.role == "related_btv"), None)
    alg_box = next((b for b in site_config.registry.boxes if b.role == "related_alg"), None)
    if btv_box is None or alg_box is None:
        return []

    kpi_map = {(r.device, r.box_id): r for r in kpi_rows}
    max_diff_pct = float(site_config.thresholds.exposure_matched_max_diff_pct)
    rows: list[BtvVsAlgRow] = []

    for dev in _DEVICES:
        btv_patterns = btv_box.pc_patterns if dev == "pc" else btv_box.mob_patterns
        alg_patterns = alg_box.pc_patterns if dev == "pc" else alg_box.mob_patterns
        if not btv_patterns or not alg_patterns:
            continue
        btv = kpi_map.get((dev, btv_box.box_id))
        alg = kpi_map.get((dev, alg_box.box_id))
        if btv is None or alg is None or btv.total_view_14d <= 0.0 or alg.total_view_14d <= 0.0:
            continue
        ctr_ratio = (
            safe_div(btv.ctr_pct, alg.ctr_pct)
            if (btv.ctr_pct is not None and alg.ctr_pct is not None)
            else None
        )
        ctp_ratio = (
            safe_div(btv.ctp_pct, alg.ctp_pct)
            if (btv.ctp_pct is not None and alg.ctp_pct is not None)
            else None
        )
        max_uv = max(btv.user_box_days_view_per_day, alg.user_box_days_view_per_day)
        uv_diff_pct = safe_div(
            abs(btv.user_box_days_view_per_day - alg.user_box_days_view_per_day),
            max_uv,
            scale=100.0,
        )
        exposure_matched = bool(uv_diff_pct is not None and uv_diff_pct <= max_diff_pct)
        rows.append(
            BtvVsAlgRow(
                device=dev,
                btv_box_id=btv_box.box_id,
                alg_box_id=alg_box.box_id,
                btv_ctr_pct=btv.ctr_pct,
                alg_ctr_pct=alg.ctr_pct,
                ctr_ratio=ctr_ratio,
                btv_ctp_pct=btv.ctp_pct,
                alg_ctp_pct=alg.ctp_pct,
                ctp_ratio=ctp_ratio,
                btv_uv_per_day=btv.user_box_days_view_per_day,
                alg_uv_per_day=alg.user_box_days_view_per_day,
                uv_diff_pct=uv_diff_pct,
                exposure_matched=exposure_matched,
                btv_view_share_pct=btv.view_share_pct,
                alg_view_share_pct=alg.view_share_pct,
            )
        )
    return rows


def compute_pc_funnel_retention(
    kpi_rows: list[BoxKpiRow],
    site_config: SiteConfig,
) -> list[FunnelRetentionRow]:
    """Compute UI funnel retention strictly for PC (Mobile UI is unknown -> disabled)."""
    pc_layout = site_config.ui_layout.pc
    if pc_layout.status != "verified" or not pc_layout.allow_funnel_claims or not pc_layout.funnel_pairs:
        return []

    pc_map = {r.box_id: r for r in kpi_rows if r.device == "pc"}
    rows: list[FunnelRetentionRow] = []
    for pair in pc_layout.funnel_pairs:
        if not pair.expect_monotone:
            continue
        up = pc_map.get(pair.upstream_box)
        down = pc_map.get(pair.downstream_box)
        if up is None or down is None:
            continue
        drop_pct = safe_div(
            down.user_box_days_view_per_day - up.user_box_days_view_per_day,
            up.user_box_days_view_per_day,
            scale=100.0,
        )
        retention_pct = safe_div(
            down.user_box_days_view_per_day,
            up.user_box_days_view_per_day,
            scale=100.0,
        )
        rows.append(
            FunnelRetentionRow(
                device="pc",
                upstream_box_id=pair.upstream_box,
                downstream_box_id=pair.downstream_box,
                upstream_uv_per_day=up.user_box_days_view_per_day,
                downstream_uv_per_day=down.user_box_days_view_per_day,
                upstream_view_share_pct=up.view_share_pct,
                funnel_drop_pct=drop_pct,
                retention_pct=retention_pct,
                non_monotone=bool(drop_pct is not None and drop_pct > 0.0),
                separated_by_ad_band=pair.separated_by_ad_band,
            )
        )
    return rows


def compute_growth_ratio(
    traffic_summary: list[TrafficSummaryRow],
    detail_overview: list[DetailOverviewRow],
    site_config: SiteConfig,
) -> dict[str, Optional[float]]:
    """Compute Detail_Click_WoW / Site_PV_WoW, returning None when |Site_PV_WoW| < threshold."""
    min_abs_pv = float(site_config.thresholds.growth_ratio_min_abs_pv_wow_pct)
    tr_map = {r.device: r for r in traffic_summary}
    det_map = {r.device: r for r in detail_overview}
    out: dict[str, Optional[float]] = {}
    for dev in _DEVICES:
        tr = tr_map[dev]
        det = det_map[dev]
        if tr.pv_wow_pct is None or abs(tr.pv_wow_pct) < min_abs_pv or det.click_wow_pct is None:
            out[dev] = None
        else:
            out[dev] = safe_div(det.click_wow_pct, tr.pv_wow_pct)
    return out


def compute_movers_and_waterfall(
    box_df: pd.DataFrame,
    kpi_rows: list[BoxKpiRow],
    site_config: SiteConfig,
) -> dict[str, DeviceMoversSummary]:
    """Partition eligible boxes into neutral positive/negative/stable movers and verify waterfall sum."""
    min_abs_pp = float(site_config.thresholds.mover_min_abs_contrib_pp)
    main_ids = {b.box_id for b in site_config.registry.boxes}
    summaries: dict[str, DeviceMoversSummary] = {}

    for dev in _DEVICES:
        det = _detail_df(box_df, site_config, device=dev)
        tot_click_w1 = _col_sum(det[det["week_index"] == 1], "Total Click")
        unm_df = det[det["table_bucket"] == "unmapped_detail"]
        unm_w1 = _col_sum(unm_df[unm_df["week_index"] == 1], "Total Click")
        unm_w2 = _col_sum(unm_df[unm_df["week_index"] == 2], "Total Click")
        unmapped_contrib_pp = safe_div(unm_w2 - unm_w1, tot_click_w1, scale=100.0) or 0.0

        dev_rows = [r for r in kpi_rows if r.device == dev]
        cd_row = next((r for r in dev_rows if r.box_id == "cross_device_known"), None)
        cd_contrib_pp = cd_row.contrib_pp if cd_row is not None else 0.0

        positive: list[MoverGroupEntry] = []
        negative: list[MoverGroupEntry] = []
        stable: list[MoverGroupEntry] = []
        main_contrib_sum = 0.0

        for r in dev_rows:
            if r.box_id not in main_ids:
                continue
            main_contrib_sum += r.contrib_pp
            is_rob = bool(r.robust)
            salience = abs(r.contrib_pp) * (1.0 if is_rob else 0.5)

            if r.eligible_for_wow and r.contrib_pp >= min_abs_pp:
                group: Literal["positive", "negative", "stable"] = "positive"
            elif r.eligible_for_wow and r.contrib_pp <= -min_abs_pp:
                group = "negative"
            else:
                group = "stable"

            entry = MoverGroupEntry(
                device=dev,
                box_id=r.box_id,
                display_name=r.display_name,
                contrib_pp=r.contrib_pp,
                click_wow_pct=r.click_wow_pct,
                robust=is_rob,
                salience=salience,
                eligible_for_wow=r.eligible_for_wow,
                caution_volume=r.is_caution_volume,
                group=group,
            )
            if group == "positive":
                positive.append(entry)
            elif group == "negative":
                negative.append(entry)
            else:
                stable.append(entry)

        positive.sort(key=lambda e: (-e.salience, -abs(e.contrib_pp), e.box_id))
        negative.sort(key=lambda e: (-e.salience, -abs(e.contrib_pp), e.box_id))
        total_contrib_pp = main_contrib_sum + cd_contrib_pp + unmapped_contrib_pp

        summaries[dev] = DeviceMoversSummary(
            device=dev,
            positive_movers=positive,
            negative_movers=negative,
            stable=stable,
            positive_empty=(len(positive) == 0),
            negative_empty=(len(negative) == 0),
            cross_device_contrib_pp=cd_contrib_pp,
            unmapped_contrib_pp=unmapped_contrib_pp,
            total_contrib_pp=total_contrib_pp,
        )

    return summaries


# ---------------------------------------------------------------------------
# 7. Structured Fact Registry Generation
# ---------------------------------------------------------------------------


def _fact(
    *,
    fact_id: str,
    entity: str,
    metric: str,
    device: str,
    period: Literal["full", "w1", "w2", "wow"],
    value: Optional[float],
    formatted: str,
    box_id: Optional[str] = None,
    abs_formatted: Optional[str] = None,
    signed_formatted: Optional[str] = None,
    direction: Optional[Literal["up", "down", "flat"]] = None,
    eligible: bool = True,
    robust: Optional[bool] = None,
    weekday_vi: Optional[str] = None,
    caution_volume: bool = False,
    metadata: Optional[dict[str, Any]] = None,
) -> Fact:
    return Fact(
        fact_id=fact_id,
        entity=entity,
        metric=metric,
        device=device,
        box_id=box_id,
        period=period,
        value=to_py_float(value, allow_none=True),
        formatted=formatted,
        abs_formatted=abs_formatted,
        signed_formatted=signed_formatted,
        direction=direction,
        eligible=eligible,
        robust=robust,
        weekday_vi=weekday_vi,
        evidence_level="data",
        caution_volume=caution_volume,
        metadata=metadata or {},
    )


def generate_facts(
    *,
    web_df: pd.DataFrame,
    traffic_summary: list[TrafficSummaryRow],
    baseline_state: dict[str, Literal["flat", "up", "down"]],
    detail_overview: list[DetailOverviewRow],
    internal_share: list[InternalShareRow],
    alg_comparison: list[AlgComparisonRow],
    kpi_rows: list[BoxKpiRow],
    robustness: list[BoxRobustnessRow],
    outliers: list[BoxOutlierRow],
    btv_vs_alg: list[BtvVsAlgRow],
    funnel_retention: list[FunnelRetentionRow],
    movers: dict[str, DeviceMoversSummary],
    growth_ratio: dict[str, Optional[float]],
    site_config: SiteConfig,
) -> list[Fact]:
    """Generate the complete deterministic Fact table with stable unique IDs."""
    facts: list[Fact] = []

    # 1. Traffic baseline & peak/trough days
    for tr in traffic_summary:
        dev = tr.device
        for p_key, val in (("w1", tr.pv_per_day_w1), ("w2", tr.pv_per_day_w2), ("full", tr.pv_per_day_full)):
            facts.append(_fact(
                fact_id=f"traffic.{dev}.pv.{p_key}",
                entity="traffic", metric="pv_per_day", device=dev, period=p_key,
                value=val, formatted=format_int(val),
            ))
        facts.append(_fact(
            fact_id=f"traffic.{dev}.pv.wow",
            entity="traffic", metric="pv_wow_pct", device=dev, period="wow",
            value=tr.pv_wow_pct, formatted=format_signed_pct(tr.pv_wow_pct),
            abs_formatted=format_abs_pct(tr.pv_wow_pct),
            signed_formatted=format_signed_pct(tr.pv_wow_pct),
            direction=compute_direction(tr.pv_wow_pct),
        ))
        for p_key, val in (("w1", tr.user_per_day_w1), ("w2", tr.user_per_day_w2), ("full", tr.user_per_day_full)):
            facts.append(_fact(
                fact_id=f"traffic.{dev}.user.{p_key}",
                entity="traffic", metric="user_per_day", device=dev, period=p_key,
                value=val, formatted=format_int(val),
            ))
        facts.append(_fact(
            fact_id=f"traffic.{dev}.user.wow",
            entity="traffic", metric="user_wow_pct", device=dev, period="wow",
            value=tr.user_wow_pct, formatted=format_signed_pct(tr.user_wow_pct),
            abs_formatted=format_abs_pct(tr.user_wow_pct),
            signed_formatted=format_signed_pct(tr.user_wow_pct),
            direction=compute_direction(tr.user_wow_pct),
        ))
        for p_key, val in (("w1", tr.duration_w1_sec), ("w2", tr.duration_w2_sec), ("full", tr.duration_full_sec)):
            facts.append(_fact(
                fact_id=f"traffic.{dev}.duration.{p_key}",
                entity="traffic", metric="duration_sec", device=dev, period=p_key,
                value=val, formatted=format_duration_sec(val),
            ))
        facts.append(_fact(
            fact_id=f"traffic.{dev}.duration.wow",
            entity="traffic", metric="duration_wow_pct", device=dev, period="wow",
            value=tr.duration_wow_pct, formatted=format_signed_pct(tr.duration_wow_pct),
            abs_formatted=format_abs_pct(tr.duration_wow_pct),
            signed_formatted=format_signed_pct(tr.duration_wow_pct),
            direction=compute_direction(tr.duration_wow_pct),
        ))
        facts.append(_fact(
            fact_id=f"traffic.{dev}.baseline_state",
            entity="traffic", metric="baseline_state", device=dev, period="wow",
            value=tr.pv_wow_pct, formatted=baseline_state[dev],
            abs_formatted=format_abs_pct(tr.pv_wow_pct),
            signed_formatted=format_signed_pct(tr.pv_wow_pct),
            direction=compute_direction(tr.pv_wow_pct),
            metadata={"baseline_state": baseline_state[dev]},
        ))

        wdev = web_df[web_df["Type"] == dev]
        if not wdev.empty:
            for kind, idx in (("peak_day", wdev["Pageview"].idxmax()), ("trough_day", wdev["Pageview"].idxmin())):
                row = wdev.loc[idx]
                dt = row["date_dt"]
                pv = to_py_float(row["Pageview"], allow_none=False)
                wday_vi = WEEKDAY_NAMES_VI[dt.weekday()]
                facts.append(_fact(
                    fact_id=f"traffic.{dev}.{kind}",
                    entity="traffic", metric=kind, device=dev, period="full",
                    value=pv, formatted=format_int(pv), weekday_vi=wday_vi,
                    metadata={"date": dt.isoformat(), "date_ddmm": f"{dt:%d/%m}", "weekday_vi": wday_vi},
                ))

    # 2. Detail Overview & Growth Ratio
    for det in detail_overview:
        dev = det.device
        for p_key, v_val, c_val, ctr_val, cpv_val in (
            ("w1", det.view_per_day_w1, det.click_per_day_w1, det.ctr_w1_pct, det.click_per_site_pv_w1_pct),
            ("w2", det.view_per_day_w2, det.click_per_day_w2, det.ctr_w2_pct, det.click_per_site_pv_w2_pct),
            ("full", det.view_per_day_full, det.click_per_day_full, det.ctr_full_pct, det.click_per_site_pv_full_pct),
        ):
            facts.append(_fact(
                fact_id=f"detail.{dev}.view.{p_key}", entity="detail", metric="view_per_day",
                device=dev, period=p_key, value=v_val, formatted=format_int(v_val),
            ))
            facts.append(_fact(
                fact_id=f"detail.{dev}.click.{p_key}", entity="detail", metric="click_per_day",
                device=dev, period=p_key, value=c_val, formatted=format_int(c_val),
            ))
            facts.append(_fact(
                fact_id=f"detail.{dev}.ctr.{p_key}", entity="detail", metric="ctr_pct",
                device=dev, period=p_key, value=ctr_val, formatted=format_pct(ctr_val),
            ))
            facts.append(_fact(
                fact_id=f"detail.{dev}.click_per_site_pv.{p_key}", entity="detail", metric="click_per_site_pv_pct",
                device=dev, period=p_key, value=cpv_val, formatted=format_pct(cpv_val),
            ))
        for m_name, wow_val in (
            ("view", det.view_wow_pct),
            ("click", det.click_wow_pct),
            ("ctr", det.ctr_wow_pct),
        ):
            facts.append(_fact(
                fact_id=f"detail.{dev}.{m_name}.wow", entity="detail", metric=f"{m_name}_wow_pct",
                device=dev, period="wow", value=wow_val, formatted=format_signed_pct(wow_val),
                abs_formatted=format_abs_pct(wow_val), signed_formatted=format_signed_pct(wow_val),
                direction=compute_direction(wow_val),
            ))
        gr = growth_ratio[dev]
        facts.append(_fact(
            fact_id=f"detail.{dev}.growth_ratio.wow", entity="detail", metric="growth_ratio",
            device=dev, period="wow", value=gr, formatted=format_ratio_x(gr),
            eligible=(gr is not None),
            metadata={"suppressed_below_min_pv_wow": gr is None},
        ))

    # 3. Chart 3 internal navigation share
    c3_slug_by_label = {label: slug for slug, label in site_config.registry.chart3_prefixes.labels.items()}
    for c3 in internal_share:
        slug = c3_slug_by_label[c3.chart3_group]
        facts.append(_fact(
            fact_id=f"chart3.{c3.device}.{slug}.click_share",
            entity="chart3", metric="click_share_pct", device=c3.device, period="full",
            value=c3.click_share_pct, formatted=format_pct(c3.click_share_pct),
            metadata={"chart3_group": c3.chart3_group, "cols4_total_click_14d": c3.cols4_total_click_14d},
        ))
        facts.append(_fact(
            fact_id=f"chart3.{c3.device}.{slug}.click_per_day",
            entity="chart3", metric="click_per_day", device=c3.device, period="full",
            value=c3.click_per_day, formatted=format_int(c3.click_per_day),
            metadata={"chart3_group": c3.chart3_group},
        ))

    # 4. Clean ALG vs Non-ALG
    for alg in alg_comparison:
        for m_name, w_val in (("click", alg.click_wow_pct), ("ctp", alg.ctp_wow_pct)):
            facts.append(_fact(
                fact_id=f"alg.{alg.device}.{alg.group_key}.{m_name}.wow",
                entity="alg_group", metric=f"{m_name}_wow_pct", device=alg.device, period="wow",
                value=w_val, formatted=format_signed_pct(w_val),
                abs_formatted=format_abs_pct(w_val), signed_formatted=format_signed_pct(w_val),
                direction=compute_direction(w_val),
                metadata={"group_label": alg.group_label},
            ))

    # 5. Box KPIs & Robustness
    rob_map = {(r.device, r.box_id): r for r in robustness}
    for r in kpi_rows:
        dev = r.device
        bid = r.box_id
        full_metrics = [
            ("view_per_day", r.view_per_day, format_int(r.view_per_day), True),
            ("view_share", r.view_share_pct, format_pct(r.view_share_pct), True),
            ("click_per_day", r.click_per_day, format_int(r.click_per_day), True),
            ("click_share", r.click_share_pct, format_pct(r.click_share_pct), True),
            ("efficiency_ratio", r.efficiency_ratio, format_ratio_x(r.efficiency_ratio), r.efficiency_ratio is not None),
            ("ctr", r.ctr_pct, format_pct(r.ctr_pct), r.ctr_pct is not None),
            ("ctp", r.ctp_pct, format_pct(r.ctp_pct), r.ctp_pct is not None),
            ("exit_view", r.exit_view_pct, format_pct(r.exit_view_pct), r.exit_view_pct is not None),
            ("click_depth", r.click_depth, format_decimal(r.click_depth), r.click_depth is not None),
        ]
        for m_name, m_val, m_fmt, m_elig in full_metrics:
            facts.append(_fact(
                fact_id=f"box.{dev}.{bid}.{m_name}.full",
                entity="box", metric=m_name, device=dev, box_id=bid, period="full",
                value=m_val, formatted=m_fmt, eligible=m_elig,
                caution_volume=r.is_caution_volume,
                metadata={"display_name": r.display_name, "tier": r.tier, "verdict": r.verdict},
            ))

        for m_name, w_val in (("click", r.click_wow_pct), ("ctp", r.ctp_wow_pct)):
            eff_val = w_val if r.eligible_for_wow else None
            facts.append(_fact(
                fact_id=f"box.{dev}.{bid}.{m_name}.wow",
                entity="box", metric=f"{m_name}_wow_pct", device=dev, box_id=bid, period="wow",
                value=eff_val, formatted=format_signed_pct(eff_val),
                abs_formatted=format_abs_pct(eff_val), signed_formatted=format_signed_pct(eff_val),
                direction=compute_direction(eff_val),
                eligible=r.eligible_for_wow, robust=r.robust, caution_volume=r.is_caution_volume,
                metadata={"display_name": r.display_name},
            ))

        facts.append(_fact(
            fact_id=f"box.{dev}.{bid}.contrib_pp.wow",
            entity="box", metric="contrib_pp", device=dev, box_id=bid, period="wow",
            value=r.contrib_pp, formatted=format_signed_pp(r.contrib_pp),
            abs_formatted=format_abs_pp(r.contrib_pp), signed_formatted=format_signed_pp(r.contrib_pp),
            direction=compute_direction(r.contrib_pp),
            eligible=r.eligible_for_wow, robust=r.robust, caution_volume=r.is_caution_volume,
            metadata={"display_name": r.display_name},
        ))

        rob_row = rob_map.get((dev, bid))
        if rob_row is not None:
            lopo = rob_row.leave_one_pair_out_wow_pct if r.eligible_for_wow else None
            facts.append(_fact(
                fact_id=f"box.{dev}.{bid}.leave_one_pair_out.wow",
                entity="box", metric="leave_one_pair_out_wow_pct", device=dev, box_id=bid, period="wow",
                value=lopo, formatted=format_signed_pct(lopo, 1),
                abs_formatted=format_abs_pct(lopo, 1), signed_formatted=format_signed_pct(lopo, 1),
                direction=compute_direction(lopo),
                eligible=r.eligible_for_wow, robust=rob_row.robust,
                weekday_vi=rob_row.dominant_weekday_vi, caution_volume=r.is_caution_volume,
                metadata={
                    "display_name": r.display_name,
                    "days_up": rob_row.days_up,
                    "days_down": rob_row.days_down,
                    "dominant_day_label": rob_row.dominant_day_label,
                    "dominant_click_diff": rob_row.dominant_click_diff,
                },
            ))

    # 6. BTV vs ALG comparison
    for ba in btv_vs_alg:
        meta = {
            "exposure_matched": ba.exposure_matched,
            "uv_diff_pct": ba.uv_diff_pct,
            "btv_box_id": ba.btv_box_id,
            "alg_box_id": ba.alg_box_id,
        }
        facts.append(_fact(
            fact_id=f"btv_vs_alg.{ba.device}.ctr_ratio.full",
            entity="btv_vs_alg", metric="ctr_ratio", device=ba.device, period="full",
            value=ba.ctr_ratio, formatted=format_ratio_x(ba.ctr_ratio),
            eligible=ba.ctr_ratio is not None, metadata=meta,
        ))
        facts.append(_fact(
            fact_id=f"btv_vs_alg.{ba.device}.ctp_ratio.full",
            entity="btv_vs_alg", metric="ctp_ratio", device=ba.device, period="full",
            value=ba.ctp_ratio, formatted=format_ratio_x(ba.ctp_ratio),
            eligible=ba.ctp_ratio is not None, metadata=meta,
        ))
        facts.append(_fact(
            fact_id=f"btv_vs_alg.{ba.device}.uv_diff.full",
            entity="btv_vs_alg", metric="uv_diff_pct", device=ba.device, period="full",
            value=ba.uv_diff_pct, formatted=format_pct(ba.uv_diff_pct, 1),
            eligible=ba.uv_diff_pct is not None, metadata=meta,
        ))

    # 7. PC-Only Funnel Retention (never emitted for Mobile)
    for fn in funnel_retention:
        facts.append(_fact(
            fact_id=f"funnel.pc.{fn.upstream_box_id}_to_{fn.downstream_box_id}.drop.full",
            entity="funnel", metric="funnel_drop_pct", device="pc", period="full",
            value=fn.funnel_drop_pct, formatted=format_signed_pct(fn.funnel_drop_pct, 1),
            abs_formatted=format_abs_pct(fn.funnel_drop_pct, 1),
            signed_formatted=format_signed_pct(fn.funnel_drop_pct, 1),
            direction=compute_direction(fn.funnel_drop_pct),
            eligible=fn.funnel_drop_pct is not None,
            metadata={
                "upstream_box_id": fn.upstream_box_id,
                "downstream_box_id": fn.downstream_box_id,
                "retention_pct": fn.retention_pct,
                "non_monotone": fn.non_monotone,
                "separated_by_ad_band": fn.separated_by_ad_band,
            },
        ))

    # 8. Box Weekday Outliers (or explicit outlier.none when empty)
    if outliers:
        for out in outliers:
            ymd = out.date.replace("-", "")
            facts.append(_fact(
                fact_id=f"outlier.{out.device}.{out.box_id}.{ymd}",
                entity="outlier", metric="box_weekday_outlier_rel_diff_pct",
                device=out.device, box_id=out.box_id, period="full",
                value=out.rel_diff_pct, formatted=format_pct(out.rel_diff_pct, 1),
                abs_formatted=format_pct(out.rel_diff_pct, 1),
                weekday_vi=out.weekday_vi,
                metadata={
                    "display_name": out.display_name,
                    "date": out.date,
                    "week_index": out.week_index,
                    "click_value": out.click_value,
                    "other_week_same_weekday_click": out.other_week_same_weekday_click,
                    "week_share_pct": out.week_share_pct,
                    "abs_diff_clicks": out.abs_diff_clicks,
                    "box_weekday_outlier": True,
                },
            ))
    else:
        facts.append(_fact(
            fact_id="outlier.none",
            entity="outlier", metric="outlier_none", device="all", period="full",
            value=0.0, formatted="Không có ngày đột biến cấp box trong kỳ",
            eligible=True,
            metadata={"outlier_none": True, "allow_empty": True},
        ))

    # 9. Empty Movers Group Facts
    min_pp_str = f"{float(site_config.thresholds.mover_min_abs_contrib_pp):g}"
    empty_mover_msg = f"Không có box nào đóng góp biến động vượt ngưỡng ±{min_pp_str} điểm phần trăm trong kỳ"
    for dev in _DEVICES:
        ms = movers[dev]
        if ms.positive_empty:
            facts.append(_fact(
                fact_id=f"movers.{dev}.positive.empty",
                entity="movers", metric="empty_group", device=dev, period="wow",
                value=0.0, formatted=empty_mover_msg,
                eligible=True, metadata={"group": "positive", "empty": True, "allow_empty": True},
            ))
        if ms.negative_empty:
            facts.append(_fact(
                fact_id=f"movers.{dev}.negative.empty",
                entity="movers", metric="empty_group", device=dev, period="wow",
                value=0.0, formatted=empty_mover_msg,
                eligible=True, metadata={"group": "negative", "empty": True, "allow_empty": True},
            ))

    facts.sort(key=lambda f: f.fact_id)
    ids = [f.fact_id for f in facts]
    if len(ids) != len(set(ids)):
        raise ValueError("Phát hiện trùng lặp fact_id khi sinh danh sách facts[].")
    return facts


# ---------------------------------------------------------------------------
# 8. Salience, Findings & Slide 3 Quota Selection
# ---------------------------------------------------------------------------


def _resolve_lever_id(
    finding_type: str,
    device: str,
    box_id: Optional[str],
    site_config: SiteConfig,
    *,
    group: Optional[str] = None,
) -> Optional[str]:
    candidates = [
        lr
        for lr in site_config.lever_rules
        if finding_type in lr.finding_types and lr.device_scope in (device, "both")
    ]
    if not candidates:
        return None

    filtered = []
    for lr in candidates:
        if lr.box_ids and box_id not in lr.box_ids:
            continue
        if lr.mover_directions and (group is None or group not in lr.mover_directions):
            continue
        filtered.append(lr)

    if not filtered:
        return None
    for lr in filtered:
        if lr.device_scope == device:
            return lr.lever_id
    return filtered[0].lever_id


def generate_findings_and_top_findings(
    *,
    traffic_summary: list[TrafficSummaryRow],
    baseline_state: dict[str, Literal["flat", "up", "down"]],
    detail_overview: list[DetailOverviewRow],
    kpi_rows: list[BoxKpiRow],
    btv_vs_alg: list[BtvVsAlgRow],
    funnel_retention: list[FunnelRetentionRow],
    movers: dict[str, DeviceMoversSummary],
    outliers: list[BoxOutlierRow],
    site_config: SiteConfig,
    slide3_max_findings: int = 8,
) -> tuple[list[Finding], list[Finding]]:
    """Build salience-ranked findings[] and enforce Slide 3 category quota."""
    findings: list[Finding] = []
    tr_map = {r.device: r for r in traffic_summary}
    det_map = {r.device: r for r in detail_overview}
    box_cfg_map = {b.box_id: b for b in site_config.registry.boxes}

    # 1. Traffic baseline vs Detail findings
    for dev in _DEVICES:
        tr = tr_map[dev]
        det = det_map[dev]
        sal = max(abs(tr.pv_wow_pct or 0.0), abs(det.click_wow_pct or 0.0))
        bl_group = (
            "negative"
            if (det.click_wow_pct is not None and det.click_wow_pct < 0.0)
            else ("positive" if (det.click_wow_pct is not None and det.click_wow_pct > 0.0) else None)
        )
        findings.append(
            Finding(
                finding_id=f"finding.traffic_baseline.{dev}",
                finding_type="detail_vs_baseline",
                device=dev,
                box_id=None,
                category="traffic_baseline",
                salience=float(sal),
                fact_ids=[
                    f"traffic.{dev}.pv.wow",
                    f"traffic.{dev}.baseline_state",
                    f"detail.{dev}.click.wow",
                    f"detail.{dev}.ctr.wow",
                ],
                robust=None,
                lever_id=_resolve_lever_id("detail_vs_baseline", dev, None, site_config, group=bl_group),
                metadata={"baseline_state": baseline_state[dev]},
            )
        )

    # 2. Structural findings: BTV vs ALG, Waste View, PC Funnel
    for ba in btv_vs_alg:
        if ba.ctr_ratio is None or ba.ctp_ratio is None:
            continue
        ratio = ba.ctr_ratio if ba.ctr_ratio > 0.0 else 1.0
        sal = ba.alg_view_share_pct * abs(math.log(max(ratio, 1e-6)))
        ftype = "btv_vs_alg_matched" if ba.exposure_matched else "btv_vs_alg_unmatched"
        findings.append(
            Finding(
                finding_id=f"finding.btv_vs_alg.{ba.device}",
                finding_type=ftype,
                device=ba.device,
                box_id=ba.alg_box_id,
                category="structural",
                salience=float(sal),
                fact_ids=[
                    f"btv_vs_alg.{ba.device}.ctr_ratio.full",
                    f"btv_vs_alg.{ba.device}.ctp_ratio.full",
                    f"btv_vs_alg.{ba.device}.uv_diff.full",
                    f"box.{ba.device}.{ba.btv_box_id}.ctr.full",
                    f"box.{ba.device}.{ba.alg_box_id}.ctr.full",
                ],
                robust=None,
                lever_id=_resolve_lever_id(ftype, ba.device, ba.alg_box_id, site_config),
                metadata={"exposure_matched": ba.exposure_matched},
            )
        )

    for r in kpi_rows:
        box_cfg = box_cfg_map.get(r.box_id)
        if box_cfg is None or box_cfg.exit_semantics == "retention_proxy":
            continue
        if (
            r.view_share_pct >= float(site_config.thresholds.waste_view_min_share_pct)
            and r.efficiency_ratio is not None
            and r.efficiency_ratio <= float(site_config.thresholds.waste_view_max_efficiency)
        ):
            sal = r.view_share_pct * (1.0 - r.efficiency_ratio)
            findings.append(
                Finding(
                    finding_id=f"finding.waste_view.{r.device}.{r.box_id}",
                    finding_type="waste_view",
                    device=r.device,
                    box_id=r.box_id,
                    category="structural",
                    salience=float(sal),
                    fact_ids=[
                        f"box.{r.device}.{r.box_id}.view_share.full",
                        f"box.{r.device}.{r.box_id}.click_share.full",
                        f"box.{r.device}.{r.box_id}.efficiency_ratio.full",
                    ],
                    robust=r.robust,
                    lever_id=_resolve_lever_id("waste_view", r.device, r.box_id, site_config),
                )
            )

    for fn in funnel_retention:
        ratio_uv = safe_div(fn.upstream_uv_per_day, fn.downstream_uv_per_day) or 1.0
        sal = fn.upstream_view_share_pct * math.log(max(ratio_uv, 1.0))
        findings.append(
            Finding(
                finding_id=f"finding.pc_funnel.{fn.upstream_box_id}_to_{fn.downstream_box_id}",
                finding_type="pc_funnel_drop",
                device="pc",
                box_id=fn.downstream_box_id,
                category="structural",
                salience=float(sal),
                fact_ids=[
                    f"funnel.pc.{fn.upstream_box_id}_to_{fn.downstream_box_id}.drop.full",
                    f"box.pc.{fn.upstream_box_id}.view_per_day.full",
                    f"box.pc.{fn.downstream_box_id}.view_per_day.full",
                ],
                robust=None,
                lever_id=_resolve_lever_id("pc_funnel_drop", "pc", fn.downstream_box_id, site_config),
                metadata={"non_monotone": fn.non_monotone},
            )
        )

    # 3. Mover findings (positive & negative movers)
    for dev in _DEVICES:
        ms = movers[dev]
        for entry in ms.positive_movers + ms.negative_movers:
            ftype = "mover_contrib" if entry.robust else "mover_single_day_dominated"
            findings.append(
                Finding(
                    finding_id=f"finding.mover.{dev}.{entry.box_id}",
                    finding_type=ftype,
                    device=dev,
                    box_id=entry.box_id,
                    category="mover",
                    salience=float(entry.salience),
                    fact_ids=[
                        f"box.{dev}.{entry.box_id}.contrib_pp.wow",
                        f"box.{dev}.{entry.box_id}.click.wow",
                        f"box.{dev}.{entry.box_id}.leave_one_pair_out.wow",
                    ],
                    robust=entry.robust,
                    lever_id=_resolve_lever_id(ftype, dev, entry.box_id, site_config, group=entry.group),
                    metadata={"group": entry.group, "caution_volume": entry.caution_volume},
                )
            )

    # 4. Outlier findings
    for out in outliers:
        ymd = out.date.replace("-", "")
        findings.append(
            Finding(
                finding_id=f"finding.outlier.{out.device}.{out.box_id}.{ymd}",
                finding_type="box_weekday_outlier",
                device=out.device,
                box_id=out.box_id,
                category="outlier",
                salience=float(out.week_share_pct / 10.0),
                fact_ids=[f"outlier.{out.device}.{out.box_id}.{ymd}"],
                robust=None,
                lever_id=None,
                metadata={"date": out.date, "weekday_vi": out.weekday_vi},
            )
        )

    findings.sort(key=lambda f: (-f.salience, f.finding_id))

    # Slide 3 quota: >= 1 traffic_baseline, >= 1 structural, plus top movers
    baseline_pool = [f for f in findings if f.category == "traffic_baseline"]
    structural_pool = [f for f in findings if f.category == "structural"]
    mover_pool = [f for f in findings if f.category == "mover"]

    selected: list[Finding] = []
    seen_ids: set[str] = set()

    def _add_from(pool: list[Finding], count: int) -> None:
        added = 0
        for item in pool:
            if item.finding_id in seen_ids:
                continue
            selected.append(item)
            seen_ids.add(item.finding_id)
            added += 1
            if added >= count or len(selected) >= slide3_max_findings:
                break

    _add_from(baseline_pool, 2)
    _add_from(structural_pool, 2)
    _add_from(mover_pool, slide3_max_findings - len(selected))
    if len(selected) < slide3_max_findings:
        _add_from(findings, slide3_max_findings - len(selected))

    return findings, selected


# ---------------------------------------------------------------------------
# 9. Complete End-to-End Analytics Entrypoint (Day 2 + Day 3)
# ---------------------------------------------------------------------------


def run_analytics(
    dataset: LoadedDataset,
    site_config: SiteConfig,
) -> MetricsBundle:
    """Execute complete deterministic analytics (Part 1 + Part 2: robustness, facts, salience)."""
    reconciliation = verify_partition_and_reconcile(dataset.box_df, site_config)
    traffic_summary, baseline_state = compute_traffic_summary(dataset.web_df, site_config)
    detail_overview = compute_detail_overview(dataset.box_df, traffic_summary, site_config=site_config)
    internal_share = compute_internal_share(dataset.box_df, site_config)
    alg_comparison = compute_alg_comparison(dataset.box_df, site_config)
    user_click_audit = extract_user_click_audit(dataset.web_df, dataset.box_df)

    robustness = compute_box_robustness(dataset.box_df, dataset.period, site_config)
    robustness_map = {(r.device, r.box_id): r.robust for r in robustness}

    kpi_rows, applied_overrides = compute_box_kpi_rows(
        dataset.box_df,
        site_config,
        robustness_map=robustness_map,
    )
    outliers = detect_box_weekday_outliers(dataset.box_df, dataset.period, kpi_rows, site_config)
    btv_vs_alg = compute_btv_vs_alg(kpi_rows, site_config)
    funnel_retention = compute_pc_funnel_retention(kpi_rows, site_config)
    growth_ratio = compute_growth_ratio(traffic_summary, detail_overview, site_config)
    movers = compute_movers_and_waterfall(dataset.box_df, kpi_rows, site_config)

    facts = generate_facts(
        web_df=dataset.web_df,
        traffic_summary=traffic_summary,
        baseline_state=baseline_state,
        detail_overview=detail_overview,
        internal_share=internal_share,
        alg_comparison=alg_comparison,
        kpi_rows=kpi_rows,
        robustness=robustness,
        outliers=outliers,
        btv_vs_alg=btv_vs_alg,
        funnel_retention=funnel_retention,
        movers=movers,
        growth_ratio=growth_ratio,
        site_config=site_config,
    )
    findings, top_findings = generate_findings_and_top_findings(
        traffic_summary=traffic_summary,
        baseline_state=baseline_state,
        detail_overview=detail_overview,
        kpi_rows=kpi_rows,
        btv_vs_alg=btv_vs_alg,
        funnel_retention=funnel_retention,
        movers=movers,
        outliers=outliers,
        site_config=site_config,
    )

    return MetricsBundle(
        site_id=dataset.site_id,
        period=dataset.period,
        baseline_state=baseline_state,
        kpi_rows=kpi_rows,
        facts=facts,
        findings=findings,
        reconciliation=reconciliation,
        applied_overrides=applied_overrides,
        traffic_summary=traffic_summary,
        detail_overview=detail_overview,
        internal_share=internal_share,
        alg_comparison=alg_comparison,
        user_click_audit=user_click_audit,
        robustness=robustness,
        outliers=outliers,
        btv_vs_alg=btv_vs_alg,
        funnel_retention=funnel_retention,
        movers=movers,
        growth_ratio=growth_ratio,
        top_findings=top_findings,
    )
