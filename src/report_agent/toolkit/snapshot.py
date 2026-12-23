"""Level 3 deterministic weekly snapshot builder (1 call_id for Scorecard, 11-col Appendix, and Anomalies)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any, Optional, Union

import pandas as pd

from report_agent.analytics.metrics_core import (
    compute_box_kpi_rows,
    compute_box_robustness,
    compute_movers_and_waterfall,
)
from report_agent.formatting import (
    format_int,
    format_pct,
    format_signed_pct,
    format_signed_pp,
    pct_change,
    safe_div,
)
from report_agent.schemas import BoxKpiRow, BoxRobustnessRow, SiteConfig
from report_agent.store.repository import get_coverage, load_box_daily, load_site_daily
from report_agent.toolkit.compare import (
    _build_robustness_diagnostics,
    _date_span_set,
    _make_7d_period_window,
    _parse_iso_date,
    _resolve_site_config,
    _store_to_engine_box_df,
    _weighted_exit_view_pct,
)
from report_agent.toolkit.envelope import (
    ToolLedger,
    ToolResult,
    get_standard_caveats,
    sanitize_json_value,
)

_DEVICES: tuple[str, ...] = ("mob", "pc")
_DEVICE_LABELS_VI: dict[str, str] = {"mob": "Mobile Web", "pc": "PC Desktop"}
_WEEKDAY_SHORT_VI: dict[str, str] = {
    "Thứ 2": "T2",
    "Thứ 3": "T3",
    "Thứ 4": "T4",
    "Thứ 5": "T5",
    "Thứ 6": "T6",
    "Thứ 7": "T7",
    "Chủ nhật": "CN",
}


def _finalize(result: ToolResult, ledger: Optional[ToolLedger]) -> ToolResult:
    if ledger is not None:
        ledger.record(result)
    return result


def _clean_box_label(box_id: str, display_name: str, short_name: Optional[str]) -> str:
    """Return executive-clean Vietnamese box label free of raw box_id tokens."""
    if short_name and short_name.strip():
        return short_name.strip()
    cleaned = re.sub(
        rf"\s*\(\s*{re.escape(box_id)}\s*\)\s*",
        "",
        display_name,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned or display_name


def _short_date_vn(iso_date: str) -> str:
    """Convert YYYY-MM-DD to DD/MM."""
    if len(iso_date) >= 10:
        return f"{iso_date[8:10]}/{iso_date[5:7]}"
    return iso_date


def _fmt_opt_pct(val: Optional[float]) -> str:
    return format_pct(val) if val is not None else "n/m"


def _fmt_opt_signed_pct(val: Optional[float]) -> str:
    return format_signed_pct(val) if val is not None else "n/m"


def _fmt_opt_signed_pp(val: Optional[float]) -> str:
    return format_signed_pp(val) if val is not None else "n/m"


def _compute_total_detail_row(
    det_dev_df: pd.DataFrame,
    a_from_s: str,
    a_to_s: str,
    b_from_s: str,
    b_to_s: str,
    n_days_a: int,
    n_days_b: int,
    total_contrib_pp: Optional[float],
) -> dict[str, Any]:
    part_a = det_dev_df[(det_dev_df["date"] >= a_from_s) & (det_dev_df["date"] <= a_to_s)]
    part_b = det_dev_df[(det_dev_df["date"] >= b_from_s) & (det_dev_df["date"] <= b_to_s)]
    part_ab = pd.concat([part_a, part_b], ignore_index=True)

    v_a = float(part_a["views"].sum())
    v_b = float(part_b["views"].sum())
    c_a = float(part_a["clicks"].sum())
    c_b = float(part_b["clicks"].sum())
    uv_a = float(part_a["user_views"].sum())
    uv_b = float(part_b["user_views"].sum())
    uc_a = float(part_a["user_clicks"].sum())
    uc_b = float(part_b["user_clicks"].sum())

    total_days = float(n_days_a + n_days_b)
    v_pd_a = v_a / float(n_days_a)
    v_pd_b = v_b / float(n_days_b)
    c_pd_a = c_a / float(n_days_a)
    c_pd_b = c_b / float(n_days_b)

    ctp_a = safe_div(uc_a, uv_a, scale=100.0)
    ctp_b = safe_div(uc_b, uv_b, scale=100.0)
    click_wow = pct_change(c_pd_a, c_pd_b)

    return {
        "box_label": "Tổng toàn Detail",
        "views_per_day": (v_a + v_b) / total_days,
        "view_share_pct": 100.0,
        "clicks_per_day": (c_a + c_b) / total_days,
        "click_wow_pct": click_wow,
        "ctr_pct": safe_div(c_a + c_b, v_a + v_b, scale=100.0),
        "ctp_pct": safe_div(uc_a + uc_b, uv_a + uv_b, scale=100.0),
        "ctp_wow_pct": pct_change(ctp_a, ctp_b),
        "exit_view_pct": _weighted_exit_view_pct(part_ab),
        "contrib_pp": total_contrib_pp if total_contrib_pp is not None else click_wow,
        "views_per_day_a": v_pd_a,
        "views_per_day_b": v_pd_b,
        "clicks_per_day_a": c_pd_a,
        "clicks_per_day_b": c_pd_b,
    }


def _render_appendix_table_md(
    rows: list[dict[str, Any]],
    total_row: dict[str, Any],
) -> tuple[str, list[str]]:
    header = (
        "| Box | View/ngày | Tỷ trọng View (%) | Click/ngày | Click WoW | "
        "CTR (%) | CTP (%) | CTP WoW | Exit View (%) | Đóng góp (pp) | Độ bền |"
    )
    sep = "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |"
    lines = [header, sep]
    footnotes: list[str] = []

    for r in rows:
        eligible = bool(r["eligible_for_wow"])
        c_wow_s = _fmt_opt_signed_pct(r["click_wow_pct"]) if eligible else "n/m"
        ctp_wow_s = _fmt_opt_signed_pct(r["ctp_wow_pct"]) if eligible else "n/m"
        contrib_s = _fmt_opt_signed_pp(r["contrib_pp"]) if eligible else "n/m"
        lines.append(
            f"| {r['display_label']} "
            f"| {format_int(r['views_per_day'])} "
            f"| {_fmt_opt_pct(r['view_share_pct'])} "
            f"| {format_int(r['clicks_per_day'])} "
            f"| {c_wow_s} "
            f"| {_fmt_opt_pct(r['ctr_pct'])} "
            f"| {_fmt_opt_pct(r['ctp_pct'])} "
            f"| {ctp_wow_s} "
            f"| {_fmt_opt_pct(r['exit_view_pct'])} "
            f"| {contrib_s} "
            f"| {r['robust_cell']} |"
        )
        if r.get("footnote_text"):
            footnotes.append(str(r["footnote_text"]))

    lines.append(
        f"| {total_row['box_label']} "
        f"| {format_int(total_row['views_per_day'])} "
        f"| {_fmt_opt_pct(total_row['view_share_pct'])} "
        f"| {format_int(total_row['clicks_per_day'])} "
        f"| {_fmt_opt_signed_pct(total_row['click_wow_pct'])} "
        f"| {_fmt_opt_pct(total_row['ctr_pct'])} "
        f"| {_fmt_opt_pct(total_row['ctp_pct'])} "
        f"| {_fmt_opt_signed_pct(total_row['ctp_wow_pct'])} "
        f"| {_fmt_opt_pct(total_row['exit_view_pct'])} "
        f"| {_fmt_opt_signed_pp(total_row['contrib_pp'])} "
        f"| Toàn bộ box Detail |"
    )
    return "\n".join(lines), footnotes


def _render_scorecard_md(scorecard_rows: list[dict[str, Any]]) -> str:
    header = (
        "| Nền tảng | PV nền W2/ngày (WoW) | Users nền/ngày (WoW) | "
        "View Detail/ngày (WoW) | Click Detail/ngày (W1 → W2 · WoW) | "
        "CTR chung Detail (W1 → W2) | Tỷ trọng Detail / Click nội bộ |"
    )
    sep = "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |"
    lines = [header, sep]
    for r in scorecard_rows:
        pv_cell = f"{format_int(r['pv_w2_per_day'])} ({_fmt_opt_signed_pct(r['pv_wow_pct'])})"
        u_cell = f"{format_int(r['users_w2_per_day'])} ({_fmt_opt_signed_pct(r['users_wow_pct'])})"
        v_cell = f"{format_int(r['detail_views_w2_per_day'])} ({_fmt_opt_signed_pct(r['detail_views_wow_pct'])})"
        c_cell = (
            f"{format_int(r['detail_clicks_w1_per_day'])} → {format_int(r['detail_clicks_w2_per_day'])} "
            f"({_fmt_opt_signed_pct(r['detail_clicks_wow_pct'])})"
        )
        ctr_cell = (
            f"{_fmt_opt_pct(r['detail_ctr_w1_pct'])} → {_fmt_opt_pct(r['detail_ctr_w2_pct'])} "
            f"({_fmt_opt_signed_pp(r['detail_ctr_delta_pp'])})"
        )
        share_cell = _fmt_opt_pct(r["detail_internal_click_share_pct"])
        lines.append(
            f"| {r['device_label']} | {pv_cell} | {u_cell} | {v_cell} | {c_cell} | {ctr_cell} | {share_cell} |"
        )
    return "\n".join(lines)


def _compute_opportunity_sizing(
    rows_by_dev: dict[str, list[dict[str, Any]]],
    uv_by_dev_box: dict[tuple[str, str], float],
    site_cfg: SiteConfig,
) -> list[dict[str, Any]]:
    """Detect high-CTR vs low-CTR comparable box pairs and pre-compute 2 Opportunity Sizing scenarios."""
    box_meta = {b.box_id: b for b in site_cfg.registry.boxes}
    max_exp_diff = float(site_cfg.thresholds.exposure_matched_max_diff_pct)
    opportunities: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str, str]] = set()

    # Candidate pairs: (1) related_btv vs related_alg by role, (2) same PC verified UI tier pairs
    role_btv = next((b.box_id for b in site_cfg.registry.boxes if b.role == "related_btv"), None)
    role_alg = next((b.box_id for b in site_cfg.registry.boxes if b.role == "related_alg"), None)

    for dev in _DEVICES:
        row_map = {r["box_id"]: r for r in rows_by_dev.get(dev, [])}
        candidate_pairs: list[tuple[str, str, str]] = []
        if role_btv and role_alg and role_btv in row_map and role_alg in row_map:
            candidate_pairs.append((role_btv, role_alg, "btv_vs_alg_same_role"))

        if dev == "pc" and site_cfg.ui_layout.pc.status == "verified":
            for tier in site_cfg.ui_layout.pc.tiers:
                if len(tier.boxes) >= 2:
                    for idx_a in range(len(tier.boxes)):
                        for idx_b in range(idx_a + 1, len(tier.boxes)):
                            ba, bb = tier.boxes[idx_a], tier.boxes[idx_b]
                            if ba in row_map and bb in row_map:
                                candidate_pairs.append((ba, bb, f"same_pc_tier_{tier.tier}"))

        for bid_a, bid_b, basis in candidate_pairs:
            pair_key = (dev, min(bid_a, bid_b), max(bid_a, bid_b))
            if pair_key in seen_pairs:
                continue
            ra, rb = row_map[bid_a], row_map[bid_b]
            meta_a, meta_b = box_meta.get(bid_a), box_meta.get(bid_b)
            if (meta_a and meta_a.exit_semantics == "retention_proxy") or (
                meta_b and meta_b.exit_semantics == "retention_proxy"
            ):
                continue
            ctr_a, ctr_b = ra.get("ctr_pct"), rb.get("ctr_pct")
            if ctr_a is None or ctr_b is None or ctr_a <= 0.0 or ctr_b <= 0.0:
                continue

            high_r, low_r = (ra, rb) if ctr_a >= ctr_b else (rb, ra)
            ctr_ratio = float(high_r["ctr_pct"]) / float(low_r["ctr_pct"])
            if ctr_ratio < 1.8:
                continue

            seen_pairs.add(pair_key)
            ctr_gap_pp = float(high_r["ctr_pct"]) - float(low_r["ctr_pct"])
            low_views_pd = float(low_r["views_per_day"] or 0.0)
            ceiling_cpd = low_views_pd * ctr_gap_pp / 100.0
            cons_25 = ceiling_cpd * 0.25
            cons_50 = ceiling_cpd * 0.50

            uv_hi = uv_by_dev_box.get((dev, high_r["box_id"]), 0.0)
            uv_lo = uv_by_dev_box.get((dev, low_r["box_id"]), 0.0)
            max_uv = max(uv_hi, uv_lo)
            exp_diff_pct = (abs(uv_hi - uv_lo) / max_uv * 100.0) if max_uv > 0.0 else None
            exp_matched = (exp_diff_pct is not None) and (exp_diff_pct <= max_exp_diff)

            opportunities.append(
                {
                    "device": dev,
                    "basis": basis,
                    "leader_box_id": high_r["box_id"],
                    "leader_label": high_r["display_label"],
                    "laggard_box_id": low_r["box_id"],
                    "laggard_label": low_r["display_label"],
                    "leader_ctr_pct": float(high_r["ctr_pct"]),
                    "laggard_ctr_pct": float(low_r["ctr_pct"]),
                    "ctr_ratio": ctr_ratio,
                    "ctr_gap_pp": ctr_gap_pp,
                    "exposure_diff_pct": exp_diff_pct,
                    "exposure_matched": exp_matched,
                    "theoretical_ceiling_clicks_per_day": ceiling_cpd,
                    "conservative_25_clicks_per_day": cons_25,
                    "conservative_50_clicks_per_day": cons_50,
                }
            )

    opportunities.sort(key=lambda item: -float(item["theoretical_ceiling_clicks_per_day"]))
    return opportunities


def build_weekly_snapshot(
    site_id: str,
    a_from: Union[str, date],
    a_to: Union[str, date],
    b_from: Union[str, date],
    b_to: Union[str, date],
    *,
    ledger: Optional[ToolLedger] = None,
    store_root: Optional[Union[Path, str]] = None,
    site_config_path: Optional[Union[Path, str]] = None,
) -> ToolResult:
    """Deterministic Level-3 snapshot computing Scorecard 2x7, 11-col Appendix, Decomposition, and Anomalies in 1 call_id."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    params = {
        "site_id": site_id,
        "a_from": str(a_from),
        "a_to": str(a_to),
        "b_from": str(b_from),
        "b_to": str(b_to),
    }
    definitions = [
        "Baseline Scorecard 2x7: PV & Users nền từ site_daily (W2/ngày + WoW); View, Click, CTR Detail từ box_daily (is_detail=True); tỷ trọng Detail/Click nội bộ loại trừ Other_Site.",
        "Bảng KPI Phụ lục 11 cột dùng chung công thức compute_box_kpi_rows, compute_box_robustness, compute_movers_and_waterfall của analytics/metrics_core.py.",
        "Opportunity Sizing ước tính trần lý thuyết = view_box_thap_ngay * (ctr_cao - ctr_thap) / 100 và kịch bản bảo thủ 25%–50%.",
    ]

    try:
        da_from = _parse_iso_date(a_from, "a_from")
        da_to = _parse_iso_date(a_to, "a_to")
        db_from = _parse_iso_date(b_from, "b_from")
        db_to = _parse_iso_date(b_to, "b_to")
        if da_from > da_to:
            raise ValueError(f"Khoảng A không hợp lệ: a_from ({da_from}) > a_to ({da_to}).")
        if db_from > db_to:
            raise ValueError(f"Khoảng B không hợp lệ: b_from ({db_from}) > b_to ({db_to}).")

        site_cfg = _resolve_site_config(site_id, site_config_path=site_config_path)
        cov = get_coverage(site_id, store_root=store_root)
        box_all_df = load_box_daily(site_id, store_root=store_root)
        site_df = load_site_daily(site_id, include_others=False, store_root=store_root)
    except (FileNotFoundError, ValueError) as exc:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="build_weekly_snapshot",
                params=params,
                error=str(exc),
                definitions=definitions,
                caveats=get_standard_caveats(),
            ),
            ledger,
        )

    span_a = _date_span_set(da_from, da_to)
    span_b = _date_span_set(db_from, db_to)
    n_days_a = len(span_a)
    n_days_b = len(span_b)
    expected_union = span_a | span_b
    disjoint_7d = n_days_a == 7 and n_days_b == 7 and not (span_a & span_b)

    a_from_s, a_to_s = da_from.isoformat(), da_to.isoformat()
    b_from_s, b_to_s = db_from.isoformat(), db_to.isoformat()
    period_iso_set = {d.isoformat() for d in expected_union}

    box_period_all = box_all_df[box_all_df["date"].isin(period_iso_set)]
    site_period_all = site_df[site_df["date"].isin(period_iso_set)]
    box_det_df = box_all_df[box_all_df["is_detail"]]

    # 1. Coverage & Executive-safe warnings
    present_box_dates = set(box_period_all["date"].dropna().astype(str).unique().tolist())
    present_site_dates = set(site_period_all["date"].dropna().astype(str).unique().tolist())
    missing_dates = sorted((period_iso_set - present_box_dates) | (period_iso_set - present_site_dates))

    partial_dates_set: set[str] = set()
    if "is_partial_day" in box_period_all.columns:
        partial_dates_set.update(
            box_period_all.loc[box_period_all["is_partial_day"] == True, "date"].astype(str).tolist()  # noqa: E712
        )
    if "is_partial_day" in site_period_all.columns:
        partial_dates_set.update(
            site_period_all.loc[site_period_all["is_partial_day"] == True, "date"].astype(str).tolist()  # noqa: E712
        )
    partial_dates = sorted(partial_dates_set)
    is_partial_day = len(partial_dates) > 0
    insufficient_multi_week_history = int(cov.box_days) < 21

    warnings_vi: list[str] = []
    if insufficient_multi_week_history:
        warnings_vi.append(
            f"Kho dữ liệu hiện mới phủ {cov.box_days} ngày nên chưa đủ nền nhiều tuần để kết luận xu hướng dài hạn."
        )
    if missing_dates:
        vn_missing = ", ".join(_short_date_vn(d) for d in missing_dates)
        warnings_vi.append(f"Thiếu dữ liệu ở {len(missing_dates)} ngày trong kỳ báo cáo ({vn_missing}).")
    if is_partial_day:
        vn_partial = ", ".join(_short_date_vn(d) for d in partial_dates)
        warnings_vi.append(
            f"Ngày cuối kỳ ({vn_partial}) có dấu hiệu dữ liệu nạp dở (lưu lượng giảm đột ngột so với cùng thứ tuần trước); cần cẩn trọng khi đọc biến động."
        )

    coverage_and_warnings = {
        "site_id": site_id,
        "site_display_name": site_cfg.metadata.site_display_name,
        "period_a": {"from": a_from_s, "to": a_to_s, "days": n_days_a},
        "period_b": {"from": b_from_s, "to": b_to_s, "days": n_days_b},
        "is_disjoint_7d_pair": disjoint_7d,
        "box_min_date": cov.box_min_date,
        "box_max_date": cov.box_max_date,
        "box_days": cov.box_days,
        "site_min_date": cov.site_min_date,
        "site_max_date": cov.site_max_date,
        "site_days": cov.site_days,
        "missing_dates": missing_dates,
        "is_partial_day": is_partial_day,
        "partial_dates": partial_dates,
        "insufficient_multi_week_history": insufficient_multi_week_history,
        "warnings_vi": warnings_vi,
    }

    # 2. Baseline Scorecard (2x7) + Chart 3 internal navigation share
    c3_labels = site_cfg.registry.chart3_prefixes.labels
    other_site_label = c3_labels["other_site"]
    detail_c3_labels = {c3_labels["detail_rec"], c3_labels["detail_aux"]}

    scorecard_rows: list[dict[str, Any]] = []
    scorecard_by_dev: dict[str, dict[str, Any]] = {}

    for dev in _DEVICES:
        s_dev = site_df[site_df["device"] == dev]
        s_a = s_dev[(s_dev["date"] >= a_from_s) & (s_dev["date"] <= a_to_s)]
        s_b = s_dev[(s_dev["date"] >= b_from_s) & (s_dev["date"] <= b_to_s)]

        pv_w1_pd = float(s_a["pageviews"].sum()) / float(n_days_a)
        pv_w2_pd = float(s_b["pageviews"].sum()) / float(n_days_b)
        pv_wow = pct_change(pv_w1_pd, pv_w2_pd)

        u_w1_pd = float(s_a["users"].sum()) / float(n_days_a)
        u_w2_pd = float(s_b["users"].sum()) / float(n_days_b)
        u_wow = pct_change(u_w1_pd, u_w2_pd)

        b_det_dev = box_det_df[box_det_df["device"] == dev]
        b_a = b_det_dev[(b_det_dev["date"] >= a_from_s) & (b_det_dev["date"] <= a_to_s)]
        b_b = b_det_dev[(b_det_dev["date"] >= b_from_s) & (b_det_dev["date"] <= b_to_s)]

        dv_w1_sum = float(b_a["views"].sum())
        dv_w2_sum = float(b_b["views"].sum())
        dc_w1_sum = float(b_a["clicks"].sum())
        dc_w2_sum = float(b_b["clicks"].sum())

        dv_w1_pd = dv_w1_sum / float(n_days_a)
        dv_w2_pd = dv_w2_sum / float(n_days_b)
        dv_wow = pct_change(dv_w1_pd, dv_w2_pd)

        dc_w1_pd = dc_w1_sum / float(n_days_a)
        dc_w2_pd = dc_w2_sum / float(n_days_b)
        dc_delta_pd = dc_w2_pd - dc_w1_pd
        dc_wow = pct_change(dc_w1_pd, dc_w2_pd)

        ctr_w1 = safe_div(dc_w1_sum, dv_w1_sum, scale=100.0)
        ctr_w2 = safe_div(dc_w2_sum, dv_w2_sum, scale=100.0)
        ctr_delta_pp = (ctr_w2 - ctr_w1) if (ctr_w1 is not None and ctr_w2 is not None) else None

        # Internal click share over 4 internal groups (chart3_group != Other_Site)
        dev_c3_df = box_period_all[
            (box_period_all["device"] == dev)
            & (box_period_all["chart3_group"] != other_site_label)
        ]
        cols4_tot = float(dev_c3_df["clicks"].sum())
        det_c3_clicks = float(
            dev_c3_df.loc[dev_c3_df["chart3_group"].isin(detail_c3_labels), "clicks"].sum()
        )
        detail_internal_share = safe_div(det_c3_clicks, cols4_tot, scale=100.0)

        sc_row = {
            "device": dev,
            "device_label": _DEVICE_LABELS_VI[dev],
            "pv_w1_per_day": pv_w1_pd,
            "pv_w2_per_day": pv_w2_pd,
            "pv_wow_pct": pv_wow,
            "users_w1_per_day": u_w1_pd,
            "users_w2_per_day": u_w2_pd,
            "users_wow_pct": u_wow,
            "detail_views_w1_per_day": dv_w1_pd,
            "detail_views_w2_per_day": dv_w2_pd,
            "detail_views_wow_pct": dv_wow,
            "detail_clicks_w1_per_day": dc_w1_pd,
            "detail_clicks_w2_per_day": dc_w2_pd,
            "detail_clicks_delta_per_day": dc_delta_pd,
            "detail_clicks_wow_pct": dc_wow,
            "detail_ctr_w1_pct": ctr_w1,
            "detail_ctr_w2_pct": ctr_w2,
            "detail_ctr_delta_pp": ctr_delta_pp,
            "detail_internal_click_share_pct": detail_internal_share,
        }
        scorecard_rows.append(sc_row)
        scorecard_by_dev[dev] = sc_row

    scorecard_markdown = _render_scorecard_md(scorecard_rows)

    # 3. Appendix 11-column tables + Decomposition (using metrics_core.py for 7d pairs)
    box_meta = {b.box_id: b for b in site_cfg.registry.boxes}
    rob_by_key: dict[tuple[str, str], BoxRobustnessRow] = {}
    kpi_by_dev_box: dict[tuple[str, str], BoxKpiRow] = {}
    waterfall_map: dict[str, Any] = {}

    if disjoint_7d:
        eng_df = _store_to_engine_box_df(box_det_df, da_from, da_to, db_from, db_to)
        pseudo_period = _make_7d_period_window(da_from, da_to, db_from, db_to)
        rob_rows = compute_box_robustness(eng_df, pseudo_period, site_cfg)
        rob_by_key = {(r.device, r.box_id): r for r in rob_rows}
        rob_map = {k: v.robust for k, v in rob_by_key.items()}
        kpi_rows, _ = compute_box_kpi_rows(eng_df, site_cfg, robustness_map=rob_map)
        kpi_by_dev_box = {(r.device, r.box_id): r for r in kpi_rows}
        waterfall_map = compute_movers_and_waterfall(eng_df, kpi_rows, site_cfg)

    rows_by_dev: dict[str, list[dict[str, Any]]] = {"mob": [], "pc": []}
    total_row_by_dev: dict[str, dict[str, Any]] = {}
    markdown_by_dev: dict[str, str] = {}
    footnotes_by_dev: dict[str, list[str]] = {}
    decomposition_out: dict[str, dict[str, Any]] = {}
    uv_by_dev_box: dict[tuple[str, str], float] = {}
    raw_spikes: list[dict[str, Any]] = []

    for dev in _DEVICES:
        order_attr = "display_order_pc" if dev == "pc" else "display_order_mob"
        ordered_boxes = sorted(site_cfg.registry.boxes, key=lambda b: getattr(b, order_attr))
        det_dev = box_det_df[box_det_df["device"] == dev]
        fn_counter = 0

        if disjoint_7d:
            wf = waterfall_map[dev]
            total_contrib_pp = wf.total_contrib_pp
            box_ids_order = [b.box_id for b in ordered_boxes]
            cd_kpi = kpi_by_dev_box.get((dev, "cross_device_known"))
            if cd_kpi is not None and cd_kpi.show_in_kpi_table:
                box_ids_order.append("cross_device_known")

            for bid in box_ids_order:
                kpi = kpi_by_dev_box[(dev, bid)]
                rob = rob_by_key.get((dev, bid))
                meta = box_meta.get(bid)
                display_label = (
                    _clean_box_label(bid, meta.display_name, meta.short_name)
                    if meta is not None
                    else "Cross-device (đã biết)"
                )
                uv_by_dev_box[(dev, bid)] = float(kpi.user_box_days_view_per_day)

                lopo_wow = (
                    rob.leave_one_pair_out_wow_pct
                    if (rob is not None and kpi.eligible_for_wow)
                    else None
                )
                (
                    dir_label,
                    dom_share_pct,
                    fail_reasons,
                    rob_summary_vi,
                ) = _build_robustness_diagnostics(
                    rob,
                    kpi.click_wow_pct,
                    kpi.eligible_for_wow,
                    lopo_wow,
                    kpi.robust,
                    kpi.click_w1,
                    kpi.click_w2,
                )

                footnote_ref: Optional[str] = None
                footnote_text: Optional[str] = None
                if not kpi.eligible_for_wow:
                    robust_cell = "Chưa đủ ngưỡng"
                elif kpi.robust is True and rob is not None and kpi.click_wow_pct is not None:
                    is_up = kpi.click_wow_pct > 0.0
                    c_days = rob.days_up if is_up else rob.days_down
                    robust_cell = f"Bền ({'tăng' if is_up else 'giảm'} {c_days}/7)"
                elif rob is not None and kpi.click_wow_pct is not None:
                    is_up = kpi.click_wow_pct > 0.0
                    c_days = rob.days_up if is_up else rob.days_down
                    dir_word = "tăng" if is_up else "giảm"
                    short_wd = _WEEKDAY_SHORT_VI.get(rob.dominant_weekday_vi, rob.dominant_weekday_vi)
                    needs_fn = ("flip_sign" in fail_reasons) or ("loses_half_magnitude" in fail_reasons)
                    if needs_fn:
                        fn_counter += 1
                        footnote_ref = f"(*{fn_counter})"
                        if c_days >= 5:
                            robust_cell = f"Chưa bền ({dir_word} {c_days}/7) — do {short_wd} {footnote_ref}"
                        else:
                            robust_cell = f"Chưa bền — do {short_wd} {footnote_ref}"
                        vn_d2 = _short_date_vn(rob.dominant_w2_date)
                        if "flip_sign" in fail_reasons and lopo_wow is not None:
                            footnote_text = (
                                f"{footnote_ref} {display_label}: bỏ {rob.dominant_weekday_vi} ({vn_d2}) "
                                f"đảo chiều còn {format_signed_pct(lopo_wow)}."
                            )
                        elif "loses_half_magnitude" in fail_reasons and lopo_wow is not None:
                            footnote_text = (
                                f"{footnote_ref} {display_label}: bỏ {rob.dominant_weekday_vi} ({vn_d2}) "
                                f"còn {format_signed_pct(lopo_wow)} (hụt quá nửa mức {format_signed_pct(kpi.click_wow_pct)})."
                            )
                        else:
                            footnote_text = (
                                f"{footnote_ref} {display_label}: bỏ {rob.dominant_weekday_vi} ({vn_d2}) "
                                "không đủ dữ liệu đối chứng."
                            )
                    else:
                        robust_cell = f"Chưa bền ({dir_word} {c_days}/7)"
                else:
                    robust_cell = "Chưa bền"

                row_dict = {
                    "box_id": bid,
                    "display_name": kpi.display_name,
                    "display_label": display_label,
                    "source_type": meta.source_type if meta is not None else "cross_device",
                    "views_per_day": kpi.view_per_day,
                    "view_share_pct": kpi.view_share_pct,
                    "clicks_per_day": kpi.click_per_day,
                    "click_per_day_a": kpi.click_w1 / 7.0,
                    "click_per_day_b": kpi.click_w2 / 7.0,
                    "click_per_day_delta": (kpi.click_w2 - kpi.click_w1) / 7.0,
                    "click_wow_pct": kpi.click_wow_pct,
                    "ctr_pct": kpi.ctr_pct,
                    "ctp_pct": kpi.ctp_pct,
                    "ctp_wow_pct": kpi.ctp_wow_pct,
                    "exit_view_pct": kpi.exit_view_pct,
                    "contrib_pp": kpi.contrib_pp,
                    "eligible_for_wow": kpi.eligible_for_wow,
                    "robust": kpi.robust,
                    "leave_one_pair_out_wow_pct": lopo_wow,
                    "direction_days_label": dir_label,
                    "dominant_day_label": rob.dominant_day_label if rob is not None else None,
                    "dominant_w2_date": rob.dominant_w2_date if rob is not None else None,
                    "dominant_share_of_net_delta_pct": dom_share_pct,
                    "robust_fail_reasons": fail_reasons,
                    "robust_summary_vi": rob_summary_vi,
                    "robust_cell": robust_cell,
                    "footnote_ref": footnote_ref,
                    "footnote_text": footnote_text,
                }
                rows_by_dev[dev].append(row_dict)

                # Collect single-day spike anomalies
                if (
                    kpi.eligible_for_wow
                    and kpi.robust is False
                    and rob is not None
                    and (
                        (dom_share_pct is not None and dom_share_pct >= 50.0)
                        or ("flip_sign" in fail_reasons)
                        or ("loses_half_magnitude" in fail_reasons)
                    )
                ):
                    raw_spikes.append(
                        {
                            "device": dev,
                            "box_id": bid,
                            "display_label": display_label,
                            "click_wow_pct": kpi.click_wow_pct,
                            "contrib_pp": kpi.contrib_pp,
                            "dominant_day_label": rob.dominant_day_label,
                            "dominant_w2_date": rob.dominant_w2_date,
                            "dominant_share_of_net_delta_pct": dom_share_pct,
                            "leave_one_pair_out_wow_pct": lopo_wow,
                            "robust_fail_reasons": fail_reasons,
                            "robust_summary_vi": rob_summary_vi,
                        }
                    )

            def _compact_mover(m: Any) -> dict[str, Any]:
                m_meta = box_meta.get(m.box_id)
                return {
                    "box_id": m.box_id,
                    "display_label": (
                        _clean_box_label(m.box_id, m_meta.display_name, m_meta.short_name)
                        if m_meta is not None
                        else m.display_name
                    ),
                    "contrib_pp": m.contrib_pp,
                    "click_wow_pct": m.click_wow_pct,
                    "robust": m.robust,
                }

            sc = scorecard_by_dev[dev]
            decomposition_out[dev] = {
                "total_detail_click_wow_pct": sc["detail_clicks_wow_pct"],
                "total_detail_click_per_day_delta": sc["detail_clicks_delta_per_day"],
                "total_contrib_pp": wf.total_contrib_pp,
                "cross_device_contrib_pp": wf.cross_device_contrib_pp,
                "unmapped_contrib_pp": wf.unmapped_contrib_pp,
                "positive_movers": [_compact_mover(m) for m in wf.positive_movers],
                "negative_movers": [_compact_mover(m) for m in wf.negative_movers],
                "stable_box_ids": [m.box_id for m in wf.stable],
            }
        else:
            # Non-7d period fallback using direct store aggregation
            det_a = det_dev[(det_dev["date"] >= a_from_s) & (det_dev["date"] <= a_to_s)]
            det_b = det_dev[(det_dev["date"] >= b_from_s) & (det_dev["date"] <= b_to_s)]
            tot_v_ab = float(det_a["views"].sum()) + float(det_b["views"].sum())
            tot_c_pd_a = float(det_a["clicks"].sum()) / float(n_days_a)
            vol_cfg = site_cfg.thresholds.min_volume_for_wow[dev]
            min_abs_pp = float(site_cfg.thresholds.mover_min_abs_contrib_pp)
            pos_list: list[dict[str, Any]] = []
            neg_list: list[dict[str, Any]] = []
            stable_ids: list[str] = []

            for box in ordered_boxes:
                sub = det_dev[det_dev["table_bucket"] == box.table_bucket]
                sub_a = sub[(sub["date"] >= a_from_s) & (sub["date"] <= a_to_s)]
                sub_b = sub[(sub["date"] >= b_from_s) & (sub["date"] <= b_to_s)]
                sub_ab = pd.concat([sub_a, sub_b], ignore_index=True)

                v_a, v_b = float(sub_a["views"].sum()), float(sub_b["views"].sum())
                c_a, c_b = float(sub_a["clicks"].sum()), float(sub_b["clicks"].sum())
                uv_a, uv_b = float(sub_a["user_views"].sum()), float(sub_b["user_views"].sum())
                uc_a, uc_b = float(sub_a["user_clicks"].sum()), float(sub_b["user_clicks"].sum())

                cpd_a = c_a / float(n_days_a)
                cpd_b = c_b / float(n_days_b)
                cpd_comb = (c_a + c_b) / float(n_days_a + n_days_b)
                v_pd_comb = (v_a + v_b) / float(n_days_a + n_days_b)
                uv_by_dev_box[(dev, box.box_id)] = (uv_a + uv_b) / float(n_days_a + n_days_b)

                days_present = int(sub_ab["date"].nunique()) if not sub_ab.empty else 0
                has_full = box.allow_partial_days or (days_present >= len(expected_union))
                eligible = bool(
                    has_full
                    and cpd_comb >= float(vol_cfg.min_click_per_day)
                    and c_a >= float(vol_cfg.min_click_per_day) * float(n_days_a)
                    and c_a > 0.0
                )
                ctp_a = safe_div(uc_a, uv_a, scale=100.0)
                ctp_b = safe_div(uc_b, uv_b, scale=100.0)
                c_wow = pct_change(cpd_a, cpd_b) if eligible else None
                ctp_wow = pct_change(ctp_a, ctp_b) if eligible else None
                contrib_pp = safe_div(cpd_b - cpd_a, tot_c_pd_a, scale=100.0) or 0.0
                display_label = _clean_box_label(box.box_id, box.display_name, box.short_name)

                rows_by_dev[dev].append(
                    {
                        "box_id": box.box_id,
                        "display_name": box.display_name,
                        "display_label": display_label,
                        "source_type": box.source_type,
                        "views_per_day": v_pd_comb,
                        "view_share_pct": safe_div(v_a + v_b, tot_v_ab, scale=100.0),
                        "clicks_per_day": cpd_comb,
                        "click_per_day_a": cpd_a,
                        "click_per_day_b": cpd_b,
                        "click_per_day_delta": cpd_b - cpd_a,
                        "click_wow_pct": c_wow,
                        "ctr_pct": safe_div(c_a + c_b, v_a + v_b, scale=100.0),
                        "ctp_pct": safe_div(uc_a + uc_b, uv_a + uv_b, scale=100.0),
                        "ctp_wow_pct": ctp_wow,
                        "exit_view_pct": _weighted_exit_view_pct(sub_ab),
                        "contrib_pp": contrib_pp,
                        "eligible_for_wow": eligible,
                        "robust": None,
                        "leave_one_pair_out_wow_pct": None,
                        "direction_days_label": None,
                        "dominant_day_label": None,
                        "dominant_w2_date": None,
                        "dominant_share_of_net_delta_pct": None,
                        "robust_fail_reasons": [],
                        "robust_summary_vi": None,
                        "robust_cell": "Chưa đủ ngưỡng" if not eligible else "—",
                        "footnote_ref": None,
                        "footnote_text": None,
                    }
                )
                mover_item = {
                    "box_id": box.box_id,
                    "display_label": display_label,
                    "contrib_pp": contrib_pp,
                    "click_wow_pct": c_wow,
                    "robust": None,
                }
                if eligible and contrib_pp >= min_abs_pp:
                    pos_list.append(mover_item)
                elif eligible and contrib_pp <= -min_abs_pp:
                    neg_list.append(mover_item)
                else:
                    stable_ids.append(box.box_id)

            sc = scorecard_by_dev[dev]
            total_contrib_pp = sc["detail_clicks_wow_pct"]
            decomposition_out[dev] = {
                "total_detail_click_wow_pct": sc["detail_clicks_wow_pct"],
                "total_detail_click_per_day_delta": sc["detail_clicks_delta_per_day"],
                "total_contrib_pp": total_contrib_pp,
                "cross_device_contrib_pp": 0.0,
                "unmapped_contrib_pp": 0.0,
                "positive_movers": pos_list,
                "negative_movers": neg_list,
                "stable_box_ids": stable_ids,
            }

        total_row = _compute_total_detail_row(
            det_dev, a_from_s, a_to_s, b_from_s, b_to_s, n_days_a, n_days_b, total_contrib_pp
        )
        total_row_by_dev[dev] = total_row
        md_tbl, fn_list = _render_appendix_table_md(rows_by_dev[dev], total_row)
        markdown_by_dev[dev] = md_tbl
        footnotes_by_dev[dev] = fn_list

    # 4. Anomalies to investigate
    # 4a. Mark cross_platform_same_day on single_day_spikes
    dates_by_dev: dict[str, set[str]] = {"mob": set(), "pc": set()}
    for sp in raw_spikes:
        if sp.get("dominant_w2_date"):
            dates_by_dev[sp["device"]].add(str(sp["dominant_w2_date"]))
    for sp in raw_spikes:
        other_dev = "pc" if sp["device"] == "mob" else "mob"
        sp["cross_platform_same_day"] = bool(
            sp.get("dominant_w2_date") and str(sp["dominant_w2_date"]) in dates_by_dev[other_dev]
        )

    # 4b. Platform divergence
    pc_wow = scorecard_by_dev["pc"]["detail_clicks_wow_pct"]
    mob_wow = scorecard_by_dev["mob"]["detail_clicks_wow_pct"]
    spread_pp = (pc_wow - mob_wow) if (pc_wow is not None and mob_wow is not None) else None
    divergence_detected = bool(
        pc_wow is not None
        and mob_wow is not None
        and (pc_wow * mob_wow < 0.0)
        and abs(pc_wow - mob_wow) >= float(site_cfg.thresholds.material_wow_pct)
    )
    platform_divergence = {
        "detected": divergence_detected,
        "pc_click_wow_pct": pc_wow,
        "mob_click_wow_pct": mob_wow,
        "spread_pp": spread_pp,
        "summary_vi": (
            f"Phân kỳ rõ giữa hai nền tảng: PC {format_signed_pct(pc_wow)} trong khi Mobile {format_signed_pct(mob_wow)}."
            if divergence_detected
            else "Hai nền tảng không phân kỳ ngược chiều vượt ngưỡng đáng kể."
        ),
    }

    # 4c. Structural gaps & Opportunity Sizing
    structural_gaps = _compute_opportunity_sizing(rows_by_dev, uv_by_dev_box, site_cfg)

    # 4d. ALG self-critique hint (compare alg vs btv vs stream vs site PV)
    alg_self_critique: dict[str, dict[str, Any]] = {}
    for dev in _DEVICES:
        dev_rows = rows_by_dev[dev]
        group_wow: dict[str, Optional[float]] = {}
        for stype in ("alg", "btv", "stream"):
            c_a_sum = sum(float(r["click_per_day_a"] or 0.0) for r in dev_rows if r["source_type"] == stype)
            c_b_sum = sum(float(r["click_per_day_b"] or 0.0) for r in dev_rows if r["source_type"] == stype)
            group_wow[stype] = pct_change(c_a_sum, c_b_sum) if c_a_sum > 0.0 else None

        pv_wow_dev = scorecard_by_dev[dev]["pv_wow_pct"]
        alg_w = group_wow["alg"]
        btv_w = group_wow["btv"]
        stream_w = group_wow["stream"]
        both_down = bool(alg_w is not None and btv_w is not None and alg_w < 0.0 and btv_w < 0.0)
        if both_down:
            hint_vi = (
                f"Trên {_DEVICE_LABELS_VI[dev]}, cả nhóm ALG ({_fmt_opt_signed_pct(alg_w)}) "
                f"lẫn nhóm BTV ({_fmt_opt_signed_pct(btv_w)}) đều giảm "
                f"(Stream {_fmt_opt_signed_pct(stream_w)}, PV nền {_fmt_opt_signed_pct(pv_wow_dev)}); "
                "KHÔNG quy kết nguyên nhân suy giảm riêng cho thuật toán ALG."
            )
        else:
            hint_vi = (
                f"Trên {_DEVICE_LABELS_VI[dev]}, biến động nhóm ALG {_fmt_opt_signed_pct(alg_w)}, "
                f"BTV {_fmt_opt_signed_pct(btv_w)}, Stream {_fmt_opt_signed_pct(stream_w)}, "
                f"PV nền {_fmt_opt_signed_pct(pv_wow_dev)}."
            )
        alg_self_critique[dev] = {
            "alg_click_wow_pct": alg_w,
            "btv_click_wow_pct": btv_w,
            "stream_click_wow_pct": stream_w,
            "site_pv_wow_pct": pv_wow_dev,
            "both_btv_and_alg_down": both_down,
            "hint_vi": hint_vi,
        }

    data = sanitize_json_value(
        {
            "coverage_and_warnings": coverage_and_warnings,
            "baseline_scorecard": {
                "rows": scorecard_rows,
                "scorecard_markdown": scorecard_markdown,
            },
            "appendix_tables": {
                "rows_mob": rows_by_dev["mob"],
                "rows_pc": rows_by_dev["pc"],
                "total_row_mob": total_row_by_dev["mob"],
                "total_row_pc": total_row_by_dev["pc"],
                "markdown_mob": markdown_by_dev["mob"],
                "markdown_pc": markdown_by_dev["pc"],
                "footnotes_mob": footnotes_by_dev["mob"],
                "footnotes_pc": footnotes_by_dev["pc"],
            },
            "decomposition": decomposition_out,
            "anomalies_to_investigate": {
                "single_day_spikes": raw_spikes,
                "platform_divergence": platform_divergence,
                "structural_gaps_and_opportunity_sizing": structural_gaps,
                "alg_self_critique_hint": alg_self_critique,
            },
        }
    )

    caveats = get_standard_caveats(extra=warnings_vi)
    return _finalize(
        ToolResult(
            status="ok",
            call_id=call_id,
            tool="build_weekly_snapshot",
            params=params,
            data=data,
            definitions=definitions,
            caveats=caveats,
            row_count=len(rows_by_dev["mob"]) + len(rows_by_dev["pc"]),
            truncated=False,
        ),
        ledger,
    )
