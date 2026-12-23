"""Active deterministic KPI metrics core shared by toolkit tools (compare, decompose, snapshot).

Contains the 3 canonical metric engines extracted from legacy analytics/engine.py:
  1. compute_box_kpi_rows
  2. compute_box_robustness
  3. compute_movers_and_waterfall
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal, Optional

import pandas as pd

from report_agent.data.local_provider import build_detail_mask
from report_agent.formatting import pct_change, safe_div, to_py_float, to_py_int
from report_agent.period import WEEKDAY_NAMES_VI
from report_agent.schemas import (
    BoxKpiRow,
    BoxRobustnessRow,
    DeviceMoversSummary,
    MoverGroupEntry,
    PeriodWindow,
    RatingOverride,
    SiteConfig,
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
    """Run deterministic 2-tier box classification on unrounded floats."""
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

    if view_14d > 0.0 and not sub_df.empty:
        evr_weighted = float((sub_df["Exit View Rate"] * sub_df["Total View"]).sum())
        exit_view_pct = safe_div(evr_weighted, view_14d, scale=100.0)
    else:
        exit_view_pct = None
    mean_evr = _col_mean(sub_df, "Exit View Rate")
    exit_view_pct_legacy = (mean_evr * 100.0) if mean_evr is not None else None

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
    """Compute the KPI rows for PC and Mobile (registered boxes + cross_device_known)."""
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
