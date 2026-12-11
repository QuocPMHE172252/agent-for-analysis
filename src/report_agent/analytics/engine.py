"""Deterministic Analytics Engine (Part 1: Partitioning, KPI Tables, and 2-Tier Classification)."""

from __future__ import annotations

from typing import Any, Literal, Optional

import pandas as pd

from report_agent.data.base import LoadedDataset
from report_agent.data.local_provider import BoxRegistryClassifier
from report_agent.formatting import pct_change, round_half_even, safe_div, to_py_float, to_py_int
from report_agent.schemas import (
    AlgComparisonRow,
    BoxKpiRow,
    DetailOverviewRow,
    InternalShareRow,
    MetricsBundle,
    RatingOverride,
    SiteConfig,
    TrafficSummaryRow,
    UserClickAuditRow,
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


def _detail_df(box_df: pd.DataFrame, device: Optional[str] = None) -> pd.DataFrame:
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

    is_detail = partitioned["Box Name"].astype(str).str.startswith("tn_detail_", na=False)
    bad_detail = partitioned.loc[is_detail & ~partitioned["table_bucket"].isin(allowed_detail_buckets)]
    if not bad_detail.empty:
        raise ValueError(
            f"Phát hiện dòng tn_detail_* rơi ngoài bucket hợp lệ: "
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
) -> list[DetailOverviewRow]:
    """Compute overall Detail Page KPIs (all tn_detail_* rows per device)."""
    traffic_by_dev = {row.device: row for row in traffic_summary}
    rows: list[DetailOverviewRow] = []

    for dev in _DEVICES:
        det = _detail_df(box_df, dev)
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
        det = _detail_df(box_df, dev)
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
    # 1) not eligible_for_wow -> "ít click"
    # 2) non-retention high view share & low efficiency -> "lãng phí view"
    # 3) eligible & click_wow <= -5% & robust is True -> "suy giảm"
    # 4) eligible & click_wow >= +5% & robust is True -> "tăng rõ"
    sub_label: Optional[str] = None
    if not eligible_for_wow:
        sub_label = "ít click"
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

    vol_cfg = site_config.thresholds.min_volume_for_wow[device]
    eligible_for_wow = (
        click_per_day >= float(vol_cfg.min_click_per_day)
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

    days_present = to_py_int(sub_df["date_dt"].nunique()) if not sub_df.empty else 0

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
        det = _detail_df(box_df, dev)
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
    detail_overview = compute_detail_overview(dataset.box_df, traffic_summary)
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
