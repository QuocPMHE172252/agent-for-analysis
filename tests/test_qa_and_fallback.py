"""Day 5 tests: claim_renderer, 5-gate qa_validator, analyst retry/fallback, 14-slide fallback, audit_exporter, orchestrator & CLI."""

from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path

import pandas as pd
import pytest

import cli
from report_agent.agents.analyst import LLM_TARGET_SECTIONS, NarrativeAnalyst, slice_context_for_section
from report_agent.agents.qa_validator import validate_slide_draft
from report_agent.agents.template_fallback import build_fallback_deck
from report_agent.analytics.engine import run_analytics
from report_agent.data.local_provider import LocalDataProvider, load_site_config, load_slide_spec
from report_agent.llm.client import GeminiClient
from report_agent.render.audit_exporter import export_audit_bundle
from report_agent.render.claim_renderer import (
    DEFAULT_EMPTY_PERIOD_NOTES,
    load_period_notes,
    render_slide_draft,
)
from report_agent.schemas import StructuredClaim, StructuredSlideDraft

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
SLIDE_SPEC_YAML = ROOT / "knowledge" / "slide_spec.yaml"


@pytest.fixture(scope="module")
def site_cfg():
    return load_site_config(SITE_YAML)


@pytest.fixture(scope="module")
def deck_spec():
    return load_slide_spec(SLIDE_SPEC_YAML)


@pytest.fixture(scope="module")
def golden_dataset(site_cfg):
    return LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(latest=True)


@pytest.fixture(scope="module")
def golden_bundle(golden_dataset, site_cfg):
    return run_analytics(golden_dataset, site_cfg)


# ---------------------------------------------------------------------------
# 1. Shared Claim Renderer Tests (All 12 claim types, sign rule, tags, notes)
# ---------------------------------------------------------------------------


def test_claim_renderer_all_12_types_signs_tags_and_empty_period_notes(
    golden_bundle, site_cfg, tmp_path
):
    # Empty / comment-only / missing period_notes.md -> exact default sentence
    assert load_period_notes(ROOT / "context" / "period_notes.md") == DEFAULT_EMPTY_PERIOD_NOTES
    assert load_period_notes(tmp_path / "missing_notes.md") == DEFAULT_EMPTY_PERIOD_NOTES
    custom_notes = tmp_path / "notes.md"
    custom_notes.write_text("<!-- comment -->\nRelease thuật toán gợi ý mới ngày 10/11.\n", encoding="utf-8")
    assert load_period_notes(custom_notes) == "Release thuật toán gợi ý mới ngày 10/11."

    claim_cases = [
        ("site_traffic_overview", "insights_body", StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.mob.pv.wow", "traffic.mob.pv.w1", "traffic.mob.pv.w2", "traffic.mob.user.wow", "traffic.mob.peak_day", "traffic.mob.trough_day"]), "[DATA]"),
        ("detail_overview", "insights_body", StructuredClaim(claim_type="detail_vs_baseline", fact_ids=["detail.mob.click.wow", "detail.mob.view.wow", "detail.mob.ctr.wow", "detail.mob.growth_ratio.wow", "traffic.mob.pv.wow"]), "[DATA]"),
        ("internal_navigation_share", "insights_body", StructuredClaim(claim_type="internal_share", fact_ids=["chart3.mob.detail_rec.click_share", "chart3.mob.detail_rec.click_per_day"]), "[DATA]"),
        ("executive_summary", "tier_good", StructuredClaim(claim_type="tier_box_summary", fact_ids=["box.pc.stream.ctr.full", "box.pc.stream.ctp.full"]), "[DATA]"),
        ("mob_kpi_table", "summary_box", StructuredClaim(claim_type="mover_contrib", fact_ids=["box.mob.related_btv.contrib_pp.wow", "box.mob.related_btv.click.wow", "box.mob.related_btv.leave_one_pair_out.wow"]), "[DATA]"),
        ("pc_mob_divergence", "insights_body", StructuredClaim(claim_type="mover_single_day_dominated", fact_ids=["box.mob.foryou1.contrib_pp.wow", "box.mob.foryou1.click.wow", "box.mob.foryou1.leave_one_pair_out.wow"], hedge_level="cautious"), "[DATA]"),
        ("btv_vs_alg", "insights_body", StructuredClaim(claim_type="btv_vs_alg_matched", fact_ids=["btv_vs_alg.pc.ctr_ratio.full", "btv_vs_alg.pc.ctp_ratio.full", "btv_vs_alg.pc.uv_diff.full"]), "[DATA]"),
        ("btv_vs_alg", "insights_body", StructuredClaim(claim_type="btv_vs_alg_unmatched", fact_ids=["btv_vs_alg.mob.ctr_ratio.full", "btv_vs_alg.mob.ctp_ratio.full", "btv_vs_alg.mob.uv_diff.full"]), "[DATA]"),
        ("btv_vs_alg", "insights_body", StructuredClaim(claim_type="pc_funnel_drop", fact_ids=["funnel.pc.foryou2_to_cothebanquantam.drop.full"]), "[GIẢ THUYẾT LAYOUT]"),
        ("pc_kpi_table", "summary_box", StructuredClaim(claim_type="waste_view", fact_ids=["box.pc.boxcate_1_13.view_share.full", "box.pc.boxcate_1_13.click_share.full", "box.pc.boxcate_1_13.efficiency_ratio.full"]), "[DATA]"),
        ("pc_kpi_table", "summary_box", StructuredClaim(claim_type="empty_group", fact_ids=["movers.pc.negative.empty"]), "[DATA]"),
        ("pc_mob_divergence", "insights_body", StructuredClaim(claim_type="outlier_note", fact_ids=["outlier.mob.foryou1.20261112"]), "[DATA]"),
    ]

    for slide_id, sec_key, claim, expected_tag in claim_cases:
        draft = StructuredSlideDraft(slide_id=slide_id, section_key=sec_key, claims=[claim])
        res = render_slide_draft(draft, golden_bundle, site_cfg)
        assert len(res.bullets) == 1
        text = res.bullets[0]
        assert text.startswith(expected_tag)
        # Never produce double-sign mistakes like "giảm -14.88%"
        assert "giảm -" not in text.lower()
        assert "tăng +" not in text.lower()

    # Unanchored causal free_commentary gets [CẦN KIỂM CHỨNG]
    causal_draft = StructuredSlideDraft(
        slide_id="mob_kpi_table",
        section_key="summary_box",
        claims=[StructuredClaim(claim_type="mover_contrib", fact_ids=["box.mob.foryou2.contrib_pp.wow", "box.mob.foryou2.click.wow"])],
        free_commentary="Suy giảm có thể do thay đổi thói quen đọc tin cuối tuần.",
    )
    rendered_causal = render_slide_draft(causal_draft, golden_bundle, site_cfg)
    assert rendered_causal.bullets[1].startswith("[CẦN KIỂM CHỨNG]")


def test_analyst_slice_context_non_empty_and_no_critical_truncation(
    golden_bundle, site_cfg, deck_spec
):
    expected_facts = {
        ("executive_summary", "tier_good"): ["box.pc.stream.ctr.full", "box.pc.stream.ctp.full"],
        ("executive_summary", "tier_neutral"): ["box.mob.foryou2.ctr.full", "box.mob.foryou2.ctp.full"],
        ("executive_summary", "tier_weak"): ["box.pc.tindocnhieu.ctr.full", "box.pc.tindocnhieu.ctp.full"],
        ("executive_summary", "rec_priority_1"): ["btv_vs_alg.pc.ctr_ratio.full"],
        ("executive_summary", "rec_priority_2"): ["box.pc.boxcate_1_13.efficiency_ratio.full"],
        ("site_traffic_overview", "insights_body"): ["traffic.pc.pv.wow", "traffic.mob.pv.wow"],
        ("detail_overview", "insights_body"): ["detail.mob.click.wow", "detail.mob.growth_ratio.wow"],
        ("internal_navigation_share", "insights_body"): ["chart3.mob.detail_rec.click_share"],
        ("pc_kpi_table", "summary_box"): ["movers.pc.negative.empty"],
        ("mob_kpi_table", "summary_box"): ["box.mob.related_btv.contrib_pp.wow"],
        ("btv_vs_alg", "insights_body"): ["btv_vs_alg.pc.ctr_ratio.full", "box.pc.related_btv.ctr.full", "box.mob.related_alg.ctp.full"],
        ("pc_mob_divergence", "insights_body"): ["box.mob.foryou1.contrib_pp.wow", "outlier.mob.foryou1.20261112"],
    }
    for slide_id, sec_key in LLM_TARGET_SECTIONS:
        _, prompt = slice_context_for_section(slide_id, sec_key, golden_bundle, site_cfg, deck_spec)
        facts_block = prompt.split("Facts hợp lệ (eligible=True):\n", 1)[1].split(
            "\n\nFindings liên quan:", 1
        )[0]
        fact_lines = [ln for ln in facts_block.splitlines() if ln.startswith("- ")]
        assert len(fact_lines) >= 1, f"Empty sliced facts for ({slide_id}, {sec_key})"
        for fid in expected_facts[(slide_id, sec_key)]:
            assert fid in facts_block, f"Expected fact {fid!r} missing from ({slide_id}, {sec_key})"
        if slide_id == "executive_summary" and sec_key in {"tier_good", "tier_neutral", "tier_weak"}:
            assert "cross_device_known" not in facts_block


def test_detail_vs_baseline_state_rules_and_opposite_sign_guard(
    golden_bundle, site_cfg, deck_spec
):
    def _render_scenario(
        *,
        b_state: str,
        pv_wow: float,
        click_wow: float,
        ctr_wow: float,
        gr_val: float | None,
        gr_eligible: bool,
    ):
        bundle = golden_bundle.model_copy(deep=True)
        bundle.baseline_state["mob"] = b_state  # type: ignore[assignment]
        fmap = {f.fact_id: f for f in bundle.facts}

        def _set_pct(fid: str, val: float) -> None:
            f = fmap[fid]
            f.value = val
            f.direction = "up" if val > 0 else ("down" if val < 0 else "flat")
            f.abs_formatted = f"{abs(val):.2f}%"
            f.signed_formatted = f"{val:+.2f}%" if val != 0 else "0.00%"
            f.formatted = f.signed_formatted

        _set_pct("traffic.mob.pv.wow", pv_wow)
        _set_pct("detail.mob.click.wow", click_wow)
        _set_pct("detail.mob.ctr.wow", ctr_wow)

        gr_f = fmap["detail.mob.growth_ratio.wow"]
        gr_f.value = gr_val
        gr_f.eligible = gr_eligible
        gr_f.formatted = f"{gr_val:.2f}x" if gr_val is not None else "n/a"

        draft = StructuredSlideDraft(
            slide_id="detail_overview",
            section_key="insights_body",
            claims=[
                StructuredClaim(
                    claim_type="detail_vs_baseline",
                    fact_ids=[
                        "detail.mob.click.wow",
                        "detail.mob.view.wow",
                        "detail.mob.ctr.wow",
                        "detail.mob.ctr.w1",
                        "detail.mob.ctr.w2",
                        *(["detail.mob.growth_ratio.wow"] if gr_eligible else []),
                        "traffic.mob.pv.wow",
                    ],
                )
            ],
        )
        rendered = render_slide_draft(draft, bundle, site_cfg)
        qa = validate_slide_draft(draft, bundle, site_cfg, deck_spec, rendered=rendered)
        assert qa.passed is True, f"QA failed: {qa.issues}"
        return rendered.bullets[0]

    # 1. flat baseline (even when 1.0% <= |PV| < 1.5% makes growth_ratio eligible)
    t_flat = _render_scenario(
        b_state="flat", pv_wow=1.20, click_wow=3.50, ctr_wow=2.10, gr_val=2.92, gr_eligible=True
    )
    assert "Traffic nền đi ngang" in t_flat
    assert "gấp " not in t_flat

    # 2. up with intrinsic improvement (CTR_WoW > 0 or Click_WoW > PV_WoW + 1.0pp)
    t_up_int = _render_scenario(
        b_state="up", pv_wow=2.66, click_wow=5.93, ctr_wow=4.57, gr_val=2.23, gr_eligible=True
    )
    assert "2.23x" in t_up_int
    assert "cải thiện hiệu quả nội tại" in t_up_int

    # 3. up with baseline resonance (CTR_WoW <= 0 and Click_WoW <= PV_WoW + 1.0pp)
    t_up_res = _render_scenario(
        b_state="up", pv_wow=3.00, click_wow=2.50, ctr_wow=-0.50, gr_val=0.83, gr_eligible=True
    )
    assert "cộng hưởng từ traffic nền tăng" in t_up_res
    assert "cải thiện hiệu quả nội tại" not in t_up_res

    # 4. down deeper than baseline (Click_WoW < PV_WoW - 1.0pp)
    t_down_deep = _render_scenario(
        b_state="down", pv_wow=-2.59, click_wow=-5.60, ctr_wow=-4.37, gr_val=2.16, gr_eligible=True
    )
    assert "sâu hơn traffic nền" in t_down_deep
    assert "2.16x" in t_down_deep

    # 5. down milder/comparable to baseline (Click_WoW >= PV_WoW - 1.0pp)
    t_down_mild = _render_scenario(
        b_state="down", pv_wow=-3.00, click_wow=-2.50, ctr_wow=0.50, gr_val=0.83, gr_eligible=True
    )
    assert "chưa đủ cơ sở kết luận sụt sâu hơn nền" in t_down_mild

    # 6. Opposite signs must never render negative "gấp -1.20x"
    t_opp_1 = _render_scenario(
        b_state="down", pv_wow=-2.50, click_wow=3.00, ctr_wow=4.20, gr_val=-1.20, gr_eligible=True
    )
    t_opp_2 = _render_scenario(
        b_state="up", pv_wow=2.50, click_wow=-3.00, ctr_wow=-4.20, gr_val=-1.20, gr_eligible=True
    )
    for t_opp in (t_opp_1, t_opp_2):
        assert "gấp -" not in t_opp
        assert "-1.20x" not in t_opp
        assert "ngược chiều" in t_opp


# ---------------------------------------------------------------------------
# 2. Five-Gate QA Validator Tests
# ---------------------------------------------------------------------------


def test_qa_validator_all_five_gates(golden_bundle, site_cfg, deck_spec):
    # Gate 1: Rejects unknown fact_id and eligible=False (n/m) facts
    bad_g1 = StructuredSlideDraft(
        slide_id="mob_kpi_table",
        section_key="summary_box",
        claims=[
            StructuredClaim(claim_type="mover_contrib", fact_ids=["box.mob.boxcate_1_13.click.wow"]),
            StructuredClaim(claim_type="mover_contrib", fact_ids=["nonexistent.fact"]),
        ],
    )
    res_g1 = validate_slide_draft(bad_g1, golden_bundle, site_cfg, deck_spec)
    assert res_g1.passed is False
    assert any(i.gate == "fact_integrity" and "eligible=False" in i.message for i in res_g1.issues)
    assert any(i.gate == "fact_integrity" and "nonexistent.fact" in i.message for i in res_g1.issues)

    # Gate 2a: Slide 3 rejects w2 facts
    bad_s3_w2 = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="tier_good",
        claims=[StructuredClaim(claim_type="tier_box_summary", fact_ids=["traffic.pc.pv.w2"])],
    )
    res_s3 = validate_slide_draft(bad_s3_w2, golden_bundle, site_cfg, deck_spec)
    assert res_s3.passed is False
    assert any(i.gate == "scope_device_guard" and "period" in i.message for i in res_s3.issues)

    # Gate 2b: Mobile rejects UI/funnel claims & btv_vs_alg_matched (exposure_matched=False)
    bad_mob_funnel = StructuredSlideDraft(
        slide_id="mob_kpi_table",
        section_key="summary_box",
        claims=[StructuredClaim(claim_type="pc_funnel_drop", fact_ids=["box.mob.foryou2.click.wow"])],
    )
    res_mf = validate_slide_draft(bad_mob_funnel, golden_bundle, site_cfg, deck_spec)
    assert res_mf.passed is False
    assert any(i.gate == "scope_device_guard" for i in res_mf.issues)

    bad_mob_matched = StructuredSlideDraft(
        slide_id="btv_vs_alg",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="btv_vs_alg_matched", fact_ids=["btv_vs_alg.mob.ctr_ratio.full"])],
    )
    res_mm = validate_slide_draft(bad_mob_matched, golden_bundle, site_cfg, deck_spec)
    assert res_mm.passed is False
    assert any(i.gate == "scope_device_guard" and "btv_vs_alg_unmatched" in i.message for i in res_mm.issues)

    # Gate 3: Rejects unanchored KPI numbers in free_commentary, allows static whitelist
    bad_num = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow"])],
        free_commentary="Lượng đọc giảm khoảng 12.5% trong tuần.",
    )
    res_num = validate_slide_draft(bad_num, golden_bundle, site_cfg, deck_spec)
    assert res_num.passed is False
    assert any(i.gate == "zero_unanchored_numbers" for i in res_num.issues)

    ok_whitelist = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow"])],
        free_commentary="Xem thêm Hình 1 và đối chiếu chu kỳ 14 ngày (2 tuần) trên 100% thiết bị.",
    )
    res_wl = validate_slide_draft(ok_whitelist, golden_bundle, site_cfg, deck_spec)
    assert not any(i.gate == "zero_unanchored_numbers" for i in res_wl.issues)

    # Gate 4: Forbidden claim regexes (% người dùng, trùng bài [DATA], 1.85x tỷ trọng, mạnh khi robust=False)
    for bad_text, ctype, fids in [
        ("Tỷ lệ người dùng độc nhất trên box giảm.", "traffic_baseline", ["traffic.pc.pv.wow"]),
        ("Hiệu quả giảm do trùng bài viết giữa các box.", "traffic_baseline", ["traffic.pc.pv.wow"]),
        ("Tỷ trọng nhóm này cao gấp 1.85x.", "internal_share", ["chart3.mob.detail_rec.click_share"]),
        ("Box này tăng mạnh bền vững.", "mover_single_day_dominated", ["box.mob.foryou1.click.wow"]),
    ]:
        d_forb = StructuredSlideDraft(
            slide_id="pc_mob_divergence",
            section_key="insights_body",
            claims=[StructuredClaim(claim_type=ctype, fact_ids=fids)],
            free_commentary=bad_text,
        )
        res_f = validate_slide_draft(d_forb, golden_bundle, site_cfg, deck_spec)
        assert res_f.passed is False
        assert any(i.gate == "forbidden_claims" for i in res_f.issues), f"Failed to catch: {bad_text}"

    # Gate 5: Layout budget check (exceeding max_bullets or max_chars; no double 1.15x penalty)
    oversized = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="tier_good",
        claims=[
            StructuredClaim(claim_type="tier_box_summary", fact_ids=["box.pc.stream.ctr.full", "box.pc.stream.ctp.full"]),
            StructuredClaim(claim_type="tier_box_summary", fact_ids=["box.pc.foryou2.ctr.full", "box.pc.foryou2.ctp.full"]),
            StructuredClaim(claim_type="tier_box_summary", fact_ids=["box.pc.cothebanquantam.ctr.full", "box.pc.cothebanquantam.ctp.full"]),
            StructuredClaim(claim_type="tier_box_summary", fact_ids=["box.mob.stream.ctr.full", "box.mob.stream.ctp.full"]),
        ],
    )
    res_bud = validate_slide_draft(oversized, golden_bundle, site_cfg, deck_spec)
    assert res_bud.passed is False
    assert any(i.gate == "layout_budget" for i in res_bud.issues)

    fit_280 = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="tier_good",
        claims=[StructuredClaim(claim_type="static_note", fact_ids=[], lever_id="A" * 280)],
    )
    res_fit_280 = validate_slide_draft(fit_280, golden_bundle, site_cfg, deck_spec)
    assert not any(i.gate == "layout_budget" for i in res_fit_280.issues)

    over_305 = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="tier_good",
        claims=[StructuredClaim(claim_type="static_note", fact_ids=[], lever_id="A" * 305)],
    )
    res_over_305 = validate_slide_draft(over_305, golden_bundle, site_cfg, deck_spec)
    assert any(i.gate == "layout_budget" for i in res_over_305.issues)


# ---------------------------------------------------------------------------
# 3. Analyst Retry <= 2 & Smooth Fallback Tests (Mocked Gemini, 0 Real Calls)
# ---------------------------------------------------------------------------


def test_analyst_retry_up_to_2_and_fallback_on_mock_gemini(golden_bundle, site_cfg, deck_spec):
    # Case A: First attempt fails QA (w2 on Slide 3), retry #1 fixes to full -> passes without fallback
    w2_draft = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="tier_good",
        claims=[StructuredClaim(claim_type="tier_box_summary", fact_ids=["traffic.pc.pv.w2"])],
    )
    fixed_draft = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="tier_good",
        claims=[StructuredClaim(claim_type="tier_box_summary", fact_ids=["box.pc.stream.ctr.full", "box.pc.stream.ctp.full"])],
    )

    class _FakeRetryThenPass:
        def __init__(self) -> None:
            self.calls = 0

        def generate_content(self, *, model, contents, config):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(text=w2_draft.model_dump_json())
            assert "LẦN THỬ TRƯỚC BỊ QA TỪ CHỐI" in contents
            return SimpleNamespace(text=fixed_draft.model_dump_json())

    sdk_fix = _FakeRetryThenPass()
    analyst_fix = NarrativeAnalyst(
        GeminiClient(api_key="dummy", load_env=False, sdk_client=SimpleNamespace(models=sdk_fix)),
        max_retries=2,
    )
    d, r, qa, used_fb, traces = analyst_fix.generate_section(
        "executive_summary", "tier_good", golden_bundle, site_cfg, deck_spec
    )
    assert sdk_fix.calls == 2
    assert qa.passed is True
    assert used_fb is False
    assert len(traces) == 2 and traces[0]["qa_passed"] is False and traces[1]["qa_passed"] is True

    # Case B: Malformed JSON / missing keys / unknown fact_id across all retries -> <=3 calls then fallback
    bad_unknown_fact = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["unknown.fact.id"])],
    )

    class _FakeAlwaysFailsQa:
        def __init__(self) -> None:
            self.calls = 0

        def generate_content(self, *, model, contents, config):
            self.calls += 1
            return SimpleNamespace(text=bad_unknown_fact.model_dump_json())

    sdk_fail_qa = _FakeAlwaysFailsQa()
    analyst_fb = NarrativeAnalyst(
        GeminiClient(api_key="dummy", load_env=False, sdk_client=SimpleNamespace(models=sdk_fail_qa)),
        max_retries=2,
    )
    d_fb, r_fb, qa_fb, used_fb_flag, traces_fb = analyst_fb.generate_section(
        "site_traffic_overview", "insights_body", golden_bundle, site_cfg, deck_spec
    )
    assert sdk_fail_qa.calls == 3  # 1 initial + 2 retries
    assert used_fb_flag is True
    assert qa_fb.passed is True
    assert len(traces_fb) == 3

    # Case C: Malformed JSON or Timeout -> immediate smooth fallback
    for exc_or_text in ("{broken json", '{"slide_id": "missing_fields"}', TimeoutError("API timed out")):
        class _FakeErrorModels:
            def generate_content(self, *, model, contents, config):
                if isinstance(exc_or_text, Exception):
                    raise exc_or_text
                return SimpleNamespace(text=exc_or_text)

        analyst_err = NarrativeAnalyst(
            GeminiClient(api_key="dummy", load_env=False, sdk_client=SimpleNamespace(models=_FakeErrorModels())),
            max_retries=2,
        )
        _, r_err, qa_err, used_fb_err, _ = analyst_err.generate_section(
            "detail_overview", "insights_body", golden_bundle, site_cfg, deck_spec
        )
        assert used_fb_err is True
        assert qa_err.passed is True
        assert len(r_err.bullets) >= 1


# ---------------------------------------------------------------------------
# 4. 14-Slide Template Fallback Acceptance Criteria Tests
# ---------------------------------------------------------------------------


def test_template_fallback_14_slides_acceptance_criteria(golden_bundle, site_cfg, deck_spec):
    analyst = NarrativeAnalyst(llm_client=None, max_retries=2)
    result = analyst.generate_deck(golden_bundle, site_cfg, deck_spec, use_llm=False)

    assert result.narrative_source == "fallback"
    assert result.model_id is None

    # All 14 slides & all text_boxes present, non-empty, 100% passing all 5 QA gates
    expected_boxes = [(s.id, tb.name) for s in deck_spec.slides for tb in s.text_boxes]
    assert set(result.drafts.keys()) == set(expected_boxes)

    lever_ids = {lr.lever_id for lr in site_cfg.lever_rules}
    facts_map = {f.fact_id: f for f in golden_bundle.facts}

    for key in expected_boxes:
        qa = result.qa_results[key]
        rendered = result.rendered_drafts[key]
        assert qa.passed is True, f"QA failed for {key}: {qa.issues}"
        assert rendered.full_text.strip() != ""

    # Every analytical LLM_TARGET_SECTIONS insight has >=1 valid fact_id & recommendations map via lever_rules
    for key in LLM_TARGET_SECTIONS:
        draft = result.drafts[key]
        for cl in draft.claims:
            assert len(cl.fact_ids) >= 1
            assert all(fid in facts_map and facts_map[fid].eligible for fid in cl.fact_ids)
            if key[1] in {"rec_priority_1", "rec_priority_2"}:
                assert cl.lever_id in lever_ids

    # Check rendered Vietnamese sentences for Slide 10 & Slide 12 (foryou1 Mob & BTV Mob)
    s12_text = result.rendered_drafts[("pc_mob_divergence", "insights_body")].full_text
    assert "Dành cho bạn - top (ALG) (Mob)" in s12_text
    assert "Thứ 5 (05/11–12/11)" in s12_text
    assert "4.1%" in s12_text
    assert "tăng mạnh" not in s12_text

    s10_text = result.rendered_drafts[("mob_kpi_table", "summary_box")].full_text
    assert "Tin liên quan (BTV) (Mob)" in s10_text
    assert "1.53pp" in s10_text


# ---------------------------------------------------------------------------
# 5. Audit Exporter, Orchestrator & CLI (--no-llm --skip-slides) Tests
# ---------------------------------------------------------------------------


def test_audit_exporter_orchestrator_and_cli_no_llm_skip_slides(
    golden_dataset, golden_bundle, site_cfg, deck_spec, tmp_path, monkeypatch
):
    # Direct audit_exporter check: 5+ JSONs (allow_nan=False) and 7 CSV tables
    audit_res = export_audit_bundle(
        dataset=golden_dataset,
        bundle=golden_bundle,
        site_config=site_cfg,
        audit_dir=tmp_path / "direct_audit",
        narrative_source="fallback",
        config_paths={"site_yaml": SITE_YAML, "slide_spec_yaml": SLIDE_SPEC_YAML},
    )
    assert set(audit_res.json_files.keys()) == {
        "metrics_bundle.json",
        "facts.json",
        "findings.json",
        "data_quality.json",
        "run_manifest.json",
    }
    assert set(audit_res.csv_files.keys()) == {
        "traffic_summary.csv",
        "detail_overview.csv",
        "internal_share.csv",
        "pc_boxes.csv",
        "mob_boxes.csv",
        "btv_vs_alg.csv",
        "waterfall_contrib.csv",
    }
    for jf in audit_res.json_files.values():
        loaded = json.loads(jf.read_text(encoding="utf-8"))
        # Must re-serialize cleanly with allow_nan=False
        json.dumps(loaded, allow_nan=False, sort_keys=True)
    for cf in audit_res.csv_files.values():
        assert cf.exists() and len(pd.read_csv(cf)) >= 1

    # Full CLI --no-llm --skip-slides run
    cli_out = tmp_path / "cli_out"
    code = cli.main(
        ["--site", "thanhnien", "--latest", "--no-llm", "--skip-slides", "--out-dir", str(cli_out)]
    )
    assert code == 0

    run_dir = cli_out / "thanhnien_20261102_20261115"
    manifest = json.loads((run_dir / "audit" / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["site_id"] == "thanhnien"
    assert manifest["dataset_tag"] == "REAL"
    assert manifest["narrative_source"] == "fallback"
    assert manifest["model_id"] is None
    assert len(manifest["source_files"]) == 2
    assert len(manifest["applied_overrides"]) == 5
    assert manifest["nm_fact_count"] > 0
    assert "site_yaml" in manifest["config_hashes"]
    assert "slide_spec_yaml" in manifest["config_hashes"]
    assert (run_dir / "charts" / "fig5_divergence.png").exists()

    # Missing GEMINI_API_KEY without --no-llm must exit != 0 cleanly
    monkeypatch.setattr("cli.load_dotenv", lambda **kw: False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_USE_VERTEXAI", raising=False)
    monkeypatch.setattr("report_agent.orchestrator.GeminiClient", lambda **kw: GeminiClient(load_env=False, **kw))
    err_code = cli.main(
        ["--site", "thanhnien", "--latest", "--skip-slides", "--out-dir", str(tmp_path / "err_out")]
    )
    assert err_code != 0


# ---------------------------------------------------------------------------
# 6. Audit Regression Tests (A2, A4, B2, B3, B5, B6, B7, B8)
# ---------------------------------------------------------------------------


def test_a2_qa_five_attack_scenarios_and_b7_b8(golden_bundle, site_cfg, deck_spec):
    # Attack 1: Ratio string "70/30" must NOT sneak past date whitelist
    d_ratio = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow"])],
        free_commentary="Phân bổ xấp xỉ 70/30 giữa hai nhóm.",
    )
    res_ratio = validate_slide_draft(d_ratio, golden_bundle, site_cfg, deck_spec)
    assert res_ratio.passed is False
    assert any(i.gate == "zero_unanchored_numbers" for i in res_ratio.issues)
    assert any(i.gate == "free_commentary_disabled" for i in res_ratio.issues)

    # Valid date with context is still whitelisted by Gate 3
    d_date = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow"])],
        free_commentary="Đối chiếu từ 02/11 đến 15/11/2026 trên Hình 1.",
    )
    res_date = validate_slide_draft(d_date, golden_bundle, site_cfg, deck_spec, allow_free_commentary=True)
    assert res_date.passed is True

    # Attack 2: lever_action mismatch (wrong box & wrong device)
    d_wrong_box = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="rec_priority_1",
        claims=[
            StructuredClaim(
                claim_type="lever_action",
                fact_ids=["box.pc.foryou1.ctr.full"],
                lever_id="waste_view_boxcate",
            )
        ],
    )
    res_wb = validate_slide_draft(d_wrong_box, golden_bundle, site_cfg, deck_spec)
    assert res_wb.passed is False
    assert any(i.gate == "scope_device_guard" for i in res_wb.issues)

    d_wrong_dev = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="rec_priority_1",
        claims=[
            StructuredClaim(
                claim_type="lever_action",
                fact_ids=["box.pc.foryou1.click.wow"],
                lever_id="mobile_alg_decline",
            )
        ],
    )
    res_wd = validate_slide_draft(d_wrong_dev, golden_bundle, site_cfg, deck_spec)
    assert res_wd.passed is False
    assert any(i.gate == "scope_device_guard" for i in res_wd.issues)

    # Attack 3: Cross-device slide guard (mob fact on pc_kpi_table; pc fact on mob_kpi_table)
    d_pc_slide_mob_fact = StructuredSlideDraft(
        slide_id="pc_kpi_table",
        section_key="summary_box",
        claims=[
            StructuredClaim(
                claim_type="mover_contrib",
                fact_ids=[
                    "box.mob.related_btv.contrib_pp.wow",
                    "box.mob.related_btv.click.wow",
                    "box.mob.related_btv.leave_one_pair_out.wow",
                ],
            )
        ],
    )
    res_sm = validate_slide_draft(d_pc_slide_mob_fact, golden_bundle, site_cfg, deck_spec)
    assert res_sm.passed is False
    assert any(i.gate == "scope_device_guard" for i in res_sm.issues)

    # Attack 4: claim_type mismatch with metric/entity (traffic_baseline citing box CTR)
    d_mismatch = StructuredSlideDraft(
        slide_id="site_traffic_overview",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["box.pc.foryou1.ctr.full"])],
    )
    res_mm = validate_slide_draft(d_mismatch, golden_bundle, site_cfg, deck_spec)
    assert res_mm.passed is False
    assert any(i.gate == "fact_integrity" for i in res_mm.issues)

    # Attack 5: free_commentary with number in words or fabricated causality rejected by default
    for bad_fc in (
        "Click giảm gần một nửa trong kỳ.",
        "Suy giảm do lỗi sau bản release tối qua.",
    ):
        d_fc = StructuredSlideDraft(
            slide_id="site_traffic_overview",
            section_key="insights_body",
            claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow"])],
            free_commentary=bad_fc,
        )
        res_fc = validate_slide_draft(d_fc, golden_bundle, site_cfg, deck_spec)
        assert res_fc.passed is False
        assert any(i.gate == "free_commentary_disabled" for i in res_fc.issues)

    # B8: generalized ratio-on-share forbidden pattern catches arbitrary decimals (e.g., 2.45x), not only 1.85x
    d_b8 = StructuredSlideDraft(
        slide_id="internal_navigation_share",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="internal_share", fact_ids=["chart3.mob.detail_rec.click_share"])],
        free_commentary="Tỷ trọng nhóm này cao gấp 2.45x.",
    )
    res_b8 = validate_slide_draft(d_b8, golden_bundle, site_cfg, deck_spec)
    assert res_b8.passed is False
    assert any(i.gate == "forbidden_claims" for i in res_b8.issues)

    # B7: dynamic mover_min_abs_contrib_pp in empty_group fact and QA whitelist
    cfg_08 = site_cfg.model_copy(deep=True)
    cfg_08.thresholds.mover_min_abs_contrib_pp = 0.8
    from report_agent.analytics.engine import generate_facts

    facts_08 = generate_facts(
        web_df=pd.DataFrame(columns=["Type", "Pageview", "date_dt"]),
        traffic_summary=golden_bundle.traffic_summary,
        baseline_state=golden_bundle.baseline_state,
        detail_overview=golden_bundle.detail_overview,
        internal_share=golden_bundle.internal_share,
        alg_comparison=golden_bundle.alg_comparison,
        kpi_rows=golden_bundle.kpi_rows,
        robustness=golden_bundle.robustness,
        outliers=golden_bundle.outliers,
        btv_vs_alg=golden_bundle.btv_vs_alg,
        funnel_retention=golden_bundle.funnel_retention,
        movers=golden_bundle.movers,
        growth_ratio=golden_bundle.growth_ratio,
        site_config=cfg_08,
    )
    empty_pc = next(f for f in facts_08 if f.fact_id == "movers.pc.negative.empty")
    assert "±0.8 điểm phần trăm" in empty_pc.formatted

    d_b7 = StructuredSlideDraft(
        slide_id="pc_kpi_table",
        section_key="summary_box",
        claims=[StructuredClaim(claim_type="empty_group", fact_ids=["movers.pc.negative.empty"])],
        free_commentary="Không có box nào vượt ±0.8 điểm phần trăm.",
    )
    res_b7 = validate_slide_draft(d_b7, golden_bundle, cfg_08, deck_spec, allow_free_commentary=True)
    assert not any(i.gate == "zero_unanchored_numbers" for i in res_b7.issues)


def test_a4_and_b2_b3_claim_renderer_fixes(golden_bundle, site_cfg):
    # A4: ALG beats BTV (ctr_ratio=0.80, ctp_ratio=0.80) -> "ALG có CTR gấp 1.25x" and never "gấp 0.80x"
    b_alg = golden_bundle.model_copy(deep=True)
    fmap = {f.fact_id: f for f in b_alg.facts}
    for row in b_alg.btv_vs_alg:
        if row.device == "pc":
            row.ctr_ratio = 0.80
            row.ctp_ratio = 0.80
            row.btv_ctr_pct = 2.00
            row.alg_ctr_pct = 2.50
    fmap["btv_vs_alg.pc.ctr_ratio.full"].value = 0.80
    fmap["btv_vs_alg.pc.ctr_ratio.full"].formatted = "0.80x"
    fmap["btv_vs_alg.pc.ctp_ratio.full"].value = 0.80
    fmap["btv_vs_alg.pc.ctp_ratio.full"].formatted = "0.80x"

    draft_alg = StructuredSlideDraft(
        slide_id="btv_vs_alg",
        section_key="insights_body",
        claims=[
            StructuredClaim(
                claim_type="btv_vs_alg_matched",
                fact_ids=["btv_vs_alg.pc.ctr_ratio.full", "btv_vs_alg.pc.ctp_ratio.full", "btv_vs_alg.pc.uv_diff.full"],
            )
        ],
    )
    rendered_alg = render_slide_draft(draft_alg, b_alg, site_cfg)
    txt_alg = rendered_alg.bullets[0]
    assert "gấp 0.80x" not in txt_alg
    assert "Tin liên quan ALG có CTR gấp 1.25x" in txt_alg
    assert "CTP gấp 1.25x so với BTV" in txt_alg

    # Mixed case: ALG wins CTR (0.80), BTV wins CTP (1.25)
    fmap["btv_vs_alg.pc.ctp_ratio.full"].value = 1.25
    fmap["btv_vs_alg.pc.ctp_ratio.full"].formatted = "1.25x"
    rendered_mix = render_slide_draft(draft_alg, b_alg, site_cfg)
    txt_mix = rendered_mix.bullets[0]
    assert "gấp 0.80x" not in txt_mix
    assert "ALG có CTR gấp 1.25x" in txt_mix
    assert "BTV có CTP gấp 1.25x" in txt_mix

    # B2: no nested ((...)), đ.p. included in detail_vs_baseline, Vietnamese non-monotone
    d_tier = StructuredSlideDraft(
        slide_id="executive_summary",
        section_key="tier_neutral",
        claims=[StructuredClaim(claim_type="tier_box_summary", fact_ids=["box.mob.related_btv.ctr.full", "box.mob.related_btv.ctp.full"])],
    )
    txt_tier = render_slide_draft(d_tier, golden_bundle, site_cfg).bullets[0]
    assert "((" not in txt_tier and "))" not in txt_tier

    d_det = StructuredSlideDraft(
        slide_id="detail_overview",
        section_key="insights_body",
        claims=[
            StructuredClaim(
                claim_type="detail_vs_baseline",
                fact_ids=["detail.pc.click.wow", "detail.pc.ctr.wow", "detail.pc.ctr.w1", "detail.pc.ctr.w2", "traffic.pc.pv.wow"],
            )
        ],
    )
    txt_det = render_slide_draft(d_det, golden_bundle, site_cfg).bullets[0]
    assert "đ.p.)" in txt_det

    b_nm = golden_bundle.model_copy(deep=True)
    fn_f = next(f for f in b_nm.facts if f.fact_id.startswith("funnel.pc."))
    fn_f.metadata["non_monotone"] = True
    d_fn = StructuredSlideDraft(
        slide_id="btv_vs_alg",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="pc_funnel_drop", fact_ids=[fn_f.fact_id])],
    )
    txt_fn = render_slide_draft(d_fn, b_nm, site_cfg).bullets[0]
    assert "non-monotone" not in txt_fn
    assert "ngược chiều giảm dần dự kiến" in txt_fn

    # B3: outlier_note selects "giảm" when click_value < other_week_same_weekday_click
    b_out = golden_bundle.model_copy(deep=True)
    out_f = next(f for f in b_out.facts if f.fact_id == "outlier.mob.foryou1.20261112")
    out_f.metadata["click_value"] = 500.0
    out_f.metadata["other_week_same_weekday_click"] = 1200.0
    d_out = StructuredSlideDraft(
        slide_id="pc_mob_divergence",
        section_key="insights_body",
        claims=[StructuredClaim(claim_type="outlier_note", fact_ids=[out_f.fact_id])],
    )
    txt_out = render_slide_draft(d_out, b_out, site_cfg).bullets[0]
    assert ": giảm " in txt_out


def test_b5_b6_analyst_skips_tiers_excludes_duplicate_lever_and_filters_levers(
    golden_bundle, site_cfg, deck_spec
):
    # B6: traffic & detail sections receive zero lever rules
    for sid in ("site_traffic_overview", "detail_overview", "internal_navigation_share"):
        _, prompt = slice_context_for_section(sid, "insights_body", golden_bundle, site_cfg, deck_spec)
        assert "Lever rules:\n(không có)" in prompt

    # B5: generate_deck skips tier_good/tier_neutral/tier_weak & excludes rec_priority_1's lever in rec_priority_2
    assert ("executive_summary", "tier_good") not in LLM_TARGET_SECTIONS
    assert ("executive_summary", "tier_neutral") not in LLM_TARGET_SECTIONS
    assert ("executive_summary", "tier_weak") not in LLM_TARGET_SECTIONS

    seen_targets: list[str] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            header = contents.splitlines()[0]
            seen_targets.append(header)
            if "section_key='rec_priority_1'" in header:
                d = StructuredSlideDraft(
                    slide_id="executive_summary",
                    section_key="rec_priority_1",
                    claims=[StructuredClaim(claim_type="lever_action", fact_ids=["btv_vs_alg.pc.ctr_ratio.full"], lever_id="btv_vs_alg_gap")],
                )
                return SimpleNamespace(text=d.model_dump_json())
            if "section_key='rec_priority_2'" in header:
                # rec_priority_2 prompt must exclude btv_vs_alg_gap
                assert "btv_vs_alg_gap" not in contents.split("Lever rules:\n", 1)[1]
                d = StructuredSlideDraft(
                    slide_id="executive_summary",
                    section_key="rec_priority_2",
                    claims=[StructuredClaim(claim_type="lever_action", fact_ids=["box.pc.boxcate_1_13.efficiency_ratio.full"], lever_id="waste_view_boxcate")],
                )
                return SimpleNamespace(text=d.model_dump_json())
            # Other sections: return minimal valid or force clean fallback
            d = StructuredSlideDraft(slide_id="x", section_key="y", claims=[])
            return SimpleNamespace(text=d.model_dump_json())

    analyst = NarrativeAnalyst(
        GeminiClient(api_key="dummy", load_env=False, sdk_client=SimpleNamespace(models=_FakeModels())),
        max_retries=0,
    )
    res = analyst.generate_deck(golden_bundle, site_cfg, deck_spec, use_llm=True)
    assert res.llm_sections_total == 9
    assert not any("tier_good" in t or "tier_neutral" in t or "tier_weak" in t for t in seen_targets)
    p1_lever = res.drafts[("executive_summary", "rec_priority_1")].claims[0].lever_id
    p2_lever = res.drafts[("executive_summary", "rec_priority_2")].claims[0].lever_id
    assert p1_lever != p2_lever
