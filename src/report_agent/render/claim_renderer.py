"""Shared deterministic Vietnamese claim renderer used by both Gemini and template_fallback."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from report_agent.formatting import format_abs_pct, format_pct, format_ratio_x, format_signed_pct, round_half_even
from report_agent.schemas import Fact, LeverRule, MetricsBundle, SiteConfig, StructuredClaim, StructuredSlideDraft

DEFAULT_EMPTY_PERIOD_NOTES = "Không có ghi chú nào được cung cấp"

SUPPORTED_CLAIM_TYPES: tuple[str, ...] = (
    "traffic_baseline",
    "detail_vs_baseline",
    "internal_share",
    "tier_box_summary",
    "mover_contrib",
    "mover_single_day_dominated",
    "btv_vs_alg_matched",
    "btv_vs_alg_unmatched",
    "pc_funnel_drop",
    "waste_view",
    "empty_group",
    "outlier_note",
    "lever_action",
    "static_note",
)

_CAUSAL_COMMENTARY_RE = re.compile(r"\b(do|vì|nguyên nhân|bởi|chính là)\b", re.IGNORECASE)
_SHORT_BOX_NAMES: dict[str, str] = {
    "cross_device_known": "Cross-device",
}


@dataclass
class RenderedDraft:
    """Rendered Vietnamese bullet text with per-claim provenance metadata for QA."""

    slide_id: str
    section_key: str
    bullets: list[str]
    full_text: str
    char_count: int
    weighted_char_count: float
    evidence_tags: list[str] = field(default_factory=list)
    claim_bullets: list[dict[str, Any]] = field(default_factory=list)


def load_period_notes(path: Optional[Union[str, Path]] = None) -> str:
    """Read optional period notes markdown; return exact fallback sentence if empty or missing."""
    if path is None:
        return DEFAULT_EMPTY_PERIOD_NOTES
    p = Path(path)
    if not p.exists() or not p.is_file():
        return DEFAULT_EMPTY_PERIOD_NOTES
    raw = p.read_text(encoding="utf-8")
    cleaned = re.sub(r"<!--.*?-->", "", raw, flags=re.DOTALL)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    return " ".join(lines) if lines else DEFAULT_EMPTY_PERIOD_NOTES


def _dev_tag(device: str) -> str:
    if device == "pc":
        return "(PC)"
    if device == "mob":
        return "(Mob)"
    return f"({device.upper()})"


def _dev_label(device: str, site_config: SiteConfig) -> str:
    return site_config.devices.get(device, device.upper())


def _dir_verb(direction: Optional[str], hedge_level: str = "firm") -> str:
    if direction == "up":
        return "nhích tăng" if hedge_level == "cautious" else "tăng"
    if direction == "down":
        return "có xu hướng giảm" if hedge_level == "cautious" else "giảm"
    return "đi ngang"


def _box_name(box_id: str, site_config: SiteConfig, *, short: bool = False) -> str:
    for box in site_config.registry.boxes:
        if box.box_id == box_id:
            if short and box.short_name and box.short_name.strip():
                return box.short_name.strip()
            return box.display_name
    return _SHORT_BOX_NAMES.get(box_id, box_id)


def _first_fact(
    facts: list[Fact],
    *,
    metric: Optional[str] = None,
    device: Optional[str] = None,
    period: Optional[str] = None,
    box_id: Optional[str] = None,
) -> Optional[Fact]:
    for f in facts:
        if metric is not None and f.metric != metric:
            continue
        if device is not None and f.device != device:
            continue
        if period is not None and f.period != period:
            continue
        if box_id is not None and f.box_id != box_id:
            continue
        return f
    return None


def _resolve_lever(lever_id: Optional[str], site_config: SiteConfig) -> Optional[LeverRule]:
    if not lever_id:
        return None
    return next((lr for lr in site_config.lever_rules if lr.lever_id == lever_id), None)


def _determine_evidence_tag(
    claim: StructuredClaim,
    lever: Optional[LeverRule],
) -> str:
    if claim.claim_type == "pc_funnel_drop":
        return "[GIẢ THUYẾT LAYOUT]"
    if lever is not None:
        return lever.evidence_tag
    return "[DATA]"


def _render_traffic_baseline(
    claim: StructuredClaim,
    facts: list[Fact],
    facts_map: dict[str, Fact],
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> str:
    dev = next((f.device for f in facts if f.device in ("pc", "mob")), "pc")
    dev_lbl = _dev_label(dev, site_config)
    pv_wow = _first_fact(facts, metric="pv_wow_pct", device=dev) or facts_map.get(f"traffic.{dev}.pv.wow")
    pv_w1 = _first_fact(facts, metric="pv_per_day", device=dev, period="w1") or facts_map.get(f"traffic.{dev}.pv.w1")
    pv_w2 = _first_fact(facts, metric="pv_per_day", device=dev, period="w2") or facts_map.get(f"traffic.{dev}.pv.w2")
    user_wow = _first_fact(facts, metric="user_wow_pct", device=dev) or facts_map.get(f"traffic.{dev}.user.wow")
    peak_f = _first_fact(facts, metric="peak_day", device=dev)
    trough_f = _first_fact(facts, metric="trough_day", device=dev)
    b_state = bundle.baseline_state.get(dev, "flat")
    state_vi = {"flat": "nền đi ngang", "up": "nền tăng", "down": "nền giảm"}[b_state]

    parts: list[str] = []
    if pv_wow is not None:
        verb = _dir_verb(pv_wow.direction, claim.hedge_level)
        mag = pv_wow.abs_formatted or format_abs_pct(pv_wow.value)
        span_txt = f" ({pv_w1.formatted} → {pv_w2.formatted} PV/ngày)" if (pv_w1 and pv_w2) else ""
        if pv_wow.direction == "flat":
            parts.append(f"{dev_lbl}: Pageview {verb}{span_txt} ({state_vi}).")
        else:
            parts.append(f"{dev_lbl}: Pageview {verb} {mag}{span_txt} ({state_vi}).")
    if user_wow is not None:
        u_verb = _dir_verb(user_wow.direction, claim.hedge_level)
        u_mag = user_wow.abs_formatted or format_abs_pct(user_wow.value)
        parts.append(f"User {u_verb} {u_mag}.")
    if peak_f is not None:
        ddmm = peak_f.metadata.get("date_ddmm", "")
        parts.append(f"Đỉnh vào {peak_f.weekday_vi or ''} {ddmm} ({peak_f.formatted} PV).".strip())
    if trough_f is not None:
        ddmm = trough_f.metadata.get("date_ddmm", "")
        parts.append(f"Đáy vào {trough_f.weekday_vi or ''} {ddmm} ({trough_f.formatted} PV).".strip())

    if not parts and facts:
        f0 = facts[0]
        parts.append(f"{dev_lbl}: {f0.metric} đạt {f0.formatted}.")
    return " ".join(parts)


def _render_detail_vs_baseline(
    claim: StructuredClaim,
    facts: list[Fact],
    facts_map: dict[str, Fact],
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> str:
    dev = next((f.device for f in facts if f.device in ("pc", "mob")), "pc")
    dev_lbl = _dev_label(dev, site_config)
    click_wow = _first_fact(facts, metric="click_wow_pct", device=dev) or facts_map.get(f"detail.{dev}.click.wow")
    view_wow = _first_fact(facts, metric="view_wow_pct", device=dev)
    ctr_wow = _first_fact(facts, metric="ctr_wow_pct", device=dev)
    ctr_w1 = facts_map.get(f"detail.{dev}.ctr.w1")
    ctr_w2 = facts_map.get(f"detail.{dev}.ctr.w2")
    gr_fact = _first_fact(facts, metric="growth_ratio", device=dev)
    pv_wow = _first_fact(facts, metric="pv_wow_pct", device=dev) or facts_map.get(f"traffic.{dev}.pv.wow")
    b_state = bundle.baseline_state.get(dev, "flat")

    parts: list[str] = []
    if click_wow is not None:
        c_verb = _dir_verb(click_wow.direction, claim.hedge_level)
        c_mag = click_wow.abs_formatted or format_abs_pct(click_wow.value)
        parts.append(f"{dev_lbl}: tổng Click Detail {c_verb} {c_mag}")
        if view_wow is not None:
            v_verb = _dir_verb(view_wow.direction, claim.hedge_level)
            v_mag = view_wow.abs_formatted or format_abs_pct(view_wow.value)
            parts[-1] += f" trong khi View {v_verb} {v_mag}."
        else:
            parts[-1] += "."
    if ctr_wow is not None:
        ctr_verb = _dir_verb(ctr_wow.direction, claim.hedge_level)
        ctr_mag = ctr_wow.abs_formatted or format_abs_pct(ctr_wow.value)
        if ctr_w1 and ctr_w2:
            if ctr_w1.value is not None and ctr_w2.value is not None:
                dp_val = float(round_half_even(ctr_w2.value - ctr_w1.value, 2))
                dp_txt = f"{dp_val:+.2f} đ.p." if dp_val != 0.0 else "0.00 đ.p."
                parts.append(f"CTR {ctr_verb} {ctr_mag} ({ctr_w1.formatted} → {ctr_w2.formatted}, {dp_txt}).")
            else:
                parts.append(f"CTR {ctr_verb} {ctr_mag} ({ctr_w1.formatted} → {ctr_w2.formatted}).")
        else:
            parts.append(f"CTR {ctr_verb} {ctr_mag}.")

    if pv_wow is not None:
        pv_mag = pv_wow.abs_formatted or format_abs_pct(pv_wow.value)
        click_val = click_wow.value if click_wow is not None else None
        ctr_ref = ctr_wow or facts_map.get(f"detail.{dev}.ctr.wow")
        ctr_val = ctr_ref.value if ctr_ref is not None else None
        pv_val = pv_wow.value
        gr_positive = (
            gr_fact is not None
            and gr_fact.eligible
            and gr_fact.value is not None
            and gr_fact.value > 0.0
        )

        if b_state == "flat":
            parts.append("Traffic nền đi ngang nên biến động phản ánh hiệu quả nội tại hệ thống box.")
        elif b_state == "up":
            if click_val is not None and click_val < 0.0:
                parts.append(
                    f"Click Detail giảm ngược chiều so với traffic nền tăng {pv_mag}, "
                    "phản ánh suy giảm hiệu quả nội tại."
                )
            else:
                intrinsic_gain = (ctr_val is not None and ctr_val > 0.0) or (
                    click_val is not None and pv_val is not None and click_val > pv_val + 1.0
                )
                if intrinsic_gain:
                    if gr_positive:
                        parts.append(
                            f"Mức tăng Click gấp {gr_fact.formatted} traffic nền tăng ({pv_mag}), "
                            "phản ánh cải thiện hiệu quả nội tại."
                        )
                    else:
                        parts.append(
                            f"Biến động vượt mức traffic nền tăng {pv_mag}, phản ánh cải thiện hiệu quả nội tại."
                        )
                else:
                    parts.append(
                        f"Cần tách bạch phần cộng hưởng từ traffic nền tăng {pv_mag} "
                        "trước khi quy kết cải thiện nội tại."
                    )
        elif b_state == "down":
            if click_val is not None and click_val > 0.0:
                parts.append(
                    f"Click Detail tăng ngược chiều so với traffic nền giảm {pv_mag}, "
                    "phản ánh hiệu quả nội tại tích cực."
                )
            else:
                deeper_than_baseline = (
                    click_val is not None and pv_val is not None and click_val < pv_val - 1.0
                )
                if deeper_than_baseline:
                    if gr_positive:
                        parts.append(
                            f"Mức sụt Click sâu hơn traffic nền (giảm {pv_mag}, gấp {gr_fact.formatted})."
                        )
                    else:
                        parts.append(f"Mức sụt Click sâu hơn mức giảm traffic nền ({pv_mag}).")
                else:
                    parts.append(
                        f"Mức giảm Click tương đương hoặc nhẹ hơn mức giảm traffic nền ({pv_mag}), "
                        "chưa đủ cơ sở kết luận sụt sâu hơn nền."
                    )

    return " ".join(parts) if parts else f"{dev_lbl}: biến động Detail {facts[0].formatted}."


def _render_internal_share(
    facts: list[Fact],
    site_config: SiteConfig,
) -> str:
    share_facts = [f for f in facts if f.metric == "click_share_pct"]
    cday_facts = [f for f in facts if f.metric == "click_per_day"]
    if share_facts:
        parts: list[str] = []
        for sf in share_facts:
            dev_lbl = _dev_label(sf.device, site_config)
            grp = sf.metadata.get("chart3_group", "nhóm nội bộ")
            cd_match = next(
                (cf for cf in cday_facts if cf.device == sf.device and cf.metadata.get("chart3_group") == grp),
                None,
            )
            cd_txt = f" ({cd_match.formatted} click/ngày)" if cd_match is not None else ""
            parts.append(f"{dev_lbl} — {grp} chiếm {sf.formatted} tổng click 4 nhóm nội bộ{cd_txt}")
        return "; ".join(parts) + "."
    f0 = facts[0]
    return f"{_dev_label(f0.device, site_config)}: {f0.metadata.get('chart3_group', f0.metric)} đạt {f0.formatted}."


def _render_tier_box_summary(
    facts: list[Fact],
    facts_map: dict[str, Fact],
    bundle: MetricsBundle,
    site_config: SiteConfig,
    *,
    compact: bool = False,
) -> str:
    kpi_map = {(r.device, r.box_id): r for r in bundle.kpi_rows}
    pairs: list[tuple[str, str]] = []
    for f in facts:
        if f.box_id and (f.device, f.box_id) not in pairs:
            pairs.append((f.device, f.box_id))

    if not pairs:
        return f"Tổng hợp nhóm box đạt {facts[0].formatted}."

    items: list[str] = []
    for dev, bid in pairs:
        row = kpi_map.get((dev, bid))
        dtag = _dev_tag(dev)
        bname = _box_name(bid, site_config, short=compact)
        ctr_f = facts_map.get(f"box.{dev}.{bid}.ctr.full")
        ctp_f = facts_map.get(f"box.{dev}.{bid}.ctp.full")
        ctr_txt = ctr_f.formatted if ctr_f else (format_pct(row.ctr_pct) if row else "n/m")
        ctp_txt = ctp_f.formatted if ctp_f else (format_pct(row.ctp_pct) if row else "n/m")
        verdict = row.verdict if row else ""
        items.append(f"{bname} {dtag}: CTR {ctr_txt}, CTP {ctp_txt} — {verdict}")
    return "; ".join(items) + "."


def _render_mover_single_day_dominated(
    claim: StructuredClaim,
    facts: list[Fact],
    facts_map: dict[str, Fact],
    site_config: SiteConfig,
    *,
    compact: bool = False,
) -> str:
    anchor = next((f for f in facts if f.box_id), facts[0])
    dev = anchor.device
    bid = anchor.box_id or ""
    dtag = _dev_tag(dev)
    bname = _box_name(bid, site_config, short=compact)

    click_f = facts_map.get(f"box.{dev}.{bid}.click.wow")
    contrib_f = facts_map.get(f"box.{dev}.{bid}.contrib_pp.wow")
    lopo_f = facts_map.get(f"box.{dev}.{bid}.leave_one_pair_out.wow")

    ref_dir = click_f.direction if click_f else (contrib_f.direction if contrib_f else "up")
    verb = _dir_verb(ref_dir, "cautious" if claim.hedge_level == "cautious" else "firm")
    click_mag = click_f.abs_formatted if click_f and click_f.abs_formatted else (format_abs_pct(click_f.value) if click_f else "n/m")
    contrib_txt = f" ({contrib_f.signed_formatted})" if contrib_f and contrib_f.signed_formatted else ""

    if lopo_f is not None:
        meta = lopo_f.metadata
        days_cnt = meta.get("days_up", 0) if ref_dir == "up" else meta.get("days_down", 0)
        dom_lbl = meta.get("dominant_day_label", lopo_f.weekday_vi or "")
        lopo_verb = _dir_verb(lopo_f.direction)
        lopo_mag = lopo_f.abs_formatted or format_abs_pct(lopo_f.value, 1)
        day_word = "tăng" if ref_dir == "up" else "giảm"
        if compact:
            return (
                f"{bname} {dtag} {verb} {click_mag}{contrib_txt} nhưng thiếu bền — "
                f"{days_cnt}/7 ngày {day_word}; bỏ {dom_lbl} còn {lopo_verb} {lopo_mag}."
            )
        return (
            f"{bname} {dtag} click {verb} {click_mag}{contrib_txt} nhưng bị chi phối bởi 1 ngày đột biến — "
            f"chỉ {days_cnt}/7 ngày {day_word}; bỏ cặp {dom_lbl} thì WoW chỉ còn {lopo_verb} {lopo_mag}."
        )
    return f"{bname} {dtag} click {verb} {click_mag}{contrib_txt} nhưng chưa ổn định giữa các ngày."


def _render_mover_contrib(
    claim: StructuredClaim,
    facts: list[Fact],
    facts_map: dict[str, Fact],
    site_config: SiteConfig,
    *,
    compact: bool = False,
) -> str:
    anchor = next((f for f in facts if f.box_id), facts[0])
    dev = anchor.device
    bid = anchor.box_id or ""
    contrib_f = facts_map.get(f"box.{dev}.{bid}.contrib_pp.wow")
    click_f = facts_map.get(f"box.{dev}.{bid}.click.wow")
    lopo_f = facts_map.get(f"box.{dev}.{bid}.leave_one_pair_out.wow")

    if any(f.robust is False for f in (contrib_f, click_f, lopo_f) if f is not None):
        return _render_mover_single_day_dominated(claim, facts, facts_map, site_config, compact=compact)

    dtag = _dev_tag(dev)
    bname = _box_name(bid, site_config, short=compact)
    direction = contrib_f.direction if contrib_f else (click_f.direction if click_f else "down")
    pp_verb = "đóng góp tăng" if direction == "up" else ("kéo giảm" if direction == "down" else "đi ngang")
    pp_mag = contrib_f.abs_formatted if contrib_f and contrib_f.abs_formatted else (format_abs_pct(contrib_f.value) if contrib_f else "")
    click_verb = _dir_verb(click_f.direction if click_f else direction, claim.hedge_level)
    click_mag = click_f.abs_formatted if click_f and click_f.abs_formatted else ""

    robust_suffix = ""
    if lopo_f is not None:
        meta = lopo_f.metadata
        days_cnt = meta.get("days_up", 0) if direction == "up" else meta.get("days_down", 0)
        lopo_verb = _dir_verb(lopo_f.direction)
        lopo_mag = lopo_f.abs_formatted or format_abs_pct(lopo_f.value, 1)
        if compact:
            robust_suffix = f", bền {days_cnt}/7 ngày"
        else:
            robust_suffix = f", bền {days_cnt}/7 ngày (bỏ cặp lệch nhất vẫn {lopo_verb} {lopo_mag})"

    if click_mag:
        return f"{bname} {dtag} {pp_verb} {pp_mag} (click {click_verb} {click_mag}{robust_suffix})."
    return f"{bname} {dtag} {pp_verb} {pp_mag}{robust_suffix}."


def _render_btv_vs_alg(
    claim: StructuredClaim,
    facts: list[Fact],
    facts_map: dict[str, Fact],
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> str:
    dev = next((f.device for f in facts if f.device in ("pc", "mob")), "pc")
    dev_lbl = _dev_label(dev, site_config)
    ba = next((r for r in bundle.btv_vs_alg if r.device == dev), None)
    ctr_f = facts_map.get(f"btv_vs_alg.{dev}.ctr_ratio.full")
    ctp_f = facts_map.get(f"btv_vs_alg.{dev}.ctp_ratio.full")
    uv_f = facts_map.get(f"btv_vs_alg.{dev}.uv_diff.full")

    ctr_val = ctr_f.value if (ctr_f and ctr_f.value is not None) else (ba.ctr_ratio if ba else None)
    ctp_val = ctp_f.value if (ctp_f and ctp_f.value is not None) else (ba.ctp_ratio if ba else None)

    ctr_r = ctr_f.formatted if ctr_f else format_ratio_x(ctr_val)
    ctp_r = ctp_f.formatted if ctp_f else format_ratio_x(ctp_val)
    uv_diff_txt = uv_f.formatted if uv_f else format_pct(ba.uv_diff_pct if ba else None, 1)

    btv_ctr = format_pct(ba.btv_ctr_pct) if ba else ""
    alg_ctr = format_pct(ba.alg_ctr_pct) if ba else ""
    btv_detail = f" ({btv_ctr} vs {alg_ctr})" if btv_ctr and alg_ctr else ""
    alg_detail = f" ({alg_ctr} vs {btv_ctr})" if alg_ctr and btv_ctr else ""

    exposure_txt = (
        f"tiếp cận cân bằng, lệch UV {uv_diff_txt}"
        if claim.claim_type == "btv_vs_alg_matched"
        else f"chưa cân bằng UV, lệch {uv_diff_txt}"
    )

    alg_wins_ctr = ctr_val is not None and 0.0 < ctr_val < 1.0
    alg_wins_ctp = ctp_val is not None and 0.0 < ctp_val < 1.0
    inv_ctr_r = format_ratio_x(1.0 / ctr_val) if alg_wins_ctr else ctr_r
    inv_ctp_r = format_ratio_x(1.0 / ctp_val) if alg_wins_ctp else ctp_r

    if alg_wins_ctr and alg_wins_ctp:
        return (
            f"{dev_lbl}: Tin liên quan ALG có CTR gấp {inv_ctr_r}{alg_detail} và CTP gấp {inv_ctp_r} "
            f"so với BTV ({exposure_txt})."
        )
    if alg_wins_ctr:
        return (
            f"{dev_lbl}: Tin liên quan ALG có CTR gấp {inv_ctr_r}{alg_detail} so với BTV, "
            f"trong khi BTV có CTP gấp {ctp_r} so với ALG ({exposure_txt})."
        )
    if alg_wins_ctp:
        return (
            f"{dev_lbl}: Tin liên quan BTV có CTR gấp {ctr_r}{btv_detail} so với ALG, "
            f"trong khi ALG có CTP gấp {inv_ctp_r} so với BTV ({exposure_txt})."
        )
    return (
        f"{dev_lbl}: Tin liên quan BTV có CTR gấp {ctr_r}{btv_detail} và CTP gấp {ctp_r} "
        f"so với ALG ({exposure_txt})."
    )


def _render_pc_funnel_drop(
    facts: list[Fact],
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> str:
    f0 = facts[0]
    fn = bundle.funnel_retention[0] if bundle.funnel_retention else None
    up_id = f0.metadata.get("upstream_box_id", fn.upstream_box_id if fn else "box đầu phễu")
    down_id = f0.metadata.get("downstream_box_id", fn.downstream_box_id if fn else "box cuối phễu")
    up_name = _box_name(up_id, site_config)
    down_name = _box_name(down_id, site_config)
    drop_mag = f0.abs_formatted or format_abs_pct(f0.value, 1)

    pc_layout = site_config.ui_layout.pc
    ad_band = pc_layout.ad_band
    separated = bool(f0.metadata.get("separated_by_ad_band", fn.separated_by_ad_band if fn else False))
    has_ad_band = (
        ad_band is not None
        and ad_band.banner_count > 0
        and pc_layout.allow_ad_band_claims
        and separated
    )

    ad_phrase = f" qua dải {ad_band.banner_count} banner QC" if has_ad_band else ""
    if f0.metadata.get("non_monotone"):
        return (
            f"Trên PC, lượng User View từ {up_name} xuống {down_name}{ad_phrase} "
            f"tăng {drop_mag} (ngược chiều giảm dần dự kiến)."
        )
    return (
        f"Trên PC, lượng User View từ {up_name} xuống {down_name}{ad_phrase} "
        f"sụt {drop_mag} theo sơ đồ PC."
    )


def _render_waste_view(
    facts: list[Fact],
    facts_map: dict[str, Fact],
    site_config: SiteConfig,
    *,
    compact: bool = False,
) -> str:
    anchor = next((f for f in facts if f.box_id), facts[0])
    dev = anchor.device
    bid = anchor.box_id or ""
    dtag = _dev_tag(dev)
    bname = _box_name(bid, site_config, short=compact)
    vs_f = facts_map.get(f"box.{dev}.{bid}.view_share.full")
    cs_f = facts_map.get(f"box.{dev}.{bid}.click_share.full")
    eff_f = facts_map.get(f"box.{dev}.{bid}.efficiency_ratio.full")
    vs_txt = vs_f.formatted if vs_f else ""
    cs_txt = cs_f.formatted if cs_f else ""
    eff_txt = eff_f.formatted if eff_f else ""
    return f"{bname} {dtag} chiếm {vs_txt} lượng View nhưng chỉ tạo {cs_txt} Click (hiệu suất {eff_txt}, lãng phí view)."


def _render_empty_group(facts: list[Fact], site_config: SiteConfig) -> str:
    f0 = facts[0]
    dev_lbl = _dev_label(f0.device, site_config)
    grp = f0.metadata.get("group", "")
    prefix = "Nhóm tăng" if grp == "positive" else ("Nhóm giảm" if grp == "negative" else "Nhóm biến động")
    return f"{dev_lbl} — {prefix}: {f0.formatted}."


def _render_outlier_note(facts: list[Fact], site_config: SiteConfig) -> str:
    f0 = facts[0]
    if f0.fact_id == "outlier.none" or f0.metadata.get("outlier_none"):
        return f0.formatted + "."
    dtag = _dev_tag(f0.device)
    bname = _box_name(f0.box_id or "", site_config)
    dt_str = f0.metadata.get("date", "")
    ddmm = f"{dt_str[8:10]}/{dt_str[5:7]}" if len(dt_str) == 10 else dt_str
    wday = f0.weekday_vi or ""
    c_cur = f0.metadata.get("click_value")
    c_oth = f0.metadata.get("other_week_same_weekday_click")
    dir_word = "giảm" if (c_cur is not None and c_oth is not None and float(c_cur) < float(c_oth)) else "tăng"
    return (
        f"Phát hiện ngày đột biến ở {bname} {dtag} vào {wday} {ddmm}: "
        f"{dir_word} {f0.formatted} so với cùng-thứ tuần còn lại."
    )


def _render_lever_action(
    claim: StructuredClaim,
    facts: list[Fact],
    lever: Optional[LeverRule],
    *,
    compact: bool = False,
) -> str:
    if lever is None:
        return "Tiếp tục theo dõi chỉ số các box trọng điểm qua 2 tuần liên tiếp."
    if compact:
        constraint = f" ({lever.constraints[0]})" if lever.constraints else ""
        text = f"{lever.title}: {lever.action}"
        if len(text) > 220 and "." in lever.action:
            text = f"{lever.title}: {lever.action.split('.')[0]}."
        elif len(text) + len(constraint) <= 235:
            text += constraint
        return text
    if lever.constraints and len(lever.title) + len(lever.action) + len(lever.constraints[0]) <= 185:
        return f"{lever.title}: {lever.action} Lưu ý: {lever.constraints[0]}"
    return f"{lever.title}: {lever.action}"


def _render_single_claim(
    claim: StructuredClaim,
    facts_map: dict[str, Fact],
    bundle: MetricsBundle,
    site_config: SiteConfig,
    *,
    compact: bool = False,
) -> dict[str, Any]:
    lever = _resolve_lever(claim.lever_id, site_config)
    facts = [facts_map[fid] for fid in claim.fact_ids if fid in facts_map]
    tag = _determine_evidence_tag(claim, lever)

    if claim.claim_type == "static_note":
        note_text = claim.lever_id or ""
        return {
            "claim_type": claim.claim_type,
            "fact_ids": list(claim.fact_ids),
            "lever_id": None,
            "evidence_tag": "",
            "has_unrobust_fact": False,
            "devices": [],
            "text": note_text,
        }

    if not facts and claim.claim_type != "lever_action":
        body = "Chưa đủ dữ liệu đo lường hợp lệ cho nhận định này."
    elif claim.claim_type == "traffic_baseline":
        body = _render_traffic_baseline(claim, facts, facts_map, bundle, site_config)
    elif claim.claim_type == "detail_vs_baseline":
        body = _render_detail_vs_baseline(claim, facts, facts_map, bundle, site_config)
    elif claim.claim_type == "internal_share":
        body = _render_internal_share(facts, site_config)
    elif claim.claim_type == "tier_box_summary":
        body = _render_tier_box_summary(facts, facts_map, bundle, site_config, compact=compact)
    elif claim.claim_type == "mover_contrib":
        body = _render_mover_contrib(claim, facts, facts_map, site_config, compact=compact)
    elif claim.claim_type == "mover_single_day_dominated":
        body = _render_mover_single_day_dominated(claim, facts, facts_map, site_config, compact=compact)
    elif claim.claim_type in ("btv_vs_alg_matched", "btv_vs_alg_unmatched"):
        body = _render_btv_vs_alg(claim, facts, facts_map, bundle, site_config)
    elif claim.claim_type == "pc_funnel_drop":
        body = _render_pc_funnel_drop(facts, bundle, site_config)
    elif claim.claim_type == "waste_view":
        body = _render_waste_view(facts, facts_map, site_config, compact=compact)
    elif claim.claim_type == "empty_group":
        body = _render_empty_group(facts, site_config)
    elif claim.claim_type == "outlier_note":
        body = _render_outlier_note(facts, site_config)
    elif claim.claim_type == "lever_action":
        body = _render_lever_action(claim, facts, lever, compact=compact)
    else:
        f0 = facts[0]
        body = f"{f0.metric}: {f0.formatted}."

    devices = sorted({f.device for f in facts if f.device in ("pc", "mob")})
    has_unrobust = any(f.robust is False for f in facts)
    full_bullet = f"{tag} {body}".strip()
    return {
        "claim_type": claim.claim_type,
        "fact_ids": list(claim.fact_ids),
        "lever_id": claim.lever_id,
        "evidence_tag": tag,
        "has_unrobust_fact": has_unrobust,
        "devices": devices,
        "text": full_bullet,
    }


def render_slide_draft(
    draft: StructuredSlideDraft,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    *,
    compact: bool = False,
) -> RenderedDraft:
    """Render a StructuredSlideDraft deterministically into Vietnamese bullets with evidence tags."""
    facts_map = {f.fact_id: f for f in bundle.facts}
    claim_bullets: list[dict[str, Any]] = []
    bullets: list[str] = []
    tags: list[str] = []

    is_slide3 = draft.slide_id == "executive_summary"
    use_compact = compact or is_slide3

    for claim in draft.claims:
        rendered = _render_single_claim(
            claim,
            facts_map,
            bundle,
            site_config,
            compact=use_compact,
        )
        if rendered["text"]:
            claim_bullets.append(rendered)
            bullets.append(rendered["text"])
            if rendered["evidence_tag"] and rendered["evidence_tag"] not in tags:
                tags.append(rendered["evidence_tag"])

    if draft.free_commentary and draft.free_commentary.strip():
        commentary = draft.free_commentary.strip()
        has_pc_layout_anchor = bool(site_config.ui_layout.pc.allow_layout_claims) and any(
            cb["claim_type"] == "pc_funnel_drop"
            or (
                cb["lever_id"] is not None
                and (_resolve_lever(cb["lever_id"], site_config) is not None)
                and _resolve_lever(cb["lever_id"], site_config).evidence_tag == "[GIẢ THUYẾT LAYOUT]"
                and "mob" not in cb["devices"]
            )
            for cb in claim_bullets
        )
        if _CAUSAL_COMMENTARY_RE.search(commentary):
            c_tag = "[GIẢ THUYẾT LAYOUT]" if has_pc_layout_anchor else "[CẦN KIỂM CHỨNG]"
        elif has_pc_layout_anchor:
            c_tag = "[GIẢ THUYẾT LAYOUT]"
        else:
            c_tag = "[CẦN KIỂM CHỨNG]"

        c_devices = sorted({d for cb in claim_bullets for d in cb["devices"]})
        c_unrobust = any(cb["has_unrobust_fact"] for cb in claim_bullets)
        c_bullet = f"{c_tag} {commentary}"
        claim_bullets.append(
            {
                "claim_type": "free_commentary",
                "fact_ids": [],
                "lever_id": None,
                "evidence_tag": c_tag,
                "has_unrobust_fact": c_unrobust,
                "devices": c_devices,
                "text": c_bullet,
            }
        )
        bullets.append(c_bullet)
        if c_tag not in tags:
            tags.append(c_tag)

    full_text = "\n".join(bullets)
    return RenderedDraft(
        slide_id=draft.slide_id,
        section_key=draft.section_key,
        bullets=bullets,
        full_text=full_text,
        char_count=len(full_text),
        weighted_char_count=len(full_text) * 1.15,
        evidence_tags=tags,
        claim_bullets=claim_bullets,
    )
