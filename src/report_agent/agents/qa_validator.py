"""5-gate deterministic QA Validator for StructuredSlideDraft + RenderedDraft."""

from __future__ import annotations

import re
from typing import Optional

from report_agent.render.claim_renderer import RenderedDraft, SUPPORTED_CLAIM_TYPES, render_slide_draft
from report_agent.schemas import DeckSpec, Fact, MetricsBundle, QaIssue, QaResult, SiteConfig, StructuredSlideDraft

_UNIVERSAL_NUMBER_WHITELIST: tuple[str, ...] = (
    r"(?:\b(?:ngày|từ|đến|kỳ|tuần|thứ\s*[2-7]|chủ\s*nhật)\s+|[–\-]\s*)(?:0?[1-9]|[12]\d|3[01])/(?:0?[1-9]|1[0-2])(?:/\d{4})?\b",
    r"\b(?:0?[1-9]|[12]\d|3[01])/(?:0?[1-9]|1[0-2])/\d{4}\b",
    r"\bHình\s*[1-5]\b",
    r"\b100%",
    r"\b2\s*tuần\b",
    r"\b14\s*ngày\b",
)
_PC_UNKNOWN_LAYOUT_RE = re.compile(
    r"(tầng\s*\d+|dải\s*\d*\s*banner|banner\s*QC|funnel\s*drop|giữa\s*thân\s*bài|dưới\s*bình\s*luận)",
    re.IGNORECASE,
)
_DOUBLE_SIGN_RE = re.compile(r"\b(tăng|giảm)\s+[+\-]\d", re.IGNORECASE)
_SLIDE3_TIER_SECTIONS = {"tier_good", "tier_neutral", "tier_weak"}
_SLIDE_REQUIRED_DEVICE: dict[str, str] = {
    "pc_kpi_table": "pc",
    "mob_kpi_table": "mob",
}


def _check_claim_fact_compatibility(claim_type: str, cited_facts: list[Fact]) -> Optional[str]:
    """Verify claim_type matches the entity/metric of its cited facts."""
    if not cited_facts or claim_type in {"static_note", "lever_action"}:
        return None
    if claim_type == "traffic_baseline":
        bad = [f.fact_id for f in cited_facts if f.entity != "traffic"]
        if bad:
            return f"claim_type 'traffic_baseline' chỉ được trích fact entity='traffic', phát hiện {bad}."
    elif claim_type == "detail_vs_baseline":
        bad = [f.fact_id for f in cited_facts if f.entity not in {"detail", "traffic"}]
        if bad or not any(f.entity == "detail" for f in cited_facts):
            return "claim_type 'detail_vs_baseline' bắt buộc trích fact Detail (và tùy chọn Traffic nền)."
    elif claim_type == "internal_share":
        bad = [f.fact_id for f in cited_facts if f.entity != "chart3"]
        if bad:
            return f"claim_type 'internal_share' chỉ được trích fact entity='chart3', phát hiện {bad}."
    elif claim_type == "tier_box_summary":
        bad = [
            f.fact_id
            for f in cited_facts
            if f.entity != "box" or f.metric not in {"ctr", "ctp"} or f.box_id == "cross_device_known"
        ]
        if bad:
            return f"claim_type 'tier_box_summary' chỉ được trích fact CTR/CTP của box chính, phát hiện {bad}."
    elif claim_type in {"mover_contrib", "mover_single_day_dominated"}:
        bad = [
            f.fact_id
            for f in cited_facts
            if f.entity != "box" or f.metric not in {"contrib_pp", "click_wow_pct", "leave_one_pair_out_wow_pct"}
        ]
        if bad:
            return f"claim_type '{claim_type}' chỉ được trích fact biến động WoW/contrib của box, phát hiện {bad}."
    elif claim_type in {"btv_vs_alg_matched", "btv_vs_alg_unmatched"}:
        bad = [
            f.fact_id
            for f in cited_facts
            if not (f.entity == "btv_vs_alg" or (f.entity == "box" and f.metric in {"ctr", "ctp"}))
        ]
        if bad or not any(f.entity == "btv_vs_alg" for f in cited_facts):
            return f"claim_type '{claim_type}' bắt buộc trích fact btv_vs_alg (tùy chọn CTR/CTP box), phát hiện {bad}."
    elif claim_type == "pc_funnel_drop":
        bad = [
            f.fact_id
            for f in cited_facts
            if not (f.entity == "funnel" or (f.entity == "box" and f.metric == "view_per_day"))
        ]
        if bad or not any(f.entity == "funnel" for f in cited_facts):
            return f"claim_type 'pc_funnel_drop' bắt buộc trích fact entity='funnel', phát hiện {bad}."
    elif claim_type == "waste_view":
        bad = [
            f.fact_id
            for f in cited_facts
            if f.entity != "box" or f.metric not in {"view_share", "click_share", "efficiency_ratio"}
        ]
        if bad:
            return f"claim_type 'waste_view' chỉ được trích fact view_share/click_share/efficiency_ratio, phát hiện {bad}."
    elif claim_type == "empty_group":
        bad = [f.fact_id for f in cited_facts if f.entity != "movers" or f.metric != "empty_group"]
        if bad:
            return f"claim_type 'empty_group' chỉ được trích fact movers.*.empty, phát hiện {bad}."
    elif claim_type == "outlier_note":
        bad = [f.fact_id for f in cited_facts if f.entity != "outlier"]
        if bad:
            return f"claim_type 'outlier_note' chỉ được trích fact entity='outlier', phát hiện {bad}."
    return None


def _find_textbox_spec(deck_spec: DeckSpec, slide_id: str, section_key: str):
    slide = next((s for s in deck_spec.slides if s.id == slide_id), None)
    if slide is None:
        return None
    return next((tb for tb in slide.text_boxes if tb.name == section_key), None)


def validate_slide_draft(
    draft: StructuredSlideDraft,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    *,
    rendered: Optional[RenderedDraft] = None,
    allow_free_commentary: bool = False,
) -> QaResult:
    """Run all 5 measurable QA gates on a StructuredSlideDraft."""
    issues: list[QaIssue] = []
    facts_map = {f.fact_id: f for f in bundle.facts}
    lever_map = {lr.lever_id: lr for lr in site_config.lever_rules}
    lever_ids = set(lever_map.keys())
    btv_alg_map = {r.device: r for r in bundle.btv_vs_alg}
    fact_to_finding_types: dict[str, set[str]] = {}
    for fn in bundle.findings:
        for fid in fn.fact_ids:
            fact_to_finding_types.setdefault(fid, set()).add(fn.finding_type)

    # ------------------------------------------------------------------
    # Gate 1: Fact Integrity & Eligibility
    # ------------------------------------------------------------------
    if not draft.claims:
        issues.append(
            QaIssue(
                gate="fact_integrity",
                slide_id=draft.slide_id,
                message=f"Draft ({draft.slide_id}/{draft.section_key}) không có claim nào.",
            )
        )

    for claim in draft.claims:
        if claim.claim_type not in SUPPORTED_CLAIM_TYPES:
            issues.append(
                QaIssue(
                    gate="fact_integrity",
                    slide_id=draft.slide_id,
                    message=f"claim_type không hợp lệ: '{claim.claim_type}'.",
                    fact_ids=list(claim.fact_ids),
                )
            )

        if claim.claim_type != "static_note":
            if not claim.fact_ids:
                issues.append(
                    QaIssue(
                        gate="fact_integrity",
                        slide_id=draft.slide_id,
                        message=f"Claim '{claim.claim_type}' phải gắn ít nhất 1 fact_id.",
                    )
                )
            if claim.lever_id is not None and claim.lever_id not in lever_ids:
                issues.append(
                    QaIssue(
                        gate="fact_integrity",
                        slide_id=draft.slide_id,
                        message=f"lever_id không tồn tại trong YAML: '{claim.lever_id}'.",
                        fact_ids=list(claim.fact_ids),
                    )
                )
            if claim.claim_type == "lever_action" and not claim.lever_id:
                issues.append(
                    QaIssue(
                        gate="fact_integrity",
                        slide_id=draft.slide_id,
                        message="Claim 'lever_action' bắt buộc có lever_id.",
                        fact_ids=list(claim.fact_ids),
                    )
                )

        for fid in claim.fact_ids:
            fact = facts_map.get(fid)
            if fact is None:
                issues.append(
                    QaIssue(
                        gate="fact_integrity",
                        slide_id=draft.slide_id,
                        message=f"fact_id không tồn tại trong bundle.facts: '{fid}'.",
                        fact_ids=[fid],
                    )
                )
            elif not fact.eligible:
                issues.append(
                    QaIssue(
                        gate="fact_integrity",
                        slide_id=draft.slide_id,
                        message=f"Cấm sử dụng fact có eligible=False (n/m hoặc bị chặn): '{fid}'.",
                        fact_ids=[fid],
                    )
                )

        if claim.claim_type != "static_note":
            cited_valid = [facts_map[fid] for fid in claim.fact_ids if fid in facts_map]
            compat_err = _check_claim_fact_compatibility(claim.claim_type, cited_valid)
            if compat_err is not None:
                issues.append(
                    QaIssue(
                        gate="fact_integrity",
                        slide_id=draft.slide_id,
                        message=compat_err,
                        fact_ids=list(claim.fact_ids),
                    )
                )

    # ------------------------------------------------------------------
    # Gate 2: Scope & Device Guard
    # ------------------------------------------------------------------
    is_slide3 = draft.slide_id == "executive_summary"
    mob_unknown = site_config.ui_layout.mob.status == "unknown"
    pc_unknown_funnel = (
        site_config.ui_layout.pc.status == "unknown" or not site_config.ui_layout.pc.allow_funnel_claims
    )
    pc_unknown_layout = (
        site_config.ui_layout.pc.status == "unknown" or not site_config.ui_layout.pc.allow_layout_claims
    )

    for claim in draft.claims:
        if claim.claim_type == "static_note":
            continue
        cited_facts = [facts_map[fid] for fid in claim.fact_ids if fid in facts_map]
        lever_obj = lever_map.get(claim.lever_id) if claim.lever_id else None
        is_pc_layout_lever = (
            lever_obj is not None
            and lever_obj.device_scope == "pc"
            and lever_obj.evidence_tag == "[GIẢ THUYẾT LAYOUT]"
        )

        req_slide_dev = _SLIDE_REQUIRED_DEVICE.get(draft.slide_id)
        if req_slide_dev is not None:
            wrong_dev_fids = [f.fact_id for f in cited_facts if f.device != req_slide_dev]
            if wrong_dev_fids:
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message=(
                            f"Slide '{draft.slide_id}' chỉ được phép trích fact thiết bị '{req_slide_dev}', "
                            f"phát hiện {wrong_dev_fids}."
                        ),
                        fact_ids=wrong_dev_fids,
                    )
                )

        if lever_obj is not None and cited_facts:
            fact_devices = {f.device for f in cited_facts if f.device in ("pc", "mob")}
            if lever_obj.device_scope != "both" and (
                not fact_devices or any(d != lever_obj.device_scope for d in fact_devices)
            ):
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message=(
                            f"lever_id '{lever_obj.lever_id}' có device_scope='{lever_obj.device_scope}' "
                            f"không khớp thiết bị {sorted(fact_devices)} của fact_ids."
                        ),
                        fact_ids=list(claim.fact_ids),
                    )
                )

            cited_finding_types: set[str] = set()
            for f in cited_facts:
                cited_finding_types.update(fact_to_finding_types.get(f.fact_id, set()))
            cited_box_ids = {f.box_id for f in cited_facts if f.box_id}

            if lever_obj.box_ids:
                box_ok = bool(cited_box_ids) and cited_box_ids.issubset(set(lever_obj.box_ids))
                if not box_ok:
                    issues.append(
                        QaIssue(
                            gate="scope_device_guard",
                            slide_id=draft.slide_id,
                            message=(
                                f"lever_id '{lever_obj.lever_id}' chỉ áp dụng cho box {lever_obj.box_ids}, "
                                f"không khớp fact_ids ({sorted(cited_box_ids) or 'không có box_id'})."
                            ),
                            fact_ids=list(claim.fact_ids),
                        )
                    )
            else:
                finding_ok = bool(cited_finding_types & set(lever_obj.finding_types))
                if not finding_ok:
                    issues.append(
                        QaIssue(
                            gate="scope_device_guard",
                            slide_id=draft.slide_id,
                            message=(
                                f"lever_id '{lever_obj.lever_id}' (finding_types={lever_obj.finding_types}) "
                                f"không khớp finding của fact_ids ({sorted(cited_finding_types)})."
                            ),
                            fact_ids=list(claim.fact_ids),
                        )
                    )

        if is_slide3:
            bad_period = [f for f in cited_facts if f.period not in {"full", "wow"}]
            if bad_period:
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message=(
                            "Slide 3 chỉ được phép dùng fact có period in {'full', 'wow'}, "
                            f"phát hiện {[f.fact_id for f in bad_period]}."
                        ),
                        fact_ids=[f.fact_id for f in bad_period],
                    )
                )

        if mob_unknown:
            if any(fid.startswith("funnel.mob") for fid in claim.fact_ids):
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message="ui_layout.mob.status == unknown; cấm fact funnel Mobile.",
                        fact_ids=list(claim.fact_ids),
                    )
                )
            has_mob_fact = any(f.device == "mob" for f in cited_facts)
            if (has_mob_fact or draft.slide_id == "mob_kpi_table") and (
                claim.claim_type == "pc_funnel_drop" or is_pc_layout_lever
            ):
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message="ui_layout.mob.status == unknown; cấm claim vị trí/funnel/banner QC cho Mobile.",
                        fact_ids=list(claim.fact_ids),
                    )
                )

        if pc_unknown_funnel and (
            claim.claim_type == "pc_funnel_drop" or any(fid.startswith("funnel.pc") for fid in claim.fact_ids)
        ):
            issues.append(
                QaIssue(
                    gate="scope_device_guard",
                    slide_id=draft.slide_id,
                    message="ui_layout.pc.status == unknown hoặc tắt funnel; cấm claim/fact pc_funnel_drop.",
                    fact_ids=list(claim.fact_ids),
                )
            )

        if pc_unknown_layout:
            has_pc_fact = any(f.device == "pc" for f in cited_facts)
            if (has_pc_fact or draft.slide_id == "pc_kpi_table") and is_pc_layout_lever:
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message="ui_layout.pc.status == unknown hoặc tắt layout; cấm dùng lever layout PC.",
                        fact_ids=list(claim.fact_ids),
                    )
                )

        if claim.claim_type in {"btv_vs_alg_matched", "btv_vs_alg_unmatched"}:
            if not btv_alg_map:
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message=f"bundle.btv_vs_alg rỗng; cấm dùng claim '{claim.claim_type}'.",
                        fact_ids=list(claim.fact_ids),
                    )
                )
            else:
                for dev in {f.device for f in cited_facts if f.device in ("pc", "mob")}:
                    ba = btv_alg_map.get(dev)
                    if ba is None:
                        issues.append(
                            QaIssue(
                                gate="scope_device_guard",
                                slide_id=draft.slide_id,
                                message=(
                                    f"Thiết bị '{dev}' không có trong bundle.btv_vs_alg; "
                                    f"cấm dùng '{claim.claim_type}'."
                                ),
                                fact_ids=list(claim.fact_ids),
                            )
                        )
                    elif claim.claim_type == "btv_vs_alg_matched" and not ba.exposure_matched:
                        issues.append(
                            QaIssue(
                                gate="scope_device_guard",
                                slide_id=draft.slide_id,
                                message=(
                                    f"Thiết bị '{dev}' có exposure_matched=False; cấm dùng 'btv_vs_alg_matched', "
                                    "bắt buộc dùng 'btv_vs_alg_unmatched'."
                                ),
                                fact_ids=list(claim.fact_ids),
                            )
                        )

    # Render once if not provided so Gates 2b, 3, 4, 5 inspect final text
    rendered_draft = rendered or render_slide_draft(draft, bundle, site_config)

    if pc_unknown_layout:
        for cb in rendered_draft.claim_bullets:
            if cb["claim_type"] == "static_note":
                continue
            targets_pc = (
                ("pc" in cb["devices"])
                or (draft.slide_id == "pc_kpi_table")
                or (cb["claim_type"] == "free_commentary" and ("pc" in cb["devices"] or not cb["devices"]))
            )
            if targets_pc and _PC_UNKNOWN_LAYOUT_RE.search(cb["text"]):
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message=(
                            "ui_layout.pc.status == unknown; cấm từ khóa suy diễn tầng/vị trí/banner QC trên PC "
                            f"(text: {cb['text']!r})."
                        ),
                        fact_ids=list(cb["fact_ids"]),
                    )
                )

    if is_slide3 and draft.section_key in _SLIDE3_TIER_SECTIONS:
        for cb in rendered_draft.claim_bullets:
            if cb["claim_type"] == "tier_box_summary":
                if "(PC)" not in cb["text"] and "(Mob)" not in cb["text"]:
                    issues.append(
                        QaIssue(
                            gate="scope_device_guard",
                            slide_id=draft.slide_id,
                            message="Slide 3 bắt buộc gắn nhãn thiết bị '(PC)' hoặc '(Mob)' cạnh tên box.",
                            fact_ids=list(cb["fact_ids"]),
                        )
                    )

    # ------------------------------------------------------------------
    # Gate 3: Zero Unanchored Numbers & Free Commentary Guard
    # ------------------------------------------------------------------
    if draft.free_commentary and draft.free_commentary.strip():
        min_pp = float(site_config.thresholds.mover_min_abs_contrib_pp)
        min_pp_variants = {f"{min_pp:g}", f"{min_pp:.1f}", f"{min_pp:.2f}"}
        pp_alt = "|".join(
            re.escape(v).replace(r"\.", r"[.,]")
            for v in sorted(min_pp_variants, key=len, reverse=True)
        )
        dynamic_pp_whitelist = rf"±\s*(?:{pp_alt})"

        cleaned = draft.free_commentary.strip()
        for pat in (*_UNIVERSAL_NUMBER_WHITELIST, dynamic_pp_whitelist, *site_config.qa_whitelist_patterns):
            cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
        leaked_nums = re.findall(r"\d+(?:[.,]\d+)?%?", cleaned)
        if leaked_nums:
            issues.append(
                QaIssue(
                    gate="zero_unanchored_numbers",
                    slide_id=draft.slide_id,
                    message=f"free_commentary chứa chữ số KPI ngoài whitelist tĩnh: {leaked_nums}.",
                )
            )
        if not allow_free_commentary:
            issues.append(
                QaIssue(
                    gate="free_commentary_disabled",
                    slide_id=draft.slide_id,
                    message=(
                        "free_commentary bị tắt mặc định để chặn số viết bằng chữ và suy diễn nhân quả tự do; "
                        "bắt buộc đặt free_commentary=None."
                    ),
                )
            )

    for bullet in rendered_draft.bullets:
        if _DOUBLE_SIGN_RE.search(bullet):
            issues.append(
                QaIssue(
                    gate="zero_unanchored_numbers",
                    slide_id=draft.slide_id,
                    message=f"Phát hiện lỗi lặp dấu sau động từ tăng/giảm: {bullet!r}.",
                )
            )

    # ------------------------------------------------------------------
    # Gate 4: Forbidden Claims & Robustness Regex
    # ------------------------------------------------------------------
    for cb in rendered_draft.claim_bullets:
        if cb["claim_type"] == "mover_contrib" and cb["has_unrobust_fact"]:
            issues.append(
                QaIssue(
                    gate="forbidden_claims",
                    slide_id=draft.slide_id,
                    message="Fact có robust=False cấm dùng 'mover_contrib'; bắt buộc dùng 'mover_single_day_dominated'.",
                    fact_ids=list(cb["fact_ids"]),
                )
            )

    for rule in site_config.forbidden_claim_patterns:
        rx = re.compile(rule.pattern, re.IGNORECASE)
        for cb in rendered_draft.claim_bullets:
            text = cb["text"]
            applies = False
            if rule.scope == "all":
                applies = True
            elif rule.scope == "data_claim":
                applies = cb["evidence_tag"] in {"[DATA]", "[CẦN KIỂM CHỨNG]"}
            elif rule.scope == "unrobust_claim":
                applies = bool(cb["has_unrobust_fact"])
            elif rule.scope == "mob_claim":
                applies = ("mob" in cb["devices"]) or (draft.slide_id == "mob_kpi_table")
            elif rule.scope == "pc_claim":
                applies = ("pc" in cb["devices"]) or (draft.slide_id == "pc_kpi_table")

            if applies and rx.search(text):
                issues.append(
                    QaIssue(
                        gate="forbidden_claims",
                        slide_id=draft.slide_id,
                        message=f"Vi phạm quy tắc cấm '{rule.id}': {rule.reason} (text: {text!r}).",
                        fact_ids=list(cb["fact_ids"]),
                    )
                )

    # ------------------------------------------------------------------
    # Gate 5: Layout Budget Check (slide_spec.yaml)
    # ------------------------------------------------------------------
    tb_spec = _find_textbox_spec(deck_spec, draft.slide_id, draft.section_key)
    if tb_spec is None:
        issues.append(
            QaIssue(
                gate="layout_budget",
                slide_id=draft.slide_id,
                message=f"Không tìm thấy khung ({draft.slide_id}, {draft.section_key}) trong slide_spec.yaml.",
            )
        )
    else:
        if not rendered_draft.bullets or not rendered_draft.full_text.strip():
            issues.append(
                QaIssue(
                    gate="layout_budget",
                    slide_id=draft.slide_id,
                    message=f"Khung ({draft.slide_id}, {draft.section_key}) bị rỗng.",
                )
            )
        if len(rendered_draft.bullets) > tb_spec.max_bullets:
            issues.append(
                QaIssue(
                    gate="layout_budget",
                    slide_id=draft.slide_id,
                    message=(
                        f"Khung ({draft.slide_id}, {draft.section_key}) có {len(rendered_draft.bullets)} bullets, "
                        f"vượt giới hạn max_bullets={tb_spec.max_bullets}."
                    ),
                )
            )
        actual_len = len(rendered_draft.full_text)
        if actual_len > int(tb_spec.max_chars):
            issues.append(
                QaIssue(
                    gate="layout_budget",
                    slide_id=draft.slide_id,
                    message=(
                        f"Khung ({draft.slide_id}, {draft.section_key}) vượt ngân sách ký tự: "
                        f"len={actual_len} > max_chars={tb_spec.max_chars} "
                        f"(đã tính sẵn hệ số tiếng Việt {deck_spec.budget_formula.vi_diacritic_factor}x)."
                    ),
                )
            )

    return QaResult(passed=(len(issues) == 0), issues=issues)
