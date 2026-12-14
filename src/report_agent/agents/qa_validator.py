"""5-gate deterministic QA Validator for StructuredSlideDraft + RenderedDraft."""

from __future__ import annotations

import re
from typing import Optional

from report_agent.render.claim_renderer import RenderedDraft, SUPPORTED_CLAIM_TYPES, render_slide_draft
from report_agent.schemas import DeckSpec, MetricsBundle, QaIssue, QaResult, SiteConfig, StructuredSlideDraft

_STATIC_NUMBER_WHITELIST: tuple[str, ...] = (
    r"\b\d{1,2}/\d{1,2}(?:/\d{4})?\b",
    r"\bboxcate\s*1\s*[–\-]\s*13\b",
    r"\b3\s*banner\s*QC\b",
    r"\b7\s*ảnh\b",
    r"\b5\s*tầng\b",
    r"\bHình\s*[1-5]\b",
    r"\b100%",
    r"\b2\s*tuần\b",
    r"\b14\s*ngày\b",
    r"±\s*0[.,]5",
)
_DOUBLE_SIGN_RE = re.compile(r"\b(tăng|giảm)\s+[+\-]\d", re.IGNORECASE)
_SLIDE3_TIER_SECTIONS = {"tier_good", "tier_neutral", "tier_weak"}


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
) -> QaResult:
    """Run all 5 measurable QA gates on a StructuredSlideDraft."""
    issues: list[QaIssue] = []
    facts_map = {f.fact_id: f for f in bundle.facts}
    lever_ids = {lr.lever_id for lr in site_config.lever_rules}
    btv_alg_map = {r.device: r for r in bundle.btv_vs_alg}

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

    # ------------------------------------------------------------------
    # Gate 2: Scope & Device Guard
    # ------------------------------------------------------------------
    is_slide3 = draft.slide_id == "executive_summary"
    mob_unknown = site_config.ui_layout.mob.status == "unknown"

    for claim in draft.claims:
        if claim.claim_type == "static_note":
            continue
        cited_facts = [facts_map[fid] for fid in claim.fact_ids if fid in facts_map]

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
                claim.claim_type == "pc_funnel_drop" or claim.lever_id == "pc_funnel_ad_band"
            ):
                issues.append(
                    QaIssue(
                        gate="scope_device_guard",
                        slide_id=draft.slide_id,
                        message="ui_layout.mob.status == unknown; cấm claim vị trí/funnel/banner QC cho Mobile.",
                        fact_ids=list(claim.fact_ids),
                    )
                )

        if claim.claim_type == "btv_vs_alg_matched":
            for dev in {f.device for f in cited_facts if f.device in ("pc", "mob")}:
                ba = btv_alg_map.get(dev)
                if ba is not None and not ba.exposure_matched:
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
    # Gate 3: Zero Unanchored Numbers
    # ------------------------------------------------------------------
    if draft.free_commentary and draft.free_commentary.strip():
        cleaned = draft.free_commentary.strip()
        for pat in _STATIC_NUMBER_WHITELIST:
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
