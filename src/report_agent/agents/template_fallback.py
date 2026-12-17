"""Deterministic 14-slide template fallback builder using findings[], lever_rules[], and claim_renderer."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import yaml

from report_agent.render.claim_renderer import DEFAULT_EMPTY_PERIOD_NOTES
from report_agent.schemas import (
    DeckSpec,
    Finding,
    MetricsBundle,
    SiteConfig,
    StructuredClaim,
    StructuredSlideDraft,
    derive_detail_prefix_label,
)

_METRIC_DICT_PATH = Path(__file__).resolve().parents[3] / "knowledge" / "metric_dictionary.yaml"


def _load_footnotes() -> dict[str, str]:
    if _METRIC_DICT_PATH.exists():
        raw = yaml.safe_load(_METRIC_DICT_PATH.read_text(encoding="utf-8")) or {}
        fn = raw.get("footnotes")
        if isinstance(fn, dict):
            return {str(k): str(v) for k, v in fn.items()}
    return {
        "slide_6": "Phạm vi: toàn bộ box có tiền tố {detail_prefix_label} theo thiết bị; Tỷ lệ Click/PV Site tính trên tổng Pageview toàn site.",
        "slide_7": "Tỷ trọng tính trên tổng click 4 nhóm box nội bộ (chưa gồm Google/Social/Direct); nhóm {detail_rec_label} bao gồm cả impression cross-device đã biết.",
        "slide_9": "Exit View (%) tính theo trọng số Total View; Depth tính theo trọng số Total Click trên ngày có click (n/m nếu < {min_clicks_for_depth} click); User View là user-box-days/ngày.",
        "slide_10": "Exit View (%) trọng số Total View; Depth trọng số Total Click; User View là user-box-days/ngày. Đối soát Hình 3: Σ {rec_box_count} box rec bảng + Cross-device (đã biết) = Tổng Click/ngày {detail_rec_label}.",
    }


def _format_footnotes(site_config: SiteConfig, bundle: MetricsBundle) -> dict[str, str]:
    raw_fn = _load_footnotes()
    rec_box_count = sum(1 for b in site_config.registry.boxes if b.group == "rec")
    for dev in ("mob", "pc"):
        c3_rec = bundle.reconciliation.get("devices", {}).get(dev, {}).get("chart3_vs_kpi", {})
        if isinstance(c3_rec, dict) and c3_rec.get("rec_box_count") is not None:
            rec_box_count = int(c3_rec["rec_box_count"])
            break
    ctx = {
        "detail_prefix_label": derive_detail_prefix_label(site_config),
        "detail_rec_label": site_config.registry.chart3_prefixes.labels.get("detail_rec", "Box rec ở Detail"),
        "min_clicks_for_depth": int(site_config.thresholds.min_clicks_for_depth),
        "rec_box_count": rec_box_count,
    }
    formatted: dict[str, str] = {}
    for key, tmpl in raw_fn.items():
        source_tmpl = site_config.footnotes.get(key) or tmpl
        try:
            formatted[key] = source_tmpl.format(**ctx)
        except (KeyError, ValueError):
            formatted[key] = source_tmpl
    return formatted


def _static_claim(text: str) -> StructuredClaim:
    return StructuredClaim(claim_type="static_note", fact_ids=[], hedge_level="firm", lever_id=text)


def _eligible_fact_ids(bundle: MetricsBundle, candidates: list[str]) -> list[str]:
    fmap = {f.fact_id: f for f in bundle.facts}
    return [fid for fid in candidates if fid in fmap and fmap[fid].eligible]


def _pick_tier_claims(
    bundle: MetricsBundle,
    *,
    tier_kind: str,
    max_bullets: int = 3,
) -> list[StructuredClaim]:
    fmap = {f.fact_id: f for f in bundle.facts}
    main_rows = [r for r in bundle.kpi_rows if r.tier != "Ngoài bảng chính"]

    if tier_kind == "good":
        matched = [r for r in main_rows if r.tier == "Đạt ngưỡng" or r.verdict.startswith("Tốt")]
        matched.sort(key=lambda r: (0 if r.tier == "Đạt ngưỡng" else 1, -r.click_per_day))
    elif tier_kind == "neutral":
        matched = [
            r
            for r in main_rows
            if r.tier == "Chưa đạt ngưỡng" and not r.verdict.startswith("Tốt") and "Trung tính" in r.verdict
        ]
        matched.sort(key=lambda r: -r.click_per_day)
    else:
        matched = [r for r in main_rows if r.tier == "Chưa đạt ngưỡng" and r.verdict == "Yếu"]
        matched.sort(key=lambda r: (-r.view_share_pct, -r.click_per_day))

    if not matched:
        # Always provide a valid non-empty claim grounded in an eligible fact
        fallback_fid = next((f.fact_id for f in bundle.facts if f.eligible and f.period == "full"), None)
        if fallback_fid:
            return [_static_claim(f"Không có box thuộc nhóm {tier_kind} trong kỳ.")]
        return [_static_claim("Chưa có dữ liệu nhóm.")]

    claims: list[StructuredClaim] = []
    # Fit up to max_bullets cleanly within Slide 3's 300-char weighted budget (1 box/bullet up to 3 bullets)
    for row in matched[:max_bullets]:
        fids = [
            fid
            for fid in (f"box.{row.device}.{row.box_id}.ctr.full", f"box.{row.device}.{row.box_id}.ctp.full")
            if fid in fmap and fmap[fid].eligible and fmap[fid].period in {"full", "wow"}
        ]
        if fids:
            claims.append(StructuredClaim(claim_type="tier_box_summary", fact_ids=fids, hedge_level="firm"))
    return claims or [_static_claim("Không có box đủ điều kiện hiển thị.")]


def _pick_lever_findings(bundle: MetricsBundle, site_config: SiteConfig) -> list[Finding]:
    """Select top distinct-lever findings prioritizing top_findings then all findings."""
    valid_levers = {lr.lever_id for lr in site_config.lever_rules}
    ordered_pool: list[Finding] = list(bundle.top_findings) + [
        f for f in bundle.findings if f.finding_id not in {tf.finding_id for tf in bundle.top_findings}
    ]
    chosen: list[Finding] = []
    seen_levers: set[str] = set()
    for f in ordered_pool:
        if not f.lever_id or f.lever_id not in valid_levers:
            continue
        if f.lever_id in seen_levers:
            continue
        # Slide 3 findings must only reference full/wow facts
        fmap = {x.fact_id: x for x in bundle.facts}
        ok_fids = [
            fid for fid in f.fact_ids if fid in fmap and fmap[fid].eligible and fmap[fid].period in {"full", "wow"}
        ]
        if not ok_fids:
            continue
        chosen.append(f)
        seen_levers.add(f.lever_id)
    return chosen


def _mover_claim_for_box(
    device: str,
    box_id: str,
    bundle: MetricsBundle,
    *,
    lever_id: Optional[str] = None,
) -> StructuredClaim:
    fmap = {f.fact_id: f for f in bundle.facts}
    fids = _eligible_fact_ids(
        bundle,
        [
            f"box.{device}.{box_id}.contrib_pp.wow",
            f"box.{device}.{box_id}.click.wow",
            f"box.{device}.{box_id}.leave_one_pair_out.wow",
        ],
    )
    is_unrobust = any(fmap[fid].robust is False for fid in fids)
    ctype = "mover_single_day_dominated" if is_unrobust else "mover_contrib"
    hedge = "cautious" if is_unrobust else "firm"
    return StructuredClaim(claim_type=ctype, fact_ids=fids, hedge_level=hedge, lever_id=lever_id)


def _top_rec_tier_claim(
    device: str,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    *,
    exclude_box_ids: Optional[set[str]] = None,
) -> Optional[StructuredClaim]:
    fmap = {f.fact_id: f for f in bundle.facts}
    rec_ids = {b.box_id for b in site_config.registry.boxes if b.group == "rec"}
    excl = exclude_box_ids or set()
    cands = [
        r
        for r in bundle.kpi_rows
        if r.device == device and r.box_id in rec_ids and r.box_id not in excl and r.total_view_14d > 0.0
    ]
    if not cands:
        cands = [
            r
            for r in bundle.kpi_rows
            if r.device == device and r.box_id != "cross_device_known" and r.box_id not in excl and r.total_view_14d > 0.0
        ]
    cands.sort(key=lambda r: (-r.click_per_day, -r.total_view_14d, r.box_id))
    for row in cands:
        fids = [
            fid
            for fid in (f"box.{device}.{row.box_id}.ctr.full", f"box.{device}.{row.box_id}.ctp.full")
            if fid in fmap and fmap[fid].eligible
        ]
        if fids:
            return StructuredClaim(claim_type="tier_box_summary", fact_ids=fids, hedge_level="firm")
    return None


def _pick_device_mover_or_rec_claim(
    device: str,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    *,
    prefer_robust: bool = False,
    exclude_box_ids: Optional[set[str]] = None,
) -> Optional[StructuredClaim]:
    fmap = {f.fact_id: f for f in bundle.facts}
    excl = exclude_box_ids or set()
    ms = bundle.movers.get(device)
    if ms is not None:
        pool = [e for e in (ms.negative_movers + ms.positive_movers) if e.box_id not in excl]
        if prefer_robust:
            pool.sort(key=lambda e: (0 if e.robust else 1, -e.salience, -abs(e.contrib_pp), e.box_id))
        else:
            pool.sort(key=lambda e: (-e.salience, -abs(e.contrib_pp), e.box_id))
        for entry in pool:
            cl = _mover_claim_for_box(device, entry.box_id, bundle)
            if cl.fact_ids:
                return cl
    rec_cl = _top_rec_tier_claim(device, bundle, site_config, exclude_box_ids=excl)
    if rec_cl is not None:
        return rec_cl
    for empty_fid in (f"movers.{device}.negative.empty", f"movers.{device}.positive.empty"):
        if empty_fid in fmap and fmap[empty_fid].eligible:
            return StructuredClaim(claim_type="empty_group", fact_ids=[empty_fid])
    return None


def build_fallback_section(
    slide_id: str,
    section_key: str,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    *,
    period_notes: Optional[str] = None,
    manifest_summary: Optional[dict[str, Any]] = None,
) -> StructuredSlideDraft:
    """Build a deterministic, QA-compliant StructuredSlideDraft for any (slide_id, section_key)."""
    notes_txt = period_notes.strip() if (period_notes and period_notes.strip()) else DEFAULT_EMPTY_PERIOD_NOTES
    footnotes = _format_footnotes(site_config, bundle)
    labels = bundle.period.labels
    site_name = site_config.metadata.site_display_name
    fmap = {f.fact_id: f for f in bundle.facts}
    valid_levers = {lr.lever_id for lr in site_config.lever_rules}
    pc_layout = site_config.ui_layout.pc
    pc_funnel_allowed = pc_layout.status == "verified" and pc_layout.allow_funnel_claims

    # Slide 1: Cover
    if slide_id == "cover":
        if section_key == "cover_title":
            claims = [_static_claim(f"BÁO CÁO HIỆU QUẢ HỆ THỐNG BOX REC — {site_name.upper()}")]
        elif section_key == "cover_subtitle":
            claims = [
                _static_claim(f"PC & Mobile Detail Page | Kỳ {labels.full_label}"),
                _static_claim(f"{labels.w1_label} vs {labels.w2_label}"),
            ]
        else:
            today_str = datetime.now().strftime("%d/%m/%Y")
            claims = [
                _static_claim(f"Đơn vị dữ liệu: Metabase Export ({site_config.metadata.site_id})"),
                _static_claim(f"Cấu hình layout: {site_config.metadata.layout_version}"),
                _static_claim(f"Ngày xuất báo cáo: {today_str}"),
            ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 2: Scope & Objectives
    if slide_id == "scope_objectives":
        if section_key == "objectives_body":
            has_btv_alg = bool(bundle.btv_vs_alg)
            if has_btv_alg and pc_funnel_allowed:
                obj3 = "3. Đo lường hiệu quả Tin liên quan BTV vs Thuật toán (ALG) và điểm nghẽn funnel PC."
            elif has_btv_alg:
                obj3 = "3. Đo lường hiệu quả Tin liên quan BTV vs Thuật toán (ALG) trên các thiết bị đủ cặp."
            elif pc_funnel_allowed:
                obj3 = "3. So sánh hiệu quả nhóm box gợi ý chủ lực (W1 vs W2) và điểm nghẽn funnel PC."
            else:
                obj3 = "3. So sánh hiệu quả nhóm box gợi ý chủ lực và phân tích đóng góp biến động W1 vs W2."
            claims = [
                _static_claim("1. Xác lập mốc traffic nền toàn site (Pageviews, Users, Duration) cho PC & Mobile."),
                _static_claim("2. Đánh giá 100% các box thuộc Detail Page với phân loại 2 tầng & độ bền cùng-thứ."),
                _static_claim(obj3),
                _static_claim("4. Chốt đề xuất hành động có gắn nhãn bằng chứng [DATA] / [GIẢ THUYẾT LAYOUT]."),
            ]
        else:
            claims = [
                _static_claim(f"Đối tượng: {site_name} (PC & Mobile Detail Page, phân hoạch 100% qua Single Box Registry)."),
                _static_claim(f"Cửa sổ thời gian: 14 ngày T2–CN ({labels.full_label}): {labels.w1_label} vs {labels.w2_label}."),
                _static_claim("Quy ước: Exit View trọng số Total View; Depth trọng số Total Click; User View là user-box-days."),
                _static_claim(f"Ghi chú kỳ chạy: {notes_txt}"),
            ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 3: Executive Summary (Tiered + (PC)/(Mob) + full/wow only + Lever Actions)
    if slide_id == "executive_summary":
        if section_key == "tier_good":
            claims = _pick_tier_claims(bundle, tier_kind="good", max_bullets=3)
        elif section_key == "tier_neutral":
            claims = _pick_tier_claims(bundle, tier_kind="neutral", max_bullets=3)
        elif section_key == "tier_weak":
            claims = _pick_tier_claims(bundle, tier_kind="weak", max_bullets=3)
        else:
            lever_findings = _pick_lever_findings(bundle, site_config)
            idx = 0 if section_key == "rec_priority_1" else 1
            if idx < len(lever_findings):
                lf = lever_findings[idx]
                ok_fids = [
                    fid for fid in lf.fact_ids if fid in fmap and fmap[fid].eligible and fmap[fid].period in {"full", "wow"}
                ]
                claims = [
                    StructuredClaim(
                        claim_type="lever_action",
                        fact_ids=ok_fids[:2],
                        hedge_level="firm",
                        lever_id=lf.lever_id,
                    )
                ]
            elif site_config.lever_rules:
                # Fallback to first available lever rule with a valid full fact
                lr = site_config.lever_rules[idx % len(site_config.lever_rules)]
                any_fid = next(
                    (f.fact_id for f in bundle.facts if f.eligible and f.period in {"full", "wow"}),
                    None,
                )
                if any_fid is not None:
                    claims = [
                        StructuredClaim(
                            claim_type="lever_action",
                            fact_ids=[any_fid],
                            hedge_level="firm",
                            lever_id=lr.lever_id,
                        )
                    ]
                else:
                    claims = [_static_claim("[DATA] Tiếp tục theo dõi biến động các box trọng điểm qua 2 tuần.")]
            else:
                claims = [_static_claim("[DATA] Tiếp tục theo dõi biến động các box trọng điểm qua 2 tuần.")]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 4: Agenda
    if slide_id == "agenda":
        if section_key == "pillar_1":
            claims = [
                _static_claim("Bối cảnh Traffic nền toàn site (PC & Mobile)."),
                _static_claim("Hiệu quả tổng thể hệ thống box Detail Page."),
                _static_claim("Vị thế điều hướng nội bộ 4 nhóm box (Hình 3)."),
            ]
        elif section_key == "pillar_2":
            if pc_layout.status == "verified" and pc_layout.tiers:
                p2_ui = f"Quy ước phân loại 2 tầng & sơ đồ {len(pc_layout.tiers)} tầng UI PC."
            else:
                p2_ui = "Quy ước phân loại 2 tầng & trạng thái sơ đồ UI PC/Mobile."
            claims = [
                _static_claim(p2_ui),
                _static_claim("Bảng KPI 12 cột chi tiết từng box — PC Detail."),
                _static_claim("Bảng KPI 12 cột chi tiết từng box — Mobile Detail."),
            ]
        else:
            p3_cmp = (
                "Đối đầu Tin liên quan: BTV vs Thuật toán (ALG)."
                if bundle.btv_vs_alg
                else "So sánh hiệu quả nhóm box gợi ý chủ lực (W1 vs W2)."
            )
            claims = [
                _static_claim(p3_cmp),
                _static_claim("So sánh biến động PC vs Mobile & kiểm định độ bền 7 cặp cùng-thứ."),
                _static_claim("Phụ lục kiểm toán dữ liệu & run_manifest.json."),
            ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 5: Site Traffic Overview
    if slide_id == "site_traffic_overview":
        claims = [
            StructuredClaim(
                claim_type="traffic_baseline",
                fact_ids=_eligible_fact_ids(
                    bundle,
                    [
                        "traffic.pc.pv.wow",
                        "traffic.pc.pv.w1",
                        "traffic.pc.pv.w2",
                        "traffic.pc.user.wow",
                        "traffic.pc.peak_day",
                        "traffic.pc.trough_day",
                    ],
                ),
                hedge_level="firm",
            ),
            StructuredClaim(
                claim_type="traffic_baseline",
                fact_ids=_eligible_fact_ids(
                    bundle,
                    [
                        "traffic.mob.pv.wow",
                        "traffic.mob.pv.w1",
                        "traffic.mob.pv.w2",
                        "traffic.mob.user.wow",
                        "traffic.mob.peak_day",
                        "traffic.mob.trough_day",
                    ],
                ),
                hedge_level="firm",
            ),
        ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 6: Detail Overview
    if slide_id == "detail_overview":
        if section_key == "footnote":
            return StructuredSlideDraft(
                slide_id=slide_id, section_key=section_key, claims=[_static_claim(footnotes["slide_6"])]
            )
        claims = [
            StructuredClaim(
                claim_type="detail_vs_baseline",
                fact_ids=_eligible_fact_ids(
                    bundle,
                    [
                        "detail.pc.click.wow",
                        "detail.pc.view.wow",
                        "detail.pc.ctr.wow",
                        "detail.pc.ctr.w1",
                        "detail.pc.ctr.w2",
                        "detail.pc.growth_ratio.wow",
                        "traffic.pc.pv.wow",
                    ],
                ),
                hedge_level="firm",
            ),
            StructuredClaim(
                claim_type="detail_vs_baseline",
                fact_ids=_eligible_fact_ids(
                    bundle,
                    [
                        "detail.mob.click.wow",
                        "detail.mob.view.wow",
                        "detail.mob.ctr.wow",
                        "detail.mob.ctr.w1",
                        "detail.mob.ctr.w2",
                        "detail.mob.growth_ratio.wow",
                        "traffic.mob.pv.wow",
                    ],
                ),
                hedge_level="firm",
            ),
        ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 7: Internal Navigation Share (Chart 3)
    if slide_id == "internal_navigation_share":
        if section_key == "footnote":
            return StructuredSlideDraft(
                slide_id=slide_id, section_key=section_key, claims=[_static_claim(footnotes["slide_7"])]
            )
        claims = [
            StructuredClaim(
                claim_type="internal_share",
                fact_ids=_eligible_fact_ids(
                    bundle,
                    [
                        "chart3.mob.detail_rec.click_share",
                        "chart3.mob.detail_rec.click_per_day",
                        "chart3.pc.detail_rec.click_share",
                        "chart3.pc.detail_rec.click_per_day",
                    ],
                ),
                hedge_level="firm",
            ),
            StructuredClaim(
                claim_type="internal_share",
                fact_ids=_eligible_fact_ids(
                    bundle,
                    [
                        "chart3.mob.home.click_share",
                        "chart3.pc.home.click_share",
                        "chart3.mob.detail_aux.click_share",
                        "chart3.pc.detail_aux.click_share",
                    ],
                ),
                hedge_level="firm",
            ),
        ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 8: Method & UI Layout Summary
    if slide_id == "section_box_kpi":
        if section_key == "classification_rules":
            t = site_config.thresholds
            min_click_day = (
                min(int(v.min_click_per_day) for v in t.min_volume_for_wow.values())
                if t.min_volume_for_wow
                else 50
            )
            claims = [
                _static_claim(f"1. Tầng 1 (Máy): Đạt ngưỡng khi CTR >= {t.ctr_good}% và CTP >= {t.ctp_good}% (trên float gốc)."),
                _static_claim(f"2. Cờ sát ngưỡng đối xứng ±{t.near_threshold_margin_pct}% để nhận diện ca cận ngưỡng."),
                _static_claim("3. Tầng 2 (Biên tập): rating_overrides chỉ áp cho nhóm Chưa đạt ngưỡng, ghi vào manifest."),
                _static_claim(f"4. Kiểm định độ bền: 7 cặp cùng-thứ & leave-one-pair-out; box < {min_click_day} click/ngày gắn n/m."),
            ]
        else:
            if pc_layout.status == "verified" and pc_layout.tiers:
                pc_tiers = [f"Tầng {tr.tier} ({tr.zone}): {', '.join(tr.boxes)}" for tr in pc_layout.tiers]
                split_idx = min(3, len(pc_tiers))
                top_txt = "; ".join(pc_tiers[:split_idx])
                rest_txt = "; ".join(pc_tiers[split_idx:])
                ad_band = pc_layout.ad_band
                ad_note = ""
                if ad_band is not None and ad_band.banner_count > 0 and len(ad_band.between_tiers) >= 2:
                    ad_note = (
                        f" (ngăn cách Tầng {ad_band.between_tiers[0]}–{ad_band.between_tiers[1]} "
                        f"bởi dải {ad_band.banner_count} banner QC)"
                    )
                claims = [
                    _static_claim(f"Sơ đồ UI PC (verified — {len(pc_tiers)} tầng): {top_txt}."),
                ]
                if rest_txt:
                    claims.append(_static_claim(f"Tầng dưới PC: {rest_txt}{ad_note}."))
                claims.append(
                    _static_claim(
                        f"Sơ đồ UI Mobile: trạng thái '{site_config.ui_layout.mob.status}' — "
                        "tắt toàn bộ claim vị trí UI, funnel drop và dải banner QC trên Mobile."
                    )
                )
            else:
                claims = [
                    _static_claim(
                        f"Sơ đồ UI PC: trạng thái '{pc_layout.status}' — "
                        "tắt toàn bộ nhận định về vị trí hiển thị, cấu trúc trang và phễu điều hướng trên PC."
                    ),
                    _static_claim(
                        f"Sơ đồ UI Mobile: trạng thái '{site_config.ui_layout.mob.status}' — "
                        "chỉ đánh giá hiệu quả trên dữ liệu thực đo [DATA], không suy diễn bố cục giao diện."
                    ),
                ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 9: PC KPI Table Summary
    if slide_id == "pc_kpi_table":
        if section_key == "footnote":
            return StructuredSlideDraft(
                slide_id=slide_id, section_key=section_key, claims=[_static_claim(footnotes["slide_9"])]
            )
        pc_movers = bundle.movers["pc"]
        claims: list[StructuredClaim] = []
        if not pc_movers.positive_empty:
            top_pos = pc_movers.positive_movers[0]
            claims.append(_mover_claim_for_box("pc", top_pos.box_id, bundle))
        else:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.pc.positive.empty"]))

        if not pc_movers.negative_empty:
            top_neg = pc_movers.negative_movers[0]
            claims.append(_mover_claim_for_box("pc", top_neg.box_id, bundle))
        else:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.pc.negative.empty"]))

        pc_waste = next(
            (f for f in bundle.findings if f.finding_type == "waste_view" and f.device == "pc"),
            None,
        )
        if pc_waste is not None:
            waste_fids = _eligible_fact_ids(bundle, pc_waste.fact_ids)
            if waste_fids:
                waste_lid = pc_waste.lever_id if pc_waste.lever_id in valid_levers else None
                claims.append(
                    StructuredClaim(
                        claim_type="waste_view",
                        fact_ids=waste_fids,
                        lever_id=waste_lid,
                    )
                )
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims[:3])

    # Slide 10: Mobile KPI Table Summary
    if slide_id == "mob_kpi_table":
        if section_key == "footnote":
            return StructuredSlideDraft(
                slide_id=slide_id, section_key=section_key, claims=[_static_claim(footnotes["slide_10"])]
            )
        mob_movers = bundle.movers["mob"]
        claims = []
        if not mob_movers.negative_empty:
            for entry in mob_movers.negative_movers[:2]:
                claims.append(_mover_claim_for_box("mob", entry.box_id, bundle))
        else:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.mob.negative.empty"]))

        if not mob_movers.positive_empty:
            top_pos = mob_movers.positive_movers[0]
            claims.append(_mover_claim_for_box("mob", top_pos.box_id, bundle))
        else:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.mob.positive.empty"]))
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims[:3])

    # Slide 11: BTV vs ALG & PC Funnel (3-state)
    if slide_id == "btv_vs_alg":
        ba_map = {r.device: r for r in bundle.btv_vs_alg}
        claims = []
        valid_devs = [d for d in ("pc", "mob") if d in ba_map]

        pc_fn_finding = (
            next(
                (f for f in bundle.findings if f.finding_type == "pc_funnel_drop" and f.device == "pc"),
                None,
            )
            if pc_funnel_allowed
            else None
        )
        pc_fn_fids = _eligible_fact_ids(bundle, pc_fn_finding.fact_ids[:1]) if pc_fn_finding else []
        pc_fn_lid = (
            pc_fn_finding.lever_id
            if (pc_fn_finding is not None and pc_fn_finding.lever_id in valid_levers)
            else None
        )

        if len(valid_devs) == 2:
            for dev in ("pc", "mob"):
                ctype = "btv_vs_alg_matched" if ba_map[dev].exposure_matched else "btv_vs_alg_unmatched"
                fids = _eligible_fact_ids(
                    bundle,
                    [
                        f"btv_vs_alg.{dev}.ctr_ratio.full",
                        f"btv_vs_alg.{dev}.ctp_ratio.full",
                        f"btv_vs_alg.{dev}.uv_diff.full",
                    ],
                )
                if fids:
                    claims.append(StructuredClaim(claim_type=ctype, fact_ids=fids))
            if pc_fn_fids and pc_fn_finding is not None:
                claims.append(
                    StructuredClaim(
                        claim_type="pc_funnel_drop",
                        fact_ids=pc_fn_fids,
                        lever_id=pc_fn_lid,
                    )
                )
            ba_finding = next(
                (f for f in bundle.findings if f.finding_type in {"btv_vs_alg_matched", "btv_vs_alg_unmatched"}),
                None,
            )
            ba_lever_id = (
                ba_finding.lever_id
                if (ba_finding and ba_finding.lever_id in valid_levers)
                else next(
                    (
                        lr.lever_id
                        for lr in site_config.lever_rules
                        if "btv_vs_alg_matched" in lr.finding_types or "btv_vs_alg_unmatched" in lr.finding_types
                    ),
                    None,
                )
            )
            lever_fids = _eligible_fact_ids(bundle, ["btv_vs_alg.pc.ctr_ratio.full", "btv_vs_alg.mob.ctr_ratio.full"])
            if lever_fids and ba_lever_id:
                claims.append(
                    StructuredClaim(
                        claim_type="lever_action",
                        fact_ids=lever_fids,
                        lever_id=ba_lever_id,
                    )
                )
        elif len(valid_devs) == 1:
            dev = valid_devs[0]
            other_dev = "mob" if dev == "pc" else "pc"
            ctype = "btv_vs_alg_matched" if ba_map[dev].exposure_matched else "btv_vs_alg_unmatched"
            ba_fids = _eligible_fact_ids(
                bundle,
                [
                    f"btv_vs_alg.{dev}.ctr_ratio.full",
                    f"btv_vs_alg.{dev}.ctp_ratio.full",
                    f"btv_vs_alg.{dev}.uv_diff.full",
                ],
            )
            if ba_fids:
                claims.append(StructuredClaim(claim_type=ctype, fact_ids=ba_fids))
            if pc_fn_fids and pc_fn_finding is not None:
                claims.append(
                    StructuredClaim(
                        claim_type="pc_funnel_drop",
                        fact_ids=pc_fn_fids,
                        lever_id=pc_fn_lid,
                    )
                )
            other_cl = _pick_device_mover_or_rec_claim(other_dev, bundle, site_config)
            if other_cl is not None:
                claims.append(other_cl)
            ba_finding = next(
                (f for f in bundle.findings if f.finding_type in {"btv_vs_alg_matched", "btv_vs_alg_unmatched"}),
                None,
            )
            if ba_finding and ba_finding.lever_id in valid_levers and ba_fids:
                claims.append(
                    StructuredClaim(
                        claim_type="lever_action",
                        fact_ids=ba_fids[:1],
                        lever_id=ba_finding.lever_id,
                    )
                )
        else:
            for dev in ("pc", "mob"):
                dev_cl = _pick_device_mover_or_rec_claim(dev, bundle, site_config)
                if dev_cl is not None:
                    claims.append(dev_cl)
            if pc_fn_fids and pc_fn_finding is not None:
                claims.append(
                    StructuredClaim(
                        claim_type="pc_funnel_drop",
                        fact_ids=pc_fn_fids,
                        lever_id=pc_fn_lid,
                    )
                )
            lever_candidates = _pick_lever_findings(bundle, site_config)
            if lever_candidates:
                lf = lever_candidates[0]
                lf_fids = _eligible_fact_ids(bundle, lf.fact_ids[:2])
                if lf_fids and lf.lever_id:
                    claims.append(
                        StructuredClaim(
                            claim_type="lever_action",
                            fact_ids=lf_fids,
                            lever_id=lf.lever_id,
                        )
                    )
        if not claims:
            claims.append(_static_claim("Chưa có dữ liệu cặp box BTV/ALG hoặc box gợi ý đủ điều kiện so sánh."))
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims[:4])

    # Slide 12: PC vs Mobile Divergence & Robustness
    if slide_id == "pc_mob_divergence":
        claims = []
        primary_dev: Optional[str] = None
        primary_box_id: Optional[str] = None

        unrobust_pool: list[tuple[str, Any]] = []
        for dev in ("mob", "pc"):
            ms = bundle.movers.get(dev)
            if ms is not None:
                for entry in ms.positive_movers + ms.negative_movers:
                    if not entry.robust:
                        unrobust_pool.append((dev, entry))
        if unrobust_pool:
            unrobust_pool.sort(key=lambda x: (0 if x[0] == "mob" else 1, -x[1].salience, x[1].box_id))
            primary_dev, p_entry = unrobust_pool[0]
            primary_box_id = p_entry.box_id
            claims.append(_mover_claim_for_box(primary_dev, primary_box_id, bundle))
        else:
            fallback_primary = _pick_device_mover_or_rec_claim("mob", bundle, site_config) or _pick_device_mover_or_rec_claim("pc", bundle, site_config)
            if fallback_primary is not None:
                claims.append(fallback_primary)
                for fid in fallback_primary.fact_ids:
                    if fid in fmap and fmap[fid].box_id:
                        primary_dev = fmap[fid].device
                        primary_box_id = fmap[fid].box_id
                        break

        # Add outlier note (prefer Mobile outlier, then any outlier, else outlier.none)
        mob_outliers = [f.fact_id for f in bundle.facts if f.fact_id.startswith("outlier.mob.")]
        any_outliers = [f.fact_id for f in bundle.facts if f.fact_id.startswith("outlier.") and f.fact_id != "outlier.none"]
        if mob_outliers:
            claims.append(StructuredClaim(claim_type="outlier_note", fact_ids=[mob_outliers[0]]))
        elif any_outliers:
            claims.append(StructuredClaim(claim_type="outlier_note", fact_ids=[any_outliers[0]]))
        elif "outlier.none" in fmap:
            claims.append(StructuredClaim(claim_type="outlier_note", fact_ids=["outlier.none"]))

        # Add strongest robust mover excluding primary box, or empty-group fallback
        robust_cand = None
        robust_dev = "mob"
        for dev in ("mob", "pc"):
            ms = bundle.movers.get(dev)
            if ms is None:
                continue
            cand = next(
                (e for e in ms.negative_movers if e.robust and not (dev == primary_dev and e.box_id == primary_box_id)),
                None,
            ) or next(
                (e for e in ms.positive_movers if e.robust and not (dev == primary_dev and e.box_id == primary_box_id)),
                None,
            )
            if cand is not None:
                robust_cand = cand
                robust_dev = dev
                break

        if robust_cand is not None:
            claims.append(_mover_claim_for_box(robust_dev, robust_cand.box_id, bundle))
        elif "movers.mob.negative.empty" in fmap:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.mob.negative.empty"]))
        elif "movers.mob.positive.empty" in fmap:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.mob.positive.empty"]))

        ret_box = next((b for b in site_config.registry.boxes if b.exit_semantics == "retention_proxy"), None)
        added_lever = False
        if ret_box is not None:
            ret_fids = _eligible_fact_ids(
                bundle,
                [f"box.pc.{ret_box.box_id}.exit_view.full", f"box.pc.{ret_box.box_id}.click.wow"],
            )
            ret_lever = next(
                (
                    lr
                    for lr in site_config.lever_rules
                    if ("retention_proxy" in lr.finding_types or "mover_single_day_dominated" in lr.finding_types)
                    and (not lr.box_ids or ret_box.box_id in lr.box_ids)
                ),
                None,
            )
            if ret_fids and ret_lever is not None:
                claims.append(
                    StructuredClaim(
                        claim_type="lever_action",
                        fact_ids=ret_fids,
                        lever_id=ret_lever.lever_id,
                    )
                )
                added_lever = True
        if not added_lever:
            lever_cands = _pick_lever_findings(bundle, site_config)
            for lf in lever_cands:
                lf_fids = _eligible_fact_ids(bundle, lf.fact_ids[:2])
                if lf_fids and lf.lever_id:
                    claims.append(
                        StructuredClaim(
                            claim_type="lever_action",
                            fact_ids=lf_fids,
                            lever_id=lf.lever_id,
                        )
                    )
                    break
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims[:4])

    # Slide 13: Audit Manifest Note
    if slide_id == "audit_manifest":
        ov_cnt = len(bundle.applied_overrides)
        nm_cnt = sum(1 for f in bundle.facts if not f.eligible or f.formatted == "n/m")
        warn_cnt = manifest_summary.get("quality_warning_count", 0) if manifest_summary else 0
        claims = [
            _static_claim(
                f"Toàn bộ số liệu được tái lập từ dữ liệu gốc (SHA-256 kiểm chứng), "
                f"áp dụng {ov_cnt} rating_overrides, {nm_cnt} fact n/m/bị chặn, {warn_cnt} cảnh báo Quality Gate."
            ),
            _static_claim("Chi tiết JSON chuẩn (allow_nan=False) và 7 bảng CSV được lưu trong thư mục audit/."),
        ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    # Slide 14: Closing
    if slide_id == "closing":
        if section_key == "closing_title":
            return StructuredSlideDraft(
                slide_id=slide_id, section_key=section_key, claims=[_static_claim("CẢM ƠN & HỎI ĐÁP")]
            )
        out_path_txt = manifest_summary.get("audit_dir", "out/") if manifest_summary else "out/"
        claims = [
            _static_claim(f"Báo cáo Box Rec — {site_name} ({labels.full_label})"),
            _static_claim(f"Thư mục kiểm toán & biểu đồ: {out_path_txt}"),
        ]
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims)

    raise ValueError(f"Không hỗ trợ fallback cho ({slide_id}, {section_key}).")


def build_fallback_deck(
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    *,
    period_notes: Optional[str] = None,
    manifest_summary: Optional[dict[str, Any]] = None,
) -> dict[tuple[str, str], StructuredSlideDraft]:
    """Generate deterministic StructuredSlideDrafts for every text_box across all 14 slides."""
    drafts: dict[tuple[str, str], StructuredSlideDraft] = {}
    for slide in deck_spec.slides:
        for tb in slide.text_boxes:
            drafts[(slide.id, tb.name)] = build_fallback_section(
                slide.id,
                tb.name,
                bundle,
                site_config,
                deck_spec,
                period_notes=period_notes,
                manifest_summary=manifest_summary,
            )
    return drafts
