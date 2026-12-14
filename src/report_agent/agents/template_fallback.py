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
)

_METRIC_DICT_PATH = Path(__file__).resolve().parents[3] / "knowledge" / "metric_dictionary.yaml"


def _load_footnotes() -> dict[str, str]:
    if _METRIC_DICT_PATH.exists():
        raw = yaml.safe_load(_METRIC_DICT_PATH.read_text(encoding="utf-8")) or {}
        fn = raw.get("footnotes")
        if isinstance(fn, dict):
            return {str(k): str(v) for k, v in fn.items()}
    return {
        "slide_6": "Phạm vi: toàn bộ box có tiền tố tn_detail_* theo thiết bị; Tỷ lệ Click/PV Site tính trên tổng Pageview toàn site.",
        "slide_7": "Tỷ trọng tính trên tổng click 4 nhóm box nội bộ (chưa gồm Google/Social/Direct); nhóm Box rec ở Detail bao gồm cả impression cross-device đã biết.",
        "slide_9": "Exit View (%) tính theo trọng số Total View; Depth tính theo trọng số Total Click trên ngày có click (n/m nếu < 30 click); User View là user-box-days/ngày.",
        "slide_10": "Exit View (%) trọng số Total View; Depth trọng số Total Click; User View là user-box-days/ngày. Đối soát Hình 3: Σ 7 box rec bảng + Cross-device (đã biết) = Tổng Click/ngày Box rec ở Detail.",
    }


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
    footnotes = _load_footnotes()
    labels = bundle.period.labels
    site_name = site_config.metadata.site_display_name
    fmap = {f.fact_id: f for f in bundle.facts}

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
            claims = [
                _static_claim("1. Xác lập mốc traffic nền toàn site (Pageviews, Users, Duration) cho PC & Mobile."),
                _static_claim("2. Đánh giá 100% các box thuộc Detail Page với phân loại 2 tầng & độ bền cùng-thứ."),
                _static_claim("3. Đo lường hiệu quả Tin liên quan BTV vs Thuật toán (ALG) và điểm nghẽn funnel PC."),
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
            else:
                # Fallback to first available lever rule with a valid full fact
                lr = site_config.lever_rules[idx % len(site_config.lever_rules)]
                any_fid = next(f.fact_id for f in bundle.facts if f.eligible and f.period in {"full", "wow"})
                claims = [
                    StructuredClaim(
                        claim_type="lever_action",
                        fact_ids=[any_fid],
                        hedge_level="firm",
                        lever_id=lr.lever_id,
                    )
                ]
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
            claims = [
                _static_claim("Quy ước phân loại 2 tầng & sơ đồ 5 tầng UI PC."),
                _static_claim("Bảng KPI 12 cột chi tiết từng box — PC Detail."),
                _static_claim("Bảng KPI 12 cột chi tiết từng box — Mobile Detail."),
            ]
        else:
            claims = [
                _static_claim("Đối đầu Tin liên quan: BTV vs Thuật toán (ALG)."),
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
            claims = [
                _static_claim(f"1. Tầng 1 (Máy): Đạt ngưỡng khi CTR >= {t.ctr_good}% và CTP >= {t.ctp_good}% (trên float gốc)."),
                _static_claim(f"2. Cờ sát ngưỡng đối xứng ±{t.near_threshold_margin_pct}% để nhận diện ca cận ngưỡng."),
                _static_claim("3. Tầng 2 (Biên tập): rating_overrides chỉ áp cho nhóm Chưa đạt ngưỡng, ghi vào manifest."),
                _static_claim("4. Kiểm định độ bền: 7 cặp cùng-thứ & leave-one-pair-out; box < 50 click/ngày gắn n/m."),
            ]
        else:
            pc_tiers = [f"Tầng {tr.tier} ({tr.zone}): {', '.join(tr.boxes)}" for tr in site_config.ui_layout.pc.tiers]
            claims = [
                _static_claim("Sơ đồ UI PC (verified — 5 tầng): " + "; ".join(pc_tiers[:3]) + "."),
                _static_claim("Tầng dưới PC: " + "; ".join(pc_tiers[3:]) + " (ngăn cách Tầng 3–4 bởi dải 3 banner QC)."),
                _static_claim(
                    f"Sơ đồ UI Mobile: trạng thái '{site_config.ui_layout.mob.status}' — "
                    "tắt toàn bộ claim vị trí UI, funnel drop và dải banner QC trên Mobile."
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

        waste_fids = _eligible_fact_ids(
            bundle,
            [
                "box.pc.boxcate_1_13.view_share.full",
                "box.pc.boxcate_1_13.click_share.full",
                "box.pc.boxcate_1_13.efficiency_ratio.full",
            ],
        )
        if waste_fids:
            claims.append(StructuredClaim(claim_type="waste_view", fact_ids=waste_fids, lever_id="waste_view_boxcate"))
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

    # Slide 11: BTV vs ALG & PC Funnel
    if slide_id == "btv_vs_alg":
        ba_map = {r.device: r for r in bundle.btv_vs_alg}
        pc_ctype = "btv_vs_alg_matched" if ba_map["pc"].exposure_matched else "btv_vs_alg_unmatched"
        mob_ctype = "btv_vs_alg_matched" if ba_map["mob"].exposure_matched else "btv_vs_alg_unmatched"
        claims = [
            StructuredClaim(
                claim_type=pc_ctype,
                fact_ids=_eligible_fact_ids(
                    bundle,
                    ["btv_vs_alg.pc.ctr_ratio.full", "btv_vs_alg.pc.ctp_ratio.full", "btv_vs_alg.pc.uv_diff.full"],
                ),
            ),
            StructuredClaim(
                claim_type=mob_ctype,
                fact_ids=_eligible_fact_ids(
                    bundle,
                    ["btv_vs_alg.mob.ctr_ratio.full", "btv_vs_alg.mob.ctp_ratio.full", "btv_vs_alg.mob.uv_diff.full"],
                ),
            ),
        ]
        pc_fn_fids = _eligible_fact_ids(bundle, ["funnel.pc.foryou2_to_cothebanquantam.drop.full"])
        if pc_fn_fids:
            claims.append(
                StructuredClaim(
                    claim_type="pc_funnel_drop",
                    fact_ids=pc_fn_fids,
                    lever_id="pc_funnel_ad_band",
                )
            )
        claims.append(
            StructuredClaim(
                claim_type="lever_action",
                fact_ids=_eligible_fact_ids(bundle, ["btv_vs_alg.pc.ctr_ratio.full", "btv_vs_alg.mob.ctr_ratio.full"]),
                lever_id="btv_vs_alg_gap",
            )
        )
        return StructuredSlideDraft(slide_id=slide_id, section_key=section_key, claims=claims[:4])

    # Slide 12: PC vs Mobile Divergence & Robustness
    if slide_id == "pc_mob_divergence":
        claims = [_mover_claim_for_box("mob", "foryou1", bundle)]
        # Add outlier note (either specific outlier or outlier.none)
        mob_outliers = [f.fact_id for f in bundle.facts if f.fact_id.startswith("outlier.mob.")]
        if mob_outliers:
            claims.append(StructuredClaim(claim_type="outlier_note", fact_ids=[mob_outliers[0]]))
        elif "outlier.none" in fmap:
            claims.append(StructuredClaim(claim_type="outlier_note", fact_ids=["outlier.none"]))

        # Add strongest robust Mobile mover (excluding foryou1) or empty-group fallback
        mob_movers = bundle.movers["mob"]
        robust_cand = next(
            (e for e in mob_movers.negative_movers if e.robust and e.box_id != "foryou1"),
            None,
        ) or next(
            (e for e in mob_movers.positive_movers if e.robust and e.box_id != "foryou1"),
            None,
        )
        if robust_cand is not None:
            claims.append(_mover_claim_for_box("mob", robust_cand.box_id, bundle))
        elif "movers.mob.negative.empty" in fmap:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.mob.negative.empty"]))
        elif "movers.mob.positive.empty" in fmap:
            claims.append(StructuredClaim(claim_type="empty_group", fact_ids=["movers.mob.positive.empty"]))

        claims.append(
            StructuredClaim(
                claim_type="lever_action",
                fact_ids=_eligible_fact_ids(bundle, ["box.pc.foryou1.exit_view.full", "box.pc.foryou1.click.wow"]),
                lever_id="foryou1_retention_role",
            )
        )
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
