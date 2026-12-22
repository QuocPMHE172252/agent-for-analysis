"""Period comparison and change decomposition wrapping analytics.engine formulas."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union

import pandas as pd

from report_agent.analytics.engine import (
    compute_box_kpi_rows,
    compute_box_robustness,
    compute_movers_and_waterfall,
)
from report_agent.data.local_provider import load_site_config
from report_agent.formatting import pct_change, safe_div
from report_agent.schemas import BoxRobustnessRow, PeriodLabels, PeriodWindow, SiteConfig
from report_agent.store.repository import load_box_daily, load_site_daily
from report_agent.toolkit.envelope import (
    ToolLedger,
    ToolResult,
    get_standard_caveats,
    sanitize_json_value,
)

_DEFAULT_SITES_DIR = Path(__file__).resolve().parents[3] / "knowledge" / "sites"
_DEVICES: tuple[str, ...] = ("pc", "mob")

_ALLOWED_BOX_METRICS: frozenset[str] = frozenset(
    {
        "views",
        "views_per_day",
        "clicks",
        "clicks_per_day",
        "user_views_per_day",
        "ctr_pct",
        "ctp_pct",
        "exit_view_pct",
        "click_depth",
        "ctr_pp",
        "ctp_pp",
        "exit_view_pp",
    }
)

_ALLOWED_DEVICE_METRICS: frozenset[str] = frozenset(
    {
        "views",
        "views_per_day",
        "clicks",
        "clicks_per_day",
        "ctr_pct",
        "ctr_pp",
    }
)

_ALLOWED_SITE_METRICS: frozenset[str] = frozenset(
    {
        "pageviews",
        "pageviews_per_day",
        "users",
        "users_per_day",
        "duration_sec",
    }
)


def _finalize(result: ToolResult, ledger: Optional[ToolLedger]) -> ToolResult:
    if ledger is not None:
        ledger.record(result)
    return result


def _parse_iso_date(val: Union[str, date], label: str) -> date:
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text:
        raise ValueError(f"Thiếu ngày cho tham số '{label}'.")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Ngày '{label}' không đúng định dạng YYYY-MM-DD: {val!r}.") from exc


def _resolve_site_config(
    site_id: str,
    *,
    site_config_path: Optional[Union[Path, str]] = None,
) -> SiteConfig:
    cfg_path = (
        Path(site_config_path)
        if site_config_path is not None
        else (_DEFAULT_SITES_DIR / f"{site_id}.yaml")
    )
    if not cfg_path.exists():
        raise FileNotFoundError(f"Không tìm thấy cấu hình site: {cfg_path}")
    return load_site_config(cfg_path)


def _make_7d_period_window(a_from: date, a_to: date, b_from: date, b_to: date) -> PeriodWindow:
    return PeriodWindow(
        start_date=a_from,
        end_date=b_to,
        w1_start=a_from,
        w1_end=a_to,
        w2_start=b_from,
        w2_end=b_to,
        labels=PeriodLabels(
            w1_label=f"{a_from:%d/%m}–{a_to:%d/%m}",
            w2_label=f"{b_from:%d/%m}–{b_to:%d/%m}",
            full_label=f"{a_from:%d/%m}–{b_to:%d/%m/%Y}",
            slug=f"{a_from:%Y%m%d}_{b_to:%Y%m%d}",
        ),
    )


def _date_span_set(d_from: date, d_to: date) -> set[date]:
    days = (d_to - d_from).days + 1
    return {d_from + timedelta(days=i) for i in range(days)}


def _store_to_engine_box_df(
    box_daily_df: pd.DataFrame,
    a_from: date,
    a_to: date,
    b_from: date,
    b_to: date,
) -> pd.DataFrame:
    """Convert store box_daily rows for periods A (week_index=1) & B (week_index=2) to engine schema."""
    a_from_s, a_to_s = a_from.isoformat(), a_to.isoformat()
    b_from_s, b_to_s = b_from.isoformat(), b_to.isoformat()

    part_a = box_daily_df[(box_daily_df["date"] >= a_from_s) & (box_daily_df["date"] <= a_to_s)].copy()
    part_a["week_index"] = 1
    part_b = box_daily_df[(box_daily_df["date"] >= b_from_s) & (box_daily_df["date"] <= b_to_s)].copy()
    part_b["week_index"] = 2

    combined = pd.concat([part_a, part_b], ignore_index=True)
    if combined.empty:
        return pd.DataFrame(
            columns=[
                "Box Name",
                "Type",
                "date_dt",
                "table_bucket",
                "chart3_group",
                "Total View",
                "Total User View",
                "Total Click",
                "Total User Click",
                "user_box_days_view",
                "user_box_days_click",
                "Exit View Rate",
                "Click Depth Avg",
                "week_index",
            ]
        )

    return pd.DataFrame(
        {
            "Box Name": combined["box_name_raw"].astype(str),
            "Type": combined["device"].astype(str),
            "date_dt": combined["date"].map(lambda s: date.fromisoformat(str(s))),
            "table_bucket": combined["table_bucket"].astype(str),
            "chart3_group": combined["chart3_group"].astype(str),
            "Total View": combined["views"].astype(float),
            "Total User View": combined["user_views"].astype(float),
            "Total Click": combined["clicks"].astype(float),
            "Total User Click": combined["user_clicks"].astype(float),
            "user_box_days_view": combined["user_views"].astype(float),
            "user_box_days_click": combined["user_clicks"].astype(float),
            "Exit View Rate": combined["exit_view_rate"].astype(float),
            "Click Depth Avg": combined["click_depth_avg"].astype(float),
            "week_index": combined["week_index"].astype(int),
        }
    )


def _weighted_exit_view_pct(df: pd.DataFrame) -> Optional[float]:
    if df.empty:
        return None
    views = float(df["views"].sum())
    if views <= 0.0:
        return None
    weighted = float((df["exit_view_rate"] * df["views"]).sum())
    return safe_div(weighted, views, scale=100.0)


def _weighted_click_depth(df: pd.DataFrame, min_clicks_for_depth: int) -> Optional[float]:
    if df.empty:
        return None
    total_clicks = float(df["clicks"].sum())
    if total_clicks < float(min_clicks_for_depth):
        return None
    pos = df[df["clicks"] > 0.0]
    pos_sum = float(pos["clicks"].sum())
    if pos_sum <= 0.0:
        return None
    weighted = float((pos["click_depth_avg"] * pos["clicks"]).sum())
    return safe_div(weighted, pos_sum)


def _compute_box_period_stats(
    df: pd.DataFrame,
    n_days: int,
    min_clicks_for_depth: int,
) -> dict[str, Optional[float]]:
    views = float(df["views"].sum()) if not df.empty else 0.0
    clicks = float(df["clicks"].sum()) if not df.empty else 0.0
    uv = float(df["user_views"].sum()) if not df.empty else 0.0
    uc = float(df["user_clicks"].sum()) if not df.empty else 0.0
    denom = float(n_days)
    return {
        "views": views,
        "views_per_day": views / denom,
        "clicks": clicks,
        "clicks_per_day": clicks / denom,
        "user_views_per_day": uv / denom,
        "ctr_pct": safe_div(clicks, views, scale=100.0),
        "ctp_pct": safe_div(uc, uv, scale=100.0),
        "exit_view_pct": _weighted_exit_view_pct(df),
        "click_depth": _weighted_click_depth(df, min_clicks_for_depth),
    }


def _diff_opt(b_val: Optional[float], a_val: Optional[float]) -> Optional[float]:
    if b_val is None or a_val is None:
        return None
    return float(b_val - a_val)


def _filter_metric_dict(d: dict[str, Any], allowed: Optional[set[str]]) -> dict[str, Any]:
    if allowed is None:
        return d
    return {k: v for k, v in d.items() if k in allowed}


def compare_periods(
    site_id: str,
    a_from: Union[str, date],
    a_to: Union[str, date],
    b_from: Union[str, date],
    b_to: Union[str, date],
    *,
    metrics: Optional[Sequence[str]] = None,
    group_by: Literal["box", "device", "site"] = "box",
    device: Optional[Literal["pc", "mob"]] = None,
    box_ids: Optional[Sequence[str]] = None,
    ledger: Optional[ToolLedger] = None,
    store_root: Optional[Union[Path, str]] = None,
    site_config_path: Optional[Union[Path, str]] = None,
) -> ToolResult:
    """Compare two arbitrary date ranges on the CSV store using engine.py formulas and thresholds."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    params = {
        "site_id": site_id,
        "a_from": str(a_from),
        "a_to": str(a_to),
        "b_from": str(b_from),
        "b_to": str(b_to),
        "metrics": list(metrics) if metrics is not None else None,
        "group_by": group_by,
        "device": device,
        "box_ids": list(box_ids) if box_ids is not None else None,
    }
    definitions = [
        "click_wow_pct = (clicks_per_day_B - clicks_per_day_A) / clicks_per_day_A * 100 (null/n/m nếu !eligible_for_wow).",
        "ctr_pct (combined) = (clicks_A + clicks_B) / (views_A + views_B) * 100 (khớp facts.json ctr.full).",
        "ctp_pct = sum(user_clicks) / sum(user_views) * 100 (user-box-days).",
        "view_share_pct = views_box_AB / total_detail_views_device_AB * 100 (tỷ trọng view của box trên tổng view Detail cùng thiết bị).",
        "eligible_for_wow áp dụng ngưỡng site_config.thresholds.min_volume_for_wow.",
        "robust chỉ tính khi cả 2 kỳ dài đúng 7 ngày (bọc compute_box_robustness của engine.py).",
    ]
    caveats = get_standard_caveats()

    try:
        da_from = _parse_iso_date(a_from, "a_from")
        da_to = _parse_iso_date(a_to, "a_to")
        db_from = _parse_iso_date(b_from, "b_from")
        db_to = _parse_iso_date(b_to, "b_to")
        if da_from > da_to:
            raise ValueError(f"Khoảng A không hợp lệ: a_from ({da_from}) > a_to ({da_to}).")
        if db_from > db_to:
            raise ValueError(f"Khoảng B không hợp lệ: b_from ({db_from}) > b_to ({db_to}).")
        if group_by not in {"box", "device", "site"}:
            raise ValueError(f"group_by không hợp lệ: {group_by!r} (chỉ hỗ trợ 'box', 'device', 'site').")
        if device is not None and device not in _DEVICES:
            raise ValueError(f"device không hợp lệ: {device!r} (chỉ hỗ trợ 'pc', 'mob').")

        metric_filter: Optional[set[str]] = None
        if metrics is not None:
            requested = [str(m).strip() for m in metrics if str(m).strip()]
            allowed_set = (
                _ALLOWED_BOX_METRICS
                if group_by == "box"
                else (_ALLOWED_DEVICE_METRICS if group_by == "device" else _ALLOWED_SITE_METRICS)
            )
            bad = sorted(set(requested) - allowed_set)
            if bad:
                raise ValueError(
                    f"metrics không hợp lệ cho group_by='{group_by}': {bad}. Hỗ trợ: {sorted(allowed_set)}."
                )
            metric_filter = set(requested)

        site_cfg = _resolve_site_config(site_id, site_config_path=site_config_path)
    except (FileNotFoundError, ValueError) as exc:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="compare_periods",
                params=params,
                error=str(exc),
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    n_days_a = (da_to - da_from).days + 1
    n_days_b = (db_to - db_from).days + 1
    expected_union_days = len(_date_span_set(da_from, da_to) | _date_span_set(db_from, db_to))
    is_7d_pair = n_days_a == 7 and n_days_b == 7
    devices_to_run = [device] if device is not None else list(_DEVICES)

    a_from_s, a_to_s = da_from.isoformat(), da_to.isoformat()
    b_from_s, b_to_s = db_from.isoformat(), db_to.isoformat()

    rows_out: list[dict[str, Any]] = []

    try:
        if group_by == "site":
            site_df = load_site_daily(site_id, include_others=False, store_root=store_root)
            for dev in devices_to_run:
                s_dev = site_df[site_df["device"] == dev]
                s_a = s_dev[(s_dev["date"] >= a_from_s) & (s_dev["date"] <= a_to_s)]
                s_b = s_dev[(s_dev["date"] >= b_from_s) & (s_dev["date"] <= b_to_s)]

                pv_a = float(s_a["pageviews"].sum())
                pv_b = float(s_b["pageviews"].sum())
                u_a = float(s_a["users"].sum())
                u_b = float(s_b["users"].sum())
                dur_a = float(s_a["duration_sec"].mean()) if not s_a.empty else None
                dur_b = float(s_b["duration_sec"].mean()) if not s_b.empty else None

                pa = {
                    "pageviews": pv_a,
                    "pageviews_per_day": pv_a / float(n_days_a),
                    "users": u_a,
                    "users_per_day": u_a / float(n_days_a),
                    "duration_sec": dur_a,
                }
                pb = {
                    "pageviews": pv_b,
                    "pageviews_per_day": pv_b / float(n_days_b),
                    "users": u_b,
                    "users_per_day": u_b / float(n_days_b),
                    "duration_sec": dur_b,
                }
                delta = {
                    "pageviews": pv_b - pv_a,
                    "pageviews_per_day": pb["pageviews_per_day"] - pa["pageviews_per_day"],
                    "users": u_b - u_a,
                    "users_per_day": pb["users_per_day"] - pa["users_per_day"],
                    "duration_sec": _diff_opt(dur_b, dur_a),
                }
                delta_pct = {
                    "pageviews_per_day": pct_change(pa["pageviews_per_day"], pb["pageviews_per_day"]),
                    "users_per_day": pct_change(pa["users_per_day"], pb["users_per_day"]),
                    "duration_sec": pct_change(dur_a, dur_b),
                }
                rows_out.append(
                    {
                        "device": dev,
                        "period_a": _filter_metric_dict(pa, metric_filter),
                        "period_b": _filter_metric_dict(pb, metric_filter),
                        "delta": _filter_metric_dict(delta, metric_filter),
                        "delta_pct": _filter_metric_dict(delta_pct, metric_filter),
                    }
                )
        else:
            box_df = load_box_daily(site_id, detail_only=True, store_root=store_root)
            if group_by == "device":
                for dev in devices_to_run:
                    b_dev = box_df[box_df["device"] == dev]
                    b_a = b_dev[(b_dev["date"] >= a_from_s) & (b_dev["date"] <= a_to_s)]
                    b_b = b_dev[(b_dev["date"] >= b_from_s) & (b_dev["date"] <= b_to_s)]
                    b_ab = pd.concat([b_a, b_b], ignore_index=True)

                    v_a = float(b_a["views"].sum())
                    v_b = float(b_b["views"].sum())
                    c_a = float(b_a["clicks"].sum())
                    c_b = float(b_b["clicks"].sum())
                    ctr_a = safe_div(c_a, v_a, scale=100.0)
                    ctr_b = safe_div(c_b, v_b, scale=100.0)
                    ctr_comb = safe_div(c_a + c_b, v_a + v_b, scale=100.0)

                    pa = {
                        "views": v_a,
                        "views_per_day": v_a / float(n_days_a),
                        "clicks": c_a,
                        "clicks_per_day": c_a / float(n_days_a),
                        "ctr_pct": ctr_a,
                    }
                    pb = {
                        "views": v_b,
                        "views_per_day": v_b / float(n_days_b),
                        "clicks": c_b,
                        "clicks_per_day": c_b / float(n_days_b),
                        "ctr_pct": ctr_b,
                    }
                    comb = {
                        "views": v_a + v_b,
                        "views_per_day": (v_a + v_b) / float(n_days_a + n_days_b),
                        "clicks": c_a + c_b,
                        "clicks_per_day": (c_a + c_b) / float(n_days_a + n_days_b),
                        "ctr_pct": ctr_comb,
                    }
                    delta = {
                        "views": v_b - v_a,
                        "views_per_day": pb["views_per_day"] - pa["views_per_day"],
                        "clicks": c_b - c_a,
                        "clicks_per_day": pb["clicks_per_day"] - pa["clicks_per_day"],
                    }
                    delta_pct = {
                        "views_per_day": pct_change(pa["views_per_day"], pb["views_per_day"]),
                        "clicks_per_day": pct_change(pa["clicks_per_day"], pb["clicks_per_day"]),
                        "ctr_pct": pct_change(ctr_a, ctr_b),
                    }
                    delta_pp = {"ctr_pp": _diff_opt(ctr_b, ctr_a)}
                    rows_out.append(
                        {
                            "device": dev,
                            "ctr_pct": ctr_comb,
                            "click_wow_pct": delta_pct["clicks_per_day"],
                            "view_wow_pct": delta_pct["views_per_day"],
                            "period_a": _filter_metric_dict(pa, metric_filter),
                            "period_b": _filter_metric_dict(pb, metric_filter),
                            "combined": _filter_metric_dict(comb, metric_filter),
                            "delta": _filter_metric_dict(delta, metric_filter),
                            "delta_pct": _filter_metric_dict(delta_pct, metric_filter),
                            "delta_pp": _filter_metric_dict(delta_pp, metric_filter),
                            "days_present": int(b_ab["date"].nunique()) if not b_ab.empty else 0,
                        }
                    )
            else:
                # group_by == "box"
                robustness_map: dict[tuple[str, str], Optional[bool]] = {}
                if is_7d_pair:
                    eng_df = _store_to_engine_box_df(box_df, da_from, da_to, db_from, db_to)
                    pseudo_period = _make_7d_period_window(da_from, da_to, db_from, db_to)
                    rob_rows = compute_box_robustness(eng_df, pseudo_period, site_cfg)
                    robustness_map = {(r.device, r.box_id): r.robust for r in rob_rows}

                box_filter = {str(b).strip() for b in box_ids} if box_ids is not None else None
                min_clicks_depth = int(site_cfg.thresholds.min_clicks_for_depth)

                for dev in devices_to_run:
                    order_attr = "display_order_pc" if dev == "pc" else "display_order_mob"
                    ordered_boxes = sorted(site_cfg.registry.boxes, key=lambda b: getattr(b, order_attr))
                    vol_cfg = site_cfg.thresholds.min_volume_for_wow[dev]
                    b_dev = box_df[box_df["device"] == dev]
                    b_dev_a = b_dev[(b_dev["date"] >= a_from_s) & (b_dev["date"] <= a_to_s)]
                    b_dev_b = b_dev[(b_dev["date"] >= b_from_s) & (b_dev["date"] <= b_to_s)]
                    total_detail_views_dev = float(b_dev_a["views"].sum()) + float(b_dev_b["views"].sum())

                    box_specs: list[tuple[str, str, str, bool]] = [
                        (b.box_id, b.display_name, b.table_bucket, b.allow_partial_days)
                        for b in ordered_boxes
                    ]
                    box_specs.append(("cross_device_known", "Cross-device (đã biết)", "cross_device_known", True))

                    for b_id, display_name, bucket, allow_partial in box_specs:
                        if box_filter is not None and b_id not in box_filter:
                            continue
                        sub = b_dev[b_dev["table_bucket"] == bucket]
                        sub_a = sub[(sub["date"] >= a_from_s) & (sub["date"] <= a_to_s)]
                        sub_b = sub[(sub["date"] >= b_from_s) & (sub["date"] <= b_to_s)]
                        sub_ab = pd.concat([sub_a, sub_b], ignore_index=True)

                        pa = _compute_box_period_stats(sub_a, n_days_a, min_clicks_depth)
                        pb = _compute_box_period_stats(sub_b, n_days_b, min_clicks_depth)
                        comb = _compute_box_period_stats(sub_ab, n_days_a + n_days_b, min_clicks_depth)
                        view_share_pct = safe_div(comb["views"], total_detail_views_dev, scale=100.0)

                        days_present = int(sub_ab["date"].nunique()) if not sub_ab.empty else 0
                        has_full_days = allow_partial or (days_present >= expected_union_days)
                        clicks_a = float(pa["clicks"] or 0.0)
                        click_per_day_comb = float(comb["clicks_per_day"] or 0.0)
                        min_click_a = (
                            float(vol_cfg.min_click_w1)
                            if n_days_a == 7
                            else float(vol_cfg.min_click_per_day) * float(n_days_a)
                        )
                        eligible_for_wow = bool(
                            has_full_days
                            and click_per_day_comb >= float(vol_cfg.min_click_per_day)
                            and clicks_a >= min_click_a
                            and clicks_a > 0.0
                        )
                        is_caution_volume = bool(
                            eligible_for_wow and click_per_day_comb < float(vol_cfg.caution_click_per_day)
                        )

                        raw_click_wow = pct_change(pa["clicks_per_day"], pb["clicks_per_day"])
                        raw_ctp_wow = pct_change(pa["ctp_pct"], pb["ctp_pct"])
                        click_wow_pct = raw_click_wow if eligible_for_wow else None
                        ctp_wow_pct = raw_ctp_wow if eligible_for_wow else None

                        delta = {
                            "views": (pb["views"] or 0.0) - (pa["views"] or 0.0),
                            "views_per_day": (pb["views_per_day"] or 0.0) - (pa["views_per_day"] or 0.0),
                            "clicks": (pb["clicks"] or 0.0) - (pa["clicks"] or 0.0),
                            "clicks_per_day": (pb["clicks_per_day"] or 0.0) - (pa["clicks_per_day"] or 0.0),
                            "user_views_per_day": (pb["user_views_per_day"] or 0.0) - (pa["user_views_per_day"] or 0.0),
                        }
                        delta_pct = {
                            "views_per_day": pct_change(pa["views_per_day"], pb["views_per_day"]),
                            "clicks_per_day": click_wow_pct,
                            "ctr_pct": pct_change(pa["ctr_pct"], pb["ctr_pct"]),
                            "ctp_pct": ctp_wow_pct,
                        }
                        delta_pp = {
                            "ctr_pp": _diff_opt(pb["ctr_pct"], pa["ctr_pct"]),
                            "ctp_pp": _diff_opt(pb["ctp_pct"], pa["ctp_pct"]),
                            "exit_view_pp": _diff_opt(pb["exit_view_pct"], pa["exit_view_pct"]),
                        }
                        is_rob = robustness_map.get((dev, b_id)) if is_7d_pair else None

                        rows_out.append(
                            {
                                "device": dev,
                                "box_id": b_id,
                                "display_name": display_name,
                                "click_wow_pct": click_wow_pct,
                                "ctr_pct": comb["ctr_pct"],
                                "ctr_a_pct": pa["ctr_pct"],
                                "ctr_b_pct": pb["ctr_pct"],
                                "ctp_pct": comb["ctp_pct"],
                                "ctp_wow_pct": ctp_wow_pct,
                                "view_share_pct": view_share_pct,
                                "click_per_day_a": pa["clicks_per_day"],
                                "click_per_day_b": pb["clicks_per_day"],
                                "click_per_day_delta": delta["clicks_per_day"],
                                "eligible_for_wow": eligible_for_wow,
                                "is_caution_volume": is_caution_volume,
                                "robust": is_rob,
                                "days_present": days_present,
                                "period_a": _filter_metric_dict(pa, metric_filter),
                                "period_b": _filter_metric_dict(pb, metric_filter),
                                "combined": _filter_metric_dict(comb, metric_filter),
                                "delta": _filter_metric_dict(delta, metric_filter),
                                "delta_pct": _filter_metric_dict(delta_pct, metric_filter),
                                "delta_pp": _filter_metric_dict(delta_pp, metric_filter),
                            }
                        )
    except FileNotFoundError as exc:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="compare_periods",
                params=params,
                error=str(exc),
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    data = sanitize_json_value(
        {
            "site_id": site_id,
            "group_by": group_by,
            "period_a": {"from": a_from_s, "to": a_to_s, "days": n_days_a},
            "period_b": {"from": b_from_s, "to": b_to_s, "days": n_days_b},
            "is_7d_pair": is_7d_pair,
            "rows": rows_out,
        }
    )
    return _finalize(
        ToolResult(
            status="ok",
            call_id=call_id,
            tool="compare_periods",
            params=params,
            data=data,
            definitions=definitions,
            caveats=caveats,
            row_count=len(rows_out),
            truncated=False,
        ),
        ledger,
    )


def _build_robustness_diagnostics(
    rob: Optional[BoxRobustnessRow],
    click_wow_pct: Optional[float],
    eligible_for_wow: bool,
    lopo_wow: Optional[float],
    robust: Optional[bool],
    click_w1: float,
    click_w2: float,
) -> tuple[Optional[str], Optional[float], list[str], Optional[str]]:
    """Build direction-aware robustness label, dominant share, fail reasons, and Vietnamese summary."""
    if rob is None:
        return None, None, [], None

    net_delta = click_w2 - click_w1
    dominant_share_of_net_delta_pct = (
        safe_div(abs(rob.dominant_click_diff), abs(net_delta), scale=100.0)
        if (rob.dominant_click_diff is not None and net_delta != 0.0)
        else None
    )

    if not eligible_for_wow:
        return "n/m", dominant_share_of_net_delta_pct, [], "Chưa đủ ngưỡng tính WoW (n/m)"

    if click_wow_pct is None or click_wow_pct == 0.0:
        summary = "Không biến động (0.00%)" if click_wow_pct == 0.0 else "n/m"
        return "n/m", dominant_share_of_net_delta_pct, [], summary

    wow = float(click_wow_pct)
    is_up = wow > 0.0
    consistent_days = rob.days_up if is_up else rob.days_down
    dir_word = "tăng" if is_up else "giảm"
    direction_days_label = (
        f"Tăng {rob.days_up}/7 ngày" if is_up else f"Giảm {rob.days_down}/7 ngày"
    )

    reasons: list[str] = []
    if lopo_wow is None:
        reasons.append("flip_sign")
    else:
        same_sign = (wow > 0.0 and lopo_wow > 0.0) or (wow < 0.0 and lopo_wow < 0.0)
        retains_magnitude = abs(lopo_wow) >= 0.5 * abs(wow)
        if not same_sign:
            reasons.append("flip_sign")
        elif not retains_magnitude:
            reasons.append("loses_half_magnitude")

    if consistent_days < 5:
        reasons.append("insufficient_consistent_days")

    if robust is True or not reasons:
        robust_summary_vi = f"Bền ({dir_word} {consistent_days}/7 ngày)"
    else:
        parts: list[str] = []
        if "insufficient_consistent_days" in reasons:
            parts.append(f"chỉ {dir_word} {consistent_days}/7 ngày")
        if "flip_sign" in reasons:
            if lopo_wow is not None:
                parts.append(f"bỏ {rob.dominant_weekday_vi} đảo chiều {lopo_wow:+.2f}%")
            else:
                parts.append(f"bỏ {rob.dominant_weekday_vi} không đủ dữ liệu đối chứng")
        elif "loses_half_magnitude" in reasons and lopo_wow is not None:
            parts.append(
                f"bỏ {rob.dominant_weekday_vi} còn {lopo_wow:+.2f}% (< 50% mức {wow:+.2f}%)"
            )
        robust_summary_vi = ("Chưa bền — " + ", ".join(parts)) if parts else "Chưa bền"

    return (
        direction_days_label,
        dominant_share_of_net_delta_pct,
        reasons,
        robust_summary_vi,
    )


def decompose_change(
    site_id: str,
    a_from: Union[str, date],
    a_to: Union[str, date],
    b_from: Union[str, date],
    b_to: Union[str, date],
    *,
    device: Literal["pc", "mob"] = "mob",
    ledger: Optional[ToolLedger] = None,
    store_root: Optional[Union[Path, str]] = None,
    site_config_path: Optional[Union[Path, str]] = None,
) -> ToolResult:
    """Decompose total Detail click change into per-box contrib_pp, click/day delta, and robustness."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    params = {
        "site_id": site_id,
        "a_from": str(a_from),
        "a_to": str(a_to),
        "b_from": str(b_from),
        "b_to": str(b_to),
        "device": device,
    }
    definitions = [
        "contrib_pp = (Click_B_box - Click_A_box) / Total_Detail_Click_A_device * 100 (quy chuẩn theo ngày nếu độ dài 2 kỳ khác nhau).",
        "Khi cả 2 kỳ dài 7 ngày (không giao nhau), bọc trực tiếp compute_box_robustness, compute_box_kpi_rows và compute_movers_and_waterfall của engine.py.",
        "leave_one_pair_out_wow_pct = Click WoW (%) sau khi loại cặp cùng-thứ có |Click_B - Click_A| lớn nhất (null nếu !eligible_for_wow).",
    ]
    caveats = get_standard_caveats()

    try:
        da_from = _parse_iso_date(a_from, "a_from")
        da_to = _parse_iso_date(a_to, "a_to")
        db_from = _parse_iso_date(b_from, "b_from")
        db_to = _parse_iso_date(b_to, "b_to")
        if da_from > da_to:
            raise ValueError(f"Khoảng A không hợp lệ: a_from ({da_from}) > a_to ({da_to}).")
        if db_from > db_to:
            raise ValueError(f"Khoảng B không hợp lệ: b_from ({db_from}) > b_to ({db_to}).")
        if device not in _DEVICES:
            raise ValueError(f"device không hợp lệ: {device!r} (chỉ hỗ trợ 'pc', 'mob').")

        site_cfg = _resolve_site_config(site_id, site_config_path=site_config_path)
        box_df = load_box_daily(site_id, detail_only=True, store_root=store_root)
    except (FileNotFoundError, ValueError) as exc:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="decompose_change",
                params=params,
                error=str(exc),
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    span_a = _date_span_set(da_from, da_to)
    span_b = _date_span_set(db_from, db_to)
    n_days_a = len(span_a)
    n_days_b = len(span_b)
    disjoint_7d = (n_days_a == 7 and n_days_b == 7 and not (span_a & span_b))
    a_from_s, a_to_s = da_from.isoformat(), da_to.isoformat()
    b_from_s, b_to_s = db_from.isoformat(), db_to.isoformat()

    dev_box_df = box_df[box_df["device"] == device]
    tot_a = float(dev_box_df.loc[(dev_box_df["date"] >= a_from_s) & (dev_box_df["date"] <= a_to_s), "clicks"].sum())
    tot_b = float(dev_box_df.loc[(dev_box_df["date"] >= b_from_s) & (dev_box_df["date"] <= b_to_s), "clicks"].sum())
    tot_per_day_a = tot_a / float(n_days_a)
    tot_per_day_b = tot_b / float(n_days_b)
    tot_click_wow_pct = pct_change(tot_per_day_a, tot_per_day_b)
    tot_click_per_day_delta = tot_per_day_b - tot_per_day_a

    movers_list: list[dict[str, Any]] = []

    if disjoint_7d:
        eng_df = _store_to_engine_box_df(box_df, da_from, da_to, db_from, db_to)
        pseudo_period = _make_7d_period_window(da_from, da_to, db_from, db_to)
        rob_rows = compute_box_robustness(eng_df, pseudo_period, site_cfg)
        rob_by_key = {(r.device, r.box_id): r for r in rob_rows}
        rob_map = {k: v.robust for k, v in rob_by_key.items()}
        kpi_rows, _ = compute_box_kpi_rows(eng_df, site_cfg, robustness_map=rob_map)
        waterfall_map = compute_movers_and_waterfall(eng_df, kpi_rows, site_cfg)
        wf = waterfall_map[device]

        dev_kpis = {r.box_id: r for r in kpi_rows if r.device == device}
        mover_group_map: dict[str, str] = {}
        for m in wf.positive_movers + wf.negative_movers + wf.stable:
            mover_group_map[m.box_id] = m.group

        for box_id, kpi in dev_kpis.items():
            rob = rob_by_key.get((device, box_id))
            lopo_wow = (
                rob.leave_one_pair_out_wow_pct
                if (rob is not None and kpi.eligible_for_wow)
                else None
            )
            (
                direction_days_label,
                dominant_share_of_net_delta_pct,
                robust_fail_reasons,
                robust_summary_vi,
            ) = _build_robustness_diagnostics(
                rob,
                kpi.click_wow_pct,
                kpi.eligible_for_wow,
                lopo_wow,
                kpi.robust,
                kpi.click_w1,
                kpi.click_w2,
            )
            movers_list.append(
                {
                    "box_id": box_id,
                    "display_name": kpi.display_name,
                    "group": mover_group_map.get(box_id, "cross_device"),
                    "contrib_pp": kpi.contrib_pp,
                    "click_per_day_a": kpi.click_w1 / 7.0,
                    "click_per_day_b": kpi.click_w2 / 7.0,
                    "click_per_day_delta": (kpi.click_w2 - kpi.click_w1) / 7.0,
                    "click_wow_pct": kpi.click_wow_pct,
                    "eligible_for_wow": kpi.eligible_for_wow,
                    "is_caution_volume": kpi.is_caution_volume,
                    "robust": kpi.robust,
                    "leave_one_pair_out_wow_pct": lopo_wow,
                    "days_up": rob.days_up if rob is not None else None,
                    "days_down": rob.days_down if rob is not None else None,
                    "days_flat": rob.days_flat if rob is not None else None,
                    "days_up_label": f"{rob.days_up}/7" if rob is not None else None,
                    "dominant_day_label": rob.dominant_day_label if rob is not None else None,
                    "dominant_click_diff": rob.dominant_click_diff if rob is not None else None,
                    "direction_days_label": direction_days_label,
                    "dominant_share_of_net_delta_pct": dominant_share_of_net_delta_pct,
                    "robust_fail_reasons": robust_fail_reasons,
                    "robust_summary_vi": robust_summary_vi,
                }
            )

        cross_device_contrib_pp = wf.cross_device_contrib_pp
        unmapped_contrib_pp = wf.unmapped_contrib_pp
        total_contrib_pp = wf.total_contrib_pp
        positive_ids = [m.box_id for m in wf.positive_movers]
        negative_ids = [m.box_id for m in wf.negative_movers]
        stable_ids = [m.box_id for m in wf.stable]
    else:
        min_abs_pp = float(site_cfg.thresholds.mover_min_abs_contrib_pp)
        vol_cfg = site_cfg.thresholds.min_volume_for_wow[device]
        expected_union_days = len(span_a | span_b)

        unm = dev_box_df[dev_box_df["table_bucket"] == "unmapped_detail"]
        unm_a = float(unm.loc[(unm["date"] >= a_from_s) & (unm["date"] <= a_to_s), "clicks"].sum()) / float(n_days_a)
        unm_b = float(unm.loc[(unm["date"] >= b_from_s) & (unm["date"] <= b_to_s), "clicks"].sum()) / float(n_days_b)
        unmapped_contrib_pp = safe_div(unm_b - unm_a, tot_per_day_a, scale=100.0) or 0.0

        cross_device_contrib_pp = 0.0
        main_contrib_sum = 0.0
        positive_ids = []
        negative_ids = []
        stable_ids = []

        order_attr = "display_order_pc" if device == "pc" else "display_order_mob"
        box_specs = [
            (b.box_id, b.display_name, b.table_bucket, b.allow_partial_days, False)
            for b in sorted(site_cfg.registry.boxes, key=lambda b: getattr(b, order_attr))
        ]
        box_specs.append(("cross_device_known", "Cross-device (đã biết)", "cross_device_known", True, True))

        for b_id, display_name, bucket, allow_partial, is_cd in box_specs:
            sub = dev_box_df[dev_box_df["table_bucket"] == bucket]
            sub_a = sub[(sub["date"] >= a_from_s) & (sub["date"] <= a_to_s)]
            sub_b = sub[(sub["date"] >= b_from_s) & (sub["date"] <= b_to_s)]
            sub_ab = pd.concat([sub_a, sub_b], ignore_index=True)

            c_a = float(sub_a["clicks"].sum())
            c_b = float(sub_b["clicks"].sum())
            cpd_a = c_a / float(n_days_a)
            cpd_b = c_b / float(n_days_b)
            cpd_comb = (c_a + c_b) / float(n_days_a + n_days_b)
            contrib_pp = safe_div(cpd_b - cpd_a, tot_per_day_a, scale=100.0) or 0.0

            days_present = int(sub_ab["date"].nunique()) if not sub_ab.empty else 0
            has_full_days = allow_partial or (days_present >= expected_union_days)
            eligible = bool(
                has_full_days
                and cpd_comb >= float(vol_cfg.min_click_per_day)
                and c_a >= float(vol_cfg.min_click_per_day) * float(n_days_a)
                and c_a > 0.0
            )
            caution = bool(eligible and cpd_comb < float(vol_cfg.caution_click_per_day))
            wow = pct_change(cpd_a, cpd_b) if eligible else None

            if is_cd:
                cross_device_contrib_pp = contrib_pp
                grp = "cross_device"
            else:
                main_contrib_sum += contrib_pp
                if eligible and contrib_pp >= min_abs_pp:
                    grp = "positive"
                    positive_ids.append(b_id)
                elif eligible and contrib_pp <= -min_abs_pp:
                    grp = "negative"
                    negative_ids.append(b_id)
                else:
                    grp = "stable"
                    stable_ids.append(b_id)

            movers_list.append(
                {
                    "box_id": b_id,
                    "display_name": display_name,
                    "group": grp,
                    "contrib_pp": contrib_pp,
                    "click_per_day_a": cpd_a,
                    "click_per_day_b": cpd_b,
                    "click_per_day_delta": cpd_b - cpd_a,
                    "click_wow_pct": wow,
                    "eligible_for_wow": eligible,
                    "is_caution_volume": caution,
                    "robust": None,
                    "leave_one_pair_out_wow_pct": None,
                    "days_up": None,
                    "days_down": None,
                    "days_flat": None,
                    "days_up_label": None,
                    "dominant_day_label": None,
                    "dominant_click_diff": None,
                    "direction_days_label": None,
                    "dominant_share_of_net_delta_pct": None,
                    "robust_fail_reasons": [],
                    "robust_summary_vi": None,
                }
            )

        total_contrib_pp = main_contrib_sum + cross_device_contrib_pp + unmapped_contrib_pp

    movers_list.sort(key=lambda m: (-abs(float(m["contrib_pp"] or 0.0)), str(m["box_id"])))
    by_id = {m["box_id"]: m for m in movers_list}

    data = sanitize_json_value(
        {
            "site_id": site_id,
            "device": device,
            "period_a": {"from": a_from_s, "to": a_to_s, "days": n_days_a},
            "period_b": {"from": b_from_s, "to": b_to_s, "days": n_days_b},
            "is_disjoint_7d_pair": disjoint_7d,
            "total_detail_click_per_day_a": tot_per_day_a,
            "total_detail_click_per_day_b": tot_per_day_b,
            "total_detail_click_per_day_delta": tot_click_per_day_delta,
            "total_detail_click_wow_pct": tot_click_wow_pct,
            "total_contrib_pp": total_contrib_pp,
            "cross_device_contrib_pp": cross_device_contrib_pp,
            "unmapped_contrib_pp": unmapped_contrib_pp,
            "movers": movers_list,
            "positive_movers": [by_id[bid] for bid in positive_ids if bid in by_id],
            "negative_movers": [by_id[bid] for bid in negative_ids if bid in by_id],
            "stable": [by_id[bid] for bid in stable_ids if bid in by_id],
        }
    )

    return _finalize(
        ToolResult(
            status="ok",
            call_id=call_id,
            tool="decompose_change",
            params=params,
            data=data,
            definitions=definitions,
            caveats=caveats,
            row_count=len(movers_list),
            truncated=False,
        ),
        ledger,
    )
