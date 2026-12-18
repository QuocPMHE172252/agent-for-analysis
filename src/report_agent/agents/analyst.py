"""Grounded Narrative Analyst Agent (per-slide fact slicing + QA retry <= 2 + fallback)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from report_agent.agents.qa_validator import validate_slide_draft
from report_agent.agents.template_fallback import build_fallback_deck, build_fallback_section
from report_agent.llm.client import (
    GeminiClient,
    LlmAuthError,
    LlmCallTrace,
    LlmClientError,
    LlmModelNotFoundError,
    LlmRateLimitError,
    LlmResponseParseError,
    LlmTimeoutError,
)
from report_agent.render.claim_renderer import DEFAULT_EMPTY_PERIOD_NOTES, RenderedDraft, render_slide_draft
from report_agent.schemas import (
    DeckSpec,
    Fact,
    Finding,
    MetricsBundle,
    QaIssue,
    QaResult,
    SiteConfig,
    StructuredSlideDraft,
)

LLM_TARGET_SECTIONS: tuple[tuple[str, str], ...] = (
    ("executive_summary", "rec_priority_1"),
    ("executive_summary", "rec_priority_2"),
    ("site_traffic_overview", "insights_body"),
    ("detail_overview", "insights_body"),
    ("internal_navigation_share", "insights_body"),
    ("pc_kpi_table", "summary_box"),
    ("mob_kpi_table", "summary_box"),
    ("btv_vs_alg", "insights_body"),
    ("pc_mob_divergence", "insights_body"),
)


@dataclass
class NarrativeGenerationResult:
    """Complete narrative drafts, rendered bullets, QA statuses, and LLM audit traces."""

    drafts: dict[tuple[str, str], StructuredSlideDraft]
    rendered_drafts: dict[tuple[str, str], RenderedDraft]
    qa_results: dict[tuple[str, str], QaResult]
    narrative_source: str  # "gemini" | "fallback"
    model_id: Optional[str] = None
    llm_traces: list[dict[str, Any]] = field(default_factory=list)
    fallback_sections: list[str] = field(default_factory=list)
    llm_sections_succeeded: int = 0
    llm_sections_total: int = 0
    token_usage: dict[str, int] = field(default_factory=dict)


_KPI_SUMMARY_BOX_METRICS: set[str] = {
    "contrib_pp",
    "click_wow_pct",
    "leave_one_pair_out_wow_pct",
    "view_share",
    "click_share",
    "efficiency_ratio",
}


def _section_fact_filter(
    slide_id: str,
    section_key: str,
    fact: Fact,
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> bool:
    if not fact.eligible:
        return False
    allow_funnel = site_config.ui_layout.pc.allow_funnel_claims
    if slide_id == "executive_summary":
        if fact.period not in {"full", "wow"}:
            return False
        if section_key in {"tier_good", "tier_neutral", "tier_weak"}:
            return (
                fact.entity == "box"
                and fact.box_id != "cross_device_known"
                and fact.metric in {"ctr", "ctp"}
                and fact.period == "full"
            )
        allowed_entities = {"detail", "traffic"}
        if bundle.btv_vs_alg:
            allowed_entities.add("btv_vs_alg")
        if allow_funnel:
            allowed_entities.add("funnel")
        return fact.entity in allowed_entities or (
            fact.entity == "box"
            and fact.box_id != "cross_device_known"
            and fact.metric
            in {
                "contrib_pp",
                "click_wow_pct",
                "leave_one_pair_out_wow_pct",
                "view_share",
                "click_share",
                "efficiency_ratio",
                "exit_view",
            }
        )
    if slide_id == "site_traffic_overview":
        return fact.entity == "traffic"
    if slide_id == "detail_overview":
        return fact.entity in {"detail", "traffic"} and fact.metric in {
            "click_wow_pct",
            "view_wow_pct",
            "ctr_pct",
            "ctr_wow_pct",
            "pv_wow_pct",
            "growth_ratio",
            "baseline_state",
        }
    if slide_id == "internal_navigation_share":
        return fact.entity == "chart3"
    if slide_id == "pc_kpi_table":
        return (
            fact.device == "pc"
            and (
                fact.entity == "movers"
                or (
                    fact.entity == "box"
                    and fact.box_id != "cross_device_known"
                    and fact.metric in _KPI_SUMMARY_BOX_METRICS
                )
            )
        ) or fact.fact_id == "movers.pc.negative.empty"
    if slide_id == "mob_kpi_table":
        return fact.device == "mob" and (
            fact.entity == "movers"
            or (
                fact.entity == "box"
                and fact.box_id != "cross_device_known"
                and fact.metric in _KPI_SUMMARY_BOX_METRICS
            )
        )
    if slide_id == "btv_vs_alg":
        ba_devices = {r.device for r in bundle.btv_vs_alg}
        btv_alg_box_ids = {
            b.box_id for b in site_config.registry.boxes if b.role in {"related_btv", "related_alg"}
        }
        rec_box_ids = {b.box_id for b in site_config.registry.boxes if b.group == "rec"}
        if len(ba_devices) == 2:
            return (
                fact.entity == "btv_vs_alg"
                or (allow_funnel and fact.entity == "funnel")
                or (
                    fact.entity == "box"
                    and fact.box_id in btv_alg_box_ids
                    and fact.metric in {"ctr", "ctp"}
                )
            )
        if len(ba_devices) == 1:
            if fact.entity == "btv_vs_alg" and fact.device in ba_devices:
                return True
            if allow_funnel and fact.entity == "funnel":
                return True
            if fact.entity == "box" and fact.device in ba_devices and fact.box_id in btv_alg_box_ids and fact.metric in {"ctr", "ctp"}:
                return True
            other_devices = {"pc", "mob"} - ba_devices
            if fact.device in other_devices and (
                fact.entity == "movers"
                or (
                    fact.entity == "box"
                    and fact.box_id in rec_box_ids
                    and fact.metric in {"contrib_pp", "click_wow_pct", "leave_one_pair_out_wow_pct"}
                )
            ):
                return True
            return False
        # State C: 0 devices in btv_vs_alg
        return (
            fact.entity == "movers"
            or (allow_funnel and fact.entity == "funnel")
            or (
                fact.entity == "box"
                and fact.box_id in rec_box_ids
                and fact.metric
                in {"ctr", "ctp", "contrib_pp", "click_wow_pct", "leave_one_pair_out_wow_pct"}
            )
        )
    if slide_id == "pc_mob_divergence":
        retention_box_ids = {
            b.box_id for b in site_config.registry.boxes if b.exit_semantics == "retention_proxy"
        }
        return (
            fact.entity in {"outlier", "movers"}
            or (
                fact.entity == "box"
                and fact.box_id != "cross_device_known"
                and fact.metric in {"contrib_pp", "click_wow_pct", "leave_one_pair_out_wow_pct"}
            )
            or (
                fact.entity == "box"
                and fact.box_id in retention_box_ids
                and fact.metric == "exit_view"
                and fact.period == "full"
            )
        )
    return True


def _section_finding_filter(
    slide_id: str,
    finding: Finding,
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> bool:
    if slide_id == "executive_summary":
        return True
    if slide_id in {"site_traffic_overview", "detail_overview"}:
        return finding.category == "traffic_baseline"
    if slide_id == "pc_kpi_table":
        return finding.device == "pc"
    if slide_id == "mob_kpi_table":
        return finding.device == "mob"
    if slide_id == "btv_vs_alg":
        allow_funnel = site_config.ui_layout.pc.allow_funnel_claims
        ba_devices = {r.device for r in bundle.btv_vs_alg}
        if len(ba_devices) == 2:
            return finding.finding_type in {"btv_vs_alg_matched", "btv_vs_alg_unmatched"} or (
                allow_funnel and finding.finding_type == "pc_funnel_drop"
            )
        if len(ba_devices) == 1:
            other_devices = {"pc", "mob"} - ba_devices
            return (
                (finding.finding_type in {"btv_vs_alg_matched", "btv_vs_alg_unmatched"} and finding.device in ba_devices)
                or (allow_funnel and finding.finding_type == "pc_funnel_drop")
                or (finding.category == "mover" and finding.device in other_devices)
            )
        return finding.category == "mover" or (allow_funnel and finding.finding_type == "pc_funnel_drop")
    if slide_id == "pc_mob_divergence":
        return finding.category in {"mover", "outlier"}
    return False


def _section_lever_rules(
    slide_id: str,
    section_key: str,
    findings_slice: list[Finding],
    bundle: MetricsBundle,
    site_config: SiteConfig,
    *,
    excluded_lever_ids: Optional[set[str]] = None,
) -> list[Any]:
    """Return only lever_rules relevant to this section (B6) minus excluded_lever_ids (B5)."""
    excl = excluded_lever_ids or set()
    if slide_id in {"site_traffic_overview", "detail_overview", "internal_navigation_share"}:
        return []
    if slide_id == "executive_summary" and section_key in {"tier_good", "tier_neutral", "tier_weak"}:
        return []

    slice_lever_ids = {fn.lever_id for fn in findings_slice if fn.lever_id}
    slice_finding_types = {fn.finding_type for fn in findings_slice}

    if slide_id == "executive_summary":
        matched = [
            lr
            for lr in site_config.lever_rules
            if lr.lever_id not in excl
            and (
                lr.lever_id in slice_lever_ids
                or (not slice_lever_ids and bool(set(lr.finding_types) & slice_finding_types))
            )
        ]
        return matched

    if slide_id in {"pc_kpi_table", "mob_kpi_table"}:
        dev = "pc" if slide_id == "pc_kpi_table" else "mob"
        return [
            lr
            for lr in site_config.lever_rules
            if lr.lever_id not in excl
            and lr.device_scope in {dev, "both"}
            and (lr.lever_id in slice_lever_ids or bool(set(lr.finding_types) & slice_finding_types))
        ]

    if slide_id == "btv_vs_alg":
        relevant_types = set(slice_finding_types)
        if bundle.btv_vs_alg:
            relevant_types.update({"btv_vs_alg_matched", "btv_vs_alg_unmatched"})
        if site_config.ui_layout.pc.allow_funnel_claims:
            relevant_types.add("pc_funnel_drop")
        return [
            lr
            for lr in site_config.lever_rules
            if lr.lever_id not in excl
            and (lr.lever_id in slice_lever_ids or bool(set(lr.finding_types) & relevant_types))
        ]

    if slide_id == "pc_mob_divergence":
        relevant_types = set(slice_finding_types) | {
            "mover_single_day_dominated",
            "box_weekday_outlier",
            "mover_contrib",
        }
        return [
            lr
            for lr in site_config.lever_rules
            if lr.lever_id not in excl
            and (lr.lever_id in slice_lever_ids or bool(set(lr.finding_types) & relevant_types))
        ]

    return [lr for lr in site_config.lever_rules if lr.lever_id not in excl]


def slice_context_for_section(
    slide_id: str,
    section_key: str,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    deck_spec: DeckSpec,
    *,
    period_notes: Optional[str] = None,
    excluded_lever_ids: Optional[set[str]] = None,
) -> tuple[str, str]:
    """Slice minimal facts[], findings[], lever_rules, and layout rules for a target slide section."""
    slide_spec = next(s for s in deck_spec.slides if s.id == slide_id)
    tb_spec = next(tb for tb in slide_spec.text_boxes if tb.name == section_key)

    facts_raw = [
        f
        for f in bundle.facts
        if _section_fact_filter(slide_id, section_key, f, bundle, site_config)
    ]
    if slide_id == "executive_summary" and section_key in {"rec_priority_1", "rec_priority_2"}:
        top_ids = {fn.finding_id for fn in bundle.top_findings}
        findings_pool = list(bundle.top_findings) + [
            fn for fn in bundle.findings if fn.finding_id not in top_ids
        ]
    elif slide_id == "executive_summary":
        findings_pool = bundle.top_findings
    else:
        findings_pool = bundle.findings
    findings_slice = [
        f for f in findings_pool if _section_finding_filter(slide_id, f, bundle, site_config)
    ]
    if excluded_lever_ids and slide_id == "executive_summary" and section_key == "rec_priority_2":
        findings_slice = [f for f in findings_slice if f.lever_id not in excluded_lever_ids]

    # Prioritize finding-referenced and high-signal facts before [:60] truncation
    finding_fids = {fid for fn in findings_slice for fid in fn.fact_ids}
    all_finding_fids = {fid for fn in bundle.findings for fid in fn.fact_ids}
    prioritized_facts: list[Fact] = []
    seen_fids: set[str] = set()
    for bucket in (
        [f for f in facts_raw if f.fact_id in finding_fids],
        [f for f in facts_raw if f.fact_id in all_finding_fids],
        [f for f in facts_raw if f.entity in {"movers", "outlier", "btv_vs_alg", "funnel"}],
        facts_raw,
    ):
        for f in bucket:
            if f.fact_id not in seen_fids:
                prioritized_facts.append(f)
                seen_fids.add(f.fact_id)
    facts_slice = prioritized_facts[:60]

    fact_lines: list[str] = []
    for f in facts_slice:
        line = (
            f"- {f.fact_id} | dev={f.device} | box={f.box_id} | period={f.period} | "
            f"dir={f.direction} | robust={f.robust} | val={f.formatted}"
        )
        if f.entity == "box":
            tier = f.metadata.get("tier")
            verdict = f.metadata.get("verdict")
            if tier is not None:
                line += f" | tier={tier}"
            if verdict is not None:
                line += f" | verdict={verdict}"
        fact_lines.append(line)
    finding_lines = [
        f"- {fn.finding_id} | type={fn.finding_type} | dev={fn.device} | box={fn.box_id} | "
        f"salience={fn.salience:.2f} | robust={fn.robust} | lever={fn.lever_id} | facts={fn.fact_ids}"
        for fn in findings_slice[:15]
    ]
    relevant_levers = _section_lever_rules(
        slide_id,
        section_key,
        findings_slice,
        bundle,
        site_config,
        excluded_lever_ids=excluded_lever_ids,
    )
    lever_lines = [
        f"- {lr.lever_id} (scope={lr.device_scope}, tag={lr.evidence_tag}): {lr.title}"
        for lr in relevant_levers
    ]

    ui_summary = {
        "pc_status": site_config.ui_layout.pc.status,
        "pc_allow_layout_claims": site_config.ui_layout.pc.allow_layout_claims,
        "pc_allow_funnel_claims": site_config.ui_layout.pc.allow_funnel_claims,
        "pc_allow_ad_band_claims": site_config.ui_layout.pc.allow_ad_band_claims,
        "mob_status": site_config.ui_layout.mob.status,
        "mob_allow_layout_claims": site_config.ui_layout.mob.allow_layout_claims,
        "mob_allow_funnel_claims": site_config.ui_layout.mob.allow_funnel_claims,
        "mob_allow_ad_band_claims": site_config.ui_layout.mob.allow_ad_band_claims,
    }
    notes_txt = period_notes.strip() if (period_notes and period_notes.strip()) else DEFAULT_EMPTY_PERIOD_NOTES

    system_instruction = (
        f"Bạn là Grounded Analytics Analyst cho {site_config.metadata.site_display_name}. "
        "CHỈ xuất JSON hợp lệ theo schema StructuredSlideDraft. "
        "TUYỆT ĐỐI KHÔNG tự viết chữ số KPI vào free_commentary; mọi số liệu phải tham chiếu bằng fact_id hợp lệ."
    )

    if section_key in {"tier_good", "tier_neutral", "tier_weak"}:
        allowed_claims_note = "tier_box_summary"
    elif section_key in {"rec_priority_1", "rec_priority_2"}:
        allowed_claims_note = "lever_action"
    else:
        claim_types = [
            "traffic_baseline",
            "detail_vs_baseline",
            "internal_share",
            "mover_contrib",
            "mover_single_day_dominated",
        ]
        if bundle.btv_vs_alg:
            claim_types.extend(["btv_vs_alg_matched", "btv_vs_alg_unmatched"])
        if site_config.ui_layout.pc.allow_funnel_claims:
            claim_types.append("pc_funnel_drop")
        claim_types.extend(["waste_view", "empty_group", "outlier_note"])
        allowed_claims_note = ", ".join(claim_types)

    bullet_rule = (
        f"Quy tắc bullet bắt buộc: tổng số bullet = len(claims) + (1 nếu free_commentary khác null) <= {tb_spec.max_bullets}; "
        "BẮT BUỘC để free_commentary=null và MỌI claim bắt buộc có ít nhất 1 fact_id hợp lệ.\n"
    )
    if section_key in {"rec_priority_1", "rec_priority_2"}:
        bullet_rule += (
            f"Khung đề xuất ưu tiên (max_chars={tb_spec.max_chars}): CHỈ chọn đúng 1 claim "
            "lever_action và bắt buộc để free_commentary=null để không vượt ngân sách ký tự.\n"
        )
        if excluded_lever_ids:
            bullet_rule += f"KHÔNG chọn lại lever_id đã dùng ở mục trước: {sorted(excluded_lever_ids)}.\n"
    elif tb_spec.max_chars <= 350:
        bullet_rule += (
            f"Khung hẹp (max_chars={tb_spec.max_chars}): chỉ chọn tối đa 2 claims và bắt buộc để "
            "free_commentary=null để tránh vượt ngân sách ký tự.\n"
        )

    prompt = (
        f"Target: slide_id={slide_id!r}, section_key={section_key!r}\n"
        f"Kỳ báo cáo: {bundle.period.labels.full_label} | Baseline: {json.dumps(bundle.baseline_state)}\n"
        f"UI Layout Policy: {json.dumps(ui_summary, ensure_ascii=False)}\n"
        f"Ghi chú kỳ chạy: {notes_txt}\n"
        f"Ngân sách hiển thị: tối đa {tb_spec.max_bullets} bullets, "
        f"tổng ký tự sau render <= {tb_spec.max_chars} "
        f"(đã tính sẵn hệ số bảo thủ tiếng Việt {deck_spec.budget_formula.vi_diacritic_factor}x).\n"
        f"{bullet_rule}"
        f"claim_type phù hợp: {allowed_claims_note}.\n\n"
        f"Facts hợp lệ (eligible=True):\n" + "\n".join(fact_lines) + "\n\n"
        f"Findings liên quan:\n" + ("\n".join(finding_lines) if finding_lines else "(không có)") + "\n\n"
        f"Lever rules:\n" + ("\n".join(lever_lines) if lever_lines else "(không có)")
    )
    return system_instruction, prompt


class NarrativeAnalyst:
    """Orchestrates Gemini StructuredSlideDraft generation, QA validation (retry<=2), and fallback."""

    def __init__(
        self,
        llm_client: Optional[GeminiClient] = None,
        *,
        max_retries: int = 2,
        request_delay_sec: float = 0.0,
        fail_fast_on_auth_error: bool = True,
        circuit_breaker_threshold: int = 2,
    ) -> None:
        self.llm_client = llm_client
        self.max_retries = int(max_retries)
        self.request_delay_sec = max(0.0, float(request_delay_sec))
        self.fail_fast_on_auth_error = bool(fail_fast_on_auth_error)
        self.circuit_breaker_threshold = max(0, int(circuit_breaker_threshold))

    def generate_section(
        self,
        slide_id: str,
        section_key: str,
        bundle: MetricsBundle,
        site_config: SiteConfig,
        deck_spec: DeckSpec,
        *,
        period_notes: Optional[str] = None,
        manifest_summary: Optional[dict[str, Any]] = None,
        excluded_lever_ids: Optional[set[str]] = None,
    ) -> tuple[StructuredSlideDraft, RenderedDraft, QaResult, bool, list[dict[str, Any]]]:
        """Generate a single section with retry <= max_retries on QA errors, falling back cleanly."""
        if self.llm_client is None:
            fb_draft = build_fallback_section(
                slide_id,
                section_key,
                bundle,
                site_config,
                deck_spec,
                period_notes=period_notes,
                manifest_summary=manifest_summary,
                excluded_lever_ids=excluded_lever_ids,
            )
            fb_rendered = render_slide_draft(fb_draft, bundle, site_config)
            fb_qa = validate_slide_draft(fb_draft, bundle, site_config, deck_spec, rendered=fb_rendered)
            return fb_draft, fb_rendered, fb_qa, True, []

        sys_inst, base_prompt = slice_context_for_section(
            slide_id,
            section_key,
            bundle,
            site_config,
            deck_spec,
            period_notes=period_notes,
            excluded_lever_ids=excluded_lever_ids,
        )
        section_traces: list[dict[str, Any]] = []
        last_issues: list[QaIssue] = []
        last_parse_error: Optional[str] = None

        for attempt in range(self.max_retries + 1):
            prompt = base_prompt
            if last_issues:
                err_txt = "\n".join(f"- [{iss.gate}] {iss.message}" for iss in last_issues)
                prompt = (
                    f"{base_prompt}\n\n"
                    f"LẦN THỬ TRƯỚC BỊ QA TỪ CHỐI VÌ CÁC LỖI SAU (hãy sửa triệt để):\n{err_txt}"
                )
            elif last_parse_error:
                prompt = (
                    f"{base_prompt}\n\n"
                    f"LẦN THỬ TRƯỚC TRẢ VỀ JSON KHÔNG HỢP LỆ ({last_parse_error}). "
                    "Hãy chỉ trả về JSON hợp lệ đúng schema StructuredSlideDraft."
                )

            try:
                res = self.llm_client.generate_structured(
                    prompt,
                    StructuredSlideDraft,
                    system_instruction=sys_inst,
                    temperature=0.0,
                )
            except (LlmAuthError, LlmModelNotFoundError) as exc:
                if self.fail_fast_on_auth_error:
                    raise
                trace_entry: dict[str, Any] = {
                    "slide_id": slide_id,
                    "section_key": section_key,
                    "attempt": attempt + 1,
                    "qa_passed": False,
                    "error": str(exc),
                }
                if self.llm_client.traces:
                    trace_entry["llm_trace"] = self.llm_client.traces[-1].model_dump()
                section_traces.append(trace_entry)
                break
            except LlmResponseParseError as exc:
                trace_entry = {
                    "slide_id": slide_id,
                    "section_key": section_key,
                    "attempt": attempt + 1,
                    "qa_passed": False,
                    "error": str(exc),
                }
                if self.llm_client.traces:
                    trace_entry["llm_trace"] = self.llm_client.traces[-1].model_dump()
                section_traces.append(trace_entry)
                last_parse_error = str(exc)
                last_issues = []
                continue
            except (LlmRateLimitError, LlmTimeoutError) as exc:
                trace_entry = {
                    "slide_id": slide_id,
                    "section_key": section_key,
                    "attempt": attempt + 1,
                    "qa_passed": False,
                    "error": str(exc),
                    "transient_limit_or_timeout": True,
                }
                if self.llm_client.traces:
                    trace_entry["llm_trace"] = self.llm_client.traces[-1].model_dump()
                section_traces.append(trace_entry)
                break
            except LlmClientError as exc:
                trace_entry = {
                    "slide_id": slide_id,
                    "section_key": section_key,
                    "attempt": attempt + 1,
                    "qa_passed": False,
                    "error": str(exc),
                }
                if self.llm_client.traces:
                    trace_entry["llm_trace"] = self.llm_client.traces[-1].model_dump()
                section_traces.append(trace_entry)
                break

            last_parse_error = None
            draft = res.parsed.model_copy(update={"slide_id": slide_id, "section_key": section_key})
            rendered = render_slide_draft(draft, bundle, site_config)
            qa_res = validate_slide_draft(draft, bundle, site_config, deck_spec, rendered=rendered)
            if excluded_lever_ids:
                dup_levers = sorted(
                    {cl.lever_id for cl in draft.claims if cl.lever_id and cl.lever_id in excluded_lever_ids}
                )
                if dup_levers:
                    qa_res.issues.append(
                        QaIssue(
                            gate="duplicate_lever",
                            slide_id=slide_id,
                            message=(
                                f"lever_id {dup_levers} đã được chọn ở mục trước; "
                                "bắt buộc chọn lever_id khác."
                            ),
                        )
                    )
                    qa_res.passed = False

            section_traces.append(
                {
                    "slide_id": slide_id,
                    "section_key": section_key,
                    "attempt": attempt + 1,
                    "qa_passed": qa_res.passed,
                    "qa_issues": [i.model_dump() for i in qa_res.issues],
                    "llm_trace": res.trace.model_dump(),
                }
            )

            if qa_res.passed:
                return draft, rendered, qa_res, False, section_traces
            last_issues = qa_res.issues

        # Exhausted retries or encountered LLM error -> seamless fallback
        fb_draft = build_fallback_section(
            slide_id,
            section_key,
            bundle,
            site_config,
            deck_spec,
            period_notes=period_notes,
            manifest_summary=manifest_summary,
            excluded_lever_ids=excluded_lever_ids,
        )
        fb_rendered = render_slide_draft(fb_draft, bundle, site_config)
        fb_qa = validate_slide_draft(fb_draft, bundle, site_config, deck_spec, rendered=fb_rendered)
        return fb_draft, fb_rendered, fb_qa, True, section_traces

    def generate_deck(
        self,
        bundle: MetricsBundle,
        site_config: SiteConfig,
        deck_spec: DeckSpec,
        *,
        use_llm: bool = True,
        period_notes: Optional[str] = None,
        manifest_summary: Optional[dict[str, Any]] = None,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> NarrativeGenerationResult:
        """Generate drafts, rendered bullets, and QA results for all 14 slides."""
        drafts = build_fallback_deck(
            bundle,
            site_config,
            deck_spec,
            period_notes=period_notes,
            manifest_summary=manifest_summary,
        )
        rendered_drafts: dict[tuple[str, str], RenderedDraft] = {}
        qa_results: dict[tuple[str, str], QaResult] = {}
        all_traces: list[dict[str, Any]] = []
        fallback_sections: list[str] = []
        llm_success_count = 0

        llm_sections_total = 0

        if use_llm and self.llm_client is not None:
            llm_sections_total = len(LLM_TARGET_SECTIONS)
            used_rec_levers: set[str] = set()
            consecutive_transient_errors = 0
            circuit_open = False
            for idx, (slide_id, section_key) in enumerate(LLM_TARGET_SECTIONS):
                excl = (
                    set(used_rec_levers)
                    if (slide_id == "executive_summary" and section_key == "rec_priority_2" and used_rec_levers)
                    else None
                )
                key = (slide_id, section_key)
                if circuit_open:
                    draft = build_fallback_section(
                        slide_id,
                        section_key,
                        bundle,
                        site_config,
                        deck_spec,
                        period_notes=period_notes,
                        manifest_summary=manifest_summary,
                        excluded_lever_ids=excl,
                    )
                    rendered = render_slide_draft(draft, bundle, site_config)
                    qa_res = validate_slide_draft(draft, bundle, site_config, deck_spec, rendered=rendered)
                    drafts[key] = draft
                    rendered_drafts[key] = rendered
                    qa_results[key] = qa_res
                    fallback_sections.append(f"{slide_id}.{section_key}")
                    if slide_id == "executive_summary" and section_key == "rec_priority_1":
                        for cl in draft.claims:
                            if cl.lever_id:
                                used_rec_levers.add(cl.lever_id)
                else:
                    draft, rendered, qa_res, used_fb, sec_traces = self.generate_section(
                        slide_id,
                        section_key,
                        bundle,
                        site_config,
                        deck_spec,
                        period_notes=period_notes,
                        manifest_summary=manifest_summary,
                        excluded_lever_ids=excl,
                    )
                    if slide_id == "executive_summary" and section_key == "rec_priority_1":
                        for cl in draft.claims:
                            if cl.lever_id:
                                used_rec_levers.add(cl.lever_id)
                    drafts[key] = draft
                    rendered_drafts[key] = rendered
                    qa_results[key] = qa_res
                    all_traces.extend(sec_traces)
                    if used_fb:
                        fallback_sections.append(f"{slide_id}.{section_key}")
                        hit_transient = bool(sec_traces) and bool(sec_traces[-1].get("transient_limit_or_timeout"))
                        if hit_transient:
                            consecutive_transient_errors += 1
                            if (
                                self.circuit_breaker_threshold > 0
                                and consecutive_transient_errors >= self.circuit_breaker_threshold
                            ):
                                circuit_open = True
                        else:
                            consecutive_transient_errors = 0
                    else:
                        llm_success_count += 1
                        consecutive_transient_errors = 0
                    if not circuit_open and self.request_delay_sec > 0.0 and idx < llm_sections_total - 1:
                        time.sleep(self.request_delay_sec)

                if progress_callback is not None:
                    progress_callback(
                        idx + 1,
                        llm_sections_total,
                        f"Xong mục {idx + 1}/{llm_sections_total}: {slide_id}.{section_key}",
                    )

        # Render & QA every remaining (or fallback-only) section across all 14 slides
        for key, draft in drafts.items():
            if key not in rendered_drafts:
                rendered = render_slide_draft(draft, bundle, site_config)
                qa_res = validate_slide_draft(draft, bundle, site_config, deck_spec, rendered=rendered)
                rendered_drafts[key] = rendered
                qa_results[key] = qa_res
                if not use_llm:
                    fallback_sections.append(f"{key[0]}.{key[1]}")

        token_totals: dict[str, int] = {
            "prompt_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }
        has_token_usage = False
        for tr in all_traces:
            lt = tr.get("llm_trace")
            if not isinstance(lt, dict):
                continue
            for k in token_totals:
                val = lt.get(k)
                if isinstance(val, int):
                    token_totals[k] += val
                    has_token_usage = True

        narrative_source = "gemini" if (use_llm and llm_success_count > 0) else "fallback"
        model_id = self.llm_client.model_id if (narrative_source == "gemini" and self.llm_client is not None) else None
        return NarrativeGenerationResult(
            drafts=drafts,
            rendered_drafts=rendered_drafts,
            qa_results=qa_results,
            narrative_source=narrative_source,
            model_id=model_id,
            llm_traces=all_traces,
            fallback_sections=fallback_sections,
            llm_sections_succeeded=llm_success_count,
            llm_sections_total=llm_sections_total,
            token_usage=(token_totals if has_token_usage else {}),
        )
