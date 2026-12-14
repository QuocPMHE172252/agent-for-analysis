"""Day 4 tests: 5 PNG charts (200 DPI, dynamic labels, cols_4, 7 rec boxes), GeminiClient mocks, and CLI --charts-only."""

from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path

import pandas as pd
import pytest
from PIL import Image

import cli
from report_agent.analytics.engine import run_analytics
from report_agent.charts.generator import (
    FIG5_SCOPE_FOOTNOTE,
    generate_all_charts,
    generate_fig3_share,
    generate_fig5_divergence,
)
from report_agent.data.local_provider import LocalDataProvider, load_site_config
from report_agent.llm.client import (
    GeminiClient,
    LlmResponseParseError,
    LlmTimeoutError,
    MissingApiKeyError,
)
from report_agent.schemas import Fact, StructuredClaim, StructuredSlideDraft
from scripts.bakeoff_gemini import build_bakeoff_slice, evaluate_bakeoff_draft

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"


@pytest.fixture(scope="module")
def site_cfg():
    return load_site_config(SITE_YAML)


@pytest.fixture(scope="module")
def golden_dataset(site_cfg):
    return LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(latest=True)


@pytest.fixture(scope="module")
def golden_bundle(golden_dataset, site_cfg):
    return run_analytics(golden_dataset, site_cfg)


def test_generate_all_five_charts_200dpi_and_dynamic_labels(golden_dataset, golden_bundle, site_cfg, tmp_path):
    res = generate_all_charts(golden_dataset, golden_bundle, site_cfg, tmp_path / "charts")
    expected_ids = [
        "fig1_traffic",
        "fig2_detail",
        "fig3_share",
        "fig4_btv_vs_alg",
        "fig5_divergence",
    ]
    assert list(res.artifacts.keys()) == expected_ids

    for cid in expected_ids:
        art = res.artifacts[cid]
        assert art.path.exists()
        assert art.path.stat().st_size > 15_000
        assert art.dpi == 200
        assert "02/11 – 15/11/2026" in art.title
        with Image.open(art.path) as img:
            assert img.format == "PNG"
            w, h = img.size
            assert w >= 1800 and h >= 800
            dpi = img.info.get("dpi")
            assert dpi is not None
            assert dpi[0] == pytest.approx(200.0, abs=1.0)
            assert dpi[1] == pytest.approx(200.0, abs=1.0)


def test_charts_use_dynamic_period_labels_on_shifted_dates(site_cfg, tmp_path):
    raw_web = pd.read_excel(
        GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx",
        engine="openpyxl",
    )
    raw_box = pd.read_excel(
        GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx",
        engine="openpyxl",
    )
    for df in (raw_web, raw_box):
        df["Date"] = df["Date"] + 14
        if "Timestamp" in df.columns:
            df["Timestamp"] = pd.to_datetime(df["Timestamp"]) + pd.Timedelta(days=14)

    w_path = tmp_path / "web_shifted.xlsx"
    b_path = tmp_path / "box_shifted.xlsx"
    raw_web.to_excel(w_path, index=False, sheet_name="Query result")
    raw_box.to_excel(b_path, index=False, sheet_name="Query result")

    shifted_ds = LocalDataProvider(site_cfg, web_files=w_path, box_files=b_path).load(latest=True)
    shifted_bundle = run_analytics(shifted_ds, site_cfg)
    assert shifted_ds.period.labels.full_label == "16/11 – 29/11/2026"

    res = generate_all_charts(shifted_ds, shifted_bundle, site_cfg, tmp_path / "charts_shifted")
    for art in res.artifacts.values():
        assert art.path.exists()
        assert "16/11 – 29/11/2026" in art.title
        assert "02/11" not in art.title
        assert "15/11" not in art.title


def test_fig3_uses_cols4_denominator_and_dynamic_title(golden_dataset, golden_bundle, site_cfg, tmp_path):
    art = generate_fig3_share(golden_bundle, site_cfg, tmp_path / "fig3.png")
    assert art.metadata["denominator"] == "cols_4"
    assert "Box phụ ở Detail (boxcate & dòng sự kiện)" in art.metadata["groups"]
    assert "Other_Site" not in art.metadata["groups"]
    assert "25.1%–32.5%" in art.title

    # Modifying Box rec click volume must dynamically change Fig 3 title & share
    mod_box = golden_dataset.box_df.copy()
    rec_mask = mod_box["chart3_group"] == "Box rec ở Detail"
    mod_box.loc[rec_mask, "Total Click"] = mod_box.loc[rec_mask, "Total Click"] * 2.0
    mod_ds = type(golden_dataset)(
        site_id=golden_dataset.site_id,
        web_df=golden_dataset.web_df.copy(),
        web_others_df=golden_dataset.web_others_df.copy(),
        box_df=mod_box,
        period=golden_dataset.period,
        quality_report=golden_dataset.quality_report,
    )
    mod_bundle = run_analytics(mod_ds, site_cfg)
    mod_art = generate_fig3_share(mod_bundle, site_cfg, tmp_path / "fig3_mod.png")
    assert "25.1%–32.5%" not in mod_art.title
    assert mod_art.metadata["detail_rec_shares"]["mob"] > 45.0


def test_fig5_fixed_seven_rec_boxes_and_exclusion_footnote(golden_bundle, site_cfg, tmp_path):
    art = generate_fig5_divergence(golden_bundle, site_cfg, tmp_path / "fig5.png")
    expected_seven = [
        "stream",
        "foryou2",
        "related_btv",
        "cothebanquantam",
        "foryou1",
        "related_alg",
        "tindocnhieu",
    ]
    assert art.metadata["included_box_ids"] == expected_seven
    assert "dongsukien" not in art.metadata["included_box_ids"]
    assert "boxcate_1_13" not in art.metadata["included_box_ids"]
    assert art.metadata["footnote"] == FIG5_SCOPE_FOOTNOTE
    assert "boxcate1–13" in art.metadata["footnote"]
    assert "Dòng sự kiện" in art.metadata["footnote"]
    assert art.metadata["phase_code"] == "divergent"
    assert "Lệch pha PC vs Mobile" in art.title

    # Dynamic Fig 5 title adapts when PC & Mobile move in the same direction (sync_up / sync_down)
    sync_up_bundle = golden_bundle.model_copy(deep=True)
    for row in sync_up_bundle.detail_overview:
        row.click_wow_pct = 4.2 if row.device == "pc" else 6.1
    art_up = generate_fig5_divergence(sync_up_bundle, site_cfg, tmp_path / "fig5_sync_up.png")
    assert art_up.metadata["phase_code"] == "sync_up"
    assert "Đồng pha Tăng PC & Mobile" in art_up.title

    sync_down_bundle = golden_bundle.model_copy(deep=True)
    for row in sync_down_bundle.detail_overview:
        row.click_wow_pct = -3.1 if row.device == "pc" else -5.6
    art_down = generate_fig5_divergence(sync_down_bundle, site_cfg, tmp_path / "fig5_sync_down.png")
    assert art_down.metadata["phase_code"] == "sync_down"
    assert "Đồng pha Giảm PC & Mobile" in art_down.title

    # If one rec box drops below min_volume_for_wow on PC, it is excluded from Fig 5 (intersection rule)
    mod_bundle = golden_bundle.model_copy(deep=True)
    for row in mod_bundle.kpi_rows:
        if row.device == "pc" and row.box_id == "tindocnhieu":
            row.eligible_for_wow = False
            row.click_wow_pct = None
    art_6 = generate_fig5_divergence(mod_bundle, site_cfg, tmp_path / "fig5_6boxes.png")
    assert len(art_6.metadata["included_box_ids"]) == 6
    assert "tindocnhieu" in art_6.metadata["excluded_rec_box_ids"]


def test_gemini_client_structured_output_mock_and_errors(golden_bundle, site_cfg, monkeypatch):
    # 1. Missing API key raises MissingApiKeyError cleanly
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(MissingApiKeyError, match="GEMINI_API_KEY"):
        GeminiClient(load_env=False)

    # 2. Valid structured JSON response parses & records trace with temperature=0.0
    valid_draft = StructuredSlideDraft(
        slide_id="slide_5_6_bakeoff",
        section_key="insights_body",
        claims=[
            StructuredClaim(
                claim_type="traffic_baseline",
                fact_ids=["traffic.pc.pv.wow", "traffic.mob.pv.wow"],
                hedge_level="firm",
            ),
            StructuredClaim(
                claim_type="detail_vs_baseline",
                fact_ids=["detail.mob.click.wow", "detail.mob.growth_ratio.wow"],
                hedge_level="firm",
            ),
        ],
        free_commentary="Suy giảm trên Mobile xuất phát từ nhóm box cá nhân hóa.",
    )

    captured_calls: list[dict] = []

    class _FakeModelsOk:
        def generate_content(self, *, model, contents, config):
            captured_calls.append({"model": model, "contents": contents, "config": config})
            return SimpleNamespace(text=valid_draft.model_dump_json())

    client_ok = GeminiClient(
        api_key="dummy-key",
        model_id="gemini-2.5-flash",
        temperature=0.0,
        load_env=False,
        sdk_client=SimpleNamespace(models=_FakeModelsOk()),
    )
    sys_inst, prompt, facts_map = build_bakeoff_slice(golden_bundle, site_cfg)
    assert "growth_comparison" not in prompt
    res = client_ok.generate_structured(prompt, StructuredSlideDraft, system_instruction=sys_inst)
    assert res.parsed.slide_id == "slide_5_6_bakeoff"
    assert len(res.parsed.claims) == 2
    assert res.trace.success is True
    assert res.trace.temperature == 0.0
    assert res.trace.model_id == "gemini-2.5-flash"
    assert res.trace.latency_ms >= 0.0
    assert captured_calls[0]["config"].temperature == 0.0

    eval_ok = evaluate_bakeoff_draft(res.parsed, facts_map)
    assert eval_ok["passed"] is True
    assert eval_ok["invalid_claim_types"] == []

    # Bake-off evaluator catches invalid claim_type, ineligible fact_id, and leaked KPI numbers
    bad_draft = StructuredSlideDraft(
        slide_id="slide_5_6_bakeoff",
        section_key="insights_body",
        claims=[
            StructuredClaim(
                claim_type="growth_comparison",
                fact_ids=["detail.pc.growth_ratio.wow", "nonexistent.fact"],
            )
        ],
        free_commentary="Click giảm 5.60% trên Mobile.",
    )
    eval_bad = evaluate_bakeoff_draft(bad_draft, facts_map)
    assert eval_bad["passed"] is False
    assert eval_bad["invalid_claim_types"] == ["growth_comparison"]
    assert eval_bad["invalid_fact_ids"] == ["nonexistent.fact"]
    assert eval_bad["ineligible_fact_ids"] == ["detail.pc.growth_ratio.wow"]
    assert "5.60%" in eval_bad["unanchored_numbers"]

    # 3. Malformed JSON raises LlmResponseParseError and records failure trace
    class _FakeModelsBadJson:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(text="{not valid json")

    client_bad = GeminiClient(
        api_key="dummy-key",
        load_env=False,
        sdk_client=SimpleNamespace(models=_FakeModelsBadJson()),
    )
    with pytest.raises(LlmResponseParseError):
        client_bad.generate_structured("test prompt", StructuredSlideDraft)
    assert client_bad.traces[-1].success is False

    # 4. Timeout raises LlmTimeoutError and records failure trace
    class _FakeModelsTimeout:
        def generate_content(self, *, model, contents, config):
            raise TimeoutError("Request timed out")

    client_to = GeminiClient(
        api_key="dummy-key",
        load_env=False,
        sdk_client=SimpleNamespace(models=_FakeModelsTimeout()),
    )
    with pytest.raises(LlmTimeoutError):
        client_to.generate_structured("test prompt", StructuredSlideDraft)
    assert client_to.traces[-1].success is False


def test_cli_charts_only_generates_five_pngs(tmp_path):
    exit_code = cli.main(
        ["--site", "thanhnien", "--latest", "--charts-only", "--out-dir", str(tmp_path)]
    )
    assert exit_code == 0
    charts_dir = tmp_path / "thanhnien_20261102_20261115" / "charts"
    for fname in (
        "fig1_traffic.png",
        "fig2_detail.png",
        "fig3_share.png",
        "fig4_btv_vs_alg.png",
        "fig5_divergence.png",
    ):
        fpath = charts_dir / fname
        assert fpath.exists()
        assert fpath.stat().st_size > 15_000
