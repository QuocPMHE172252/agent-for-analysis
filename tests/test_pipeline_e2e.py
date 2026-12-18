"""Day 6 end-to-end CLI tests: Golden (--no-llm & mock Gemini), SYNTHETIC swapped+14d period, and CLI error paths."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from docx import Document
from pptx import Presentation

import cli
from report_agent.agents.analyst import LLM_TARGET_SECTIONS
from report_agent.llm.client import GeminiClient
from report_agent.schemas import StructuredClaim, StructuredSlideDraft

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
GOLDEN_WEB = GOLDEN_DIR / "external_website_overview_02152026_15112026_mob_pc_others.xlsx"
GOLDEN_BOX = GOLDEN_DIR / "external_box_rec_overview_02152026_15112026_mob_pc.xlsx"


def _all_pptx_text(pptx_path: Path) -> str:
    prs = Presentation(str(pptx_path))
    parts: list[str] = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        parts.append(cell.text_frame.text)
    return "\n".join(parts)


def _all_docx_text(docx_path: Path) -> str:
    doc = Document(str(docx_path))
    parts: list[str] = [p.text for p in doc.paragraphs if p.text]
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    parts.append(cell.text)
    return "\n".join(parts)


def test_e2e_cli_golden_no_llm_and_mock_gemini(tmp_path, monkeypatch):
    # 1. Golden --no-llm --verify-strict
    out_fb = tmp_path / "out_fallback"
    code_fb = cli.main(
        [
            "--site",
            "thanhnien",
            "--latest",
            "--no-llm",
            "--verify-strict",
            "--out-dir",
            str(out_fb),
        ]
    )
    assert code_fb == 0

    run_dir_fb = out_fb / "thanhnien_20261102_20261115"
    pptx_fb = run_dir_fb / "report.pptx"
    docx_fb = run_dir_fb / "report.docx"
    assert pptx_fb.exists()
    assert docx_fb.exists()
    prs_fb = Presentation(str(pptx_fb))
    assert len(prs_fb.slides) == 14
    doc_fb = Document(str(docx_fb))
    assert len(doc_fb.inline_shapes) == 5

    for fig in (
        "fig1_traffic.png",
        "fig2_detail.png",
        "fig3_share.png",
        "fig4_btv_vs_alg.png",
        "fig5_divergence.png",
    ):
        assert (run_dir_fb / "charts" / fig).exists()

    for jf in (
        "metrics_bundle.json",
        "facts.json",
        "findings.json",
        "data_quality.json",
        "run_manifest.json",
    ):
        assert (run_dir_fb / "audit" / jf).exists()

    manifest_fb = json.loads((run_dir_fb / "audit" / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest_fb["dataset_tag"] == "REAL"
    assert manifest_fb["narrative_source"] == "fallback"
    assert manifest_fb["model_id"] is None

    # 2. Golden with mocked Gemini SDK (no real network call)
    canned_by_target = {
        ("executive_summary", "rec_priority_1"): StructuredSlideDraft(
            slide_id="executive_summary",
            section_key="rec_priority_1",
            claims=[StructuredClaim(claim_type="lever_action", fact_ids=["btv_vs_alg.pc.ctr_ratio.full"], lever_id="btv_vs_alg_gap")],
        ),
        ("executive_summary", "rec_priority_2"): StructuredSlideDraft(
            slide_id="executive_summary",
            section_key="rec_priority_2",
            claims=[StructuredClaim(claim_type="lever_action", fact_ids=["box.pc.boxcate_1_13.efficiency_ratio.full"], lever_id="waste_view_boxcate")],
        ),
        ("site_traffic_overview", "insights_body"): StructuredSlideDraft(
            slide_id="site_traffic_overview",
            section_key="insights_body",
            claims=[StructuredClaim(claim_type="traffic_baseline", fact_ids=["traffic.pc.pv.wow", "traffic.pc.pv.w1", "traffic.pc.pv.w2", "traffic.pc.user.wow"])],
        ),
        ("detail_overview", "insights_body"): StructuredSlideDraft(
            slide_id="detail_overview",
            section_key="insights_body",
            claims=[StructuredClaim(claim_type="detail_vs_baseline", fact_ids=["detail.mob.click.wow", "detail.mob.view.wow", "detail.mob.ctr.wow", "detail.mob.growth_ratio.wow", "traffic.mob.pv.wow"])],
        ),
        ("internal_navigation_share", "insights_body"): StructuredSlideDraft(
            slide_id="internal_navigation_share",
            section_key="insights_body",
            claims=[StructuredClaim(claim_type="internal_share", fact_ids=["chart3.mob.detail_rec.click_share", "chart3.pc.detail_rec.click_share"])],
        ),
        ("pc_kpi_table", "summary_box"): StructuredSlideDraft(
            slide_id="pc_kpi_table",
            section_key="summary_box",
            claims=[StructuredClaim(claim_type="empty_group", fact_ids=["movers.pc.negative.empty"])],
        ),
        ("mob_kpi_table", "summary_box"): StructuredSlideDraft(
            slide_id="mob_kpi_table",
            section_key="summary_box",
            claims=[StructuredClaim(claim_type="mover_contrib", fact_ids=["box.mob.related_btv.contrib_pp.wow", "box.mob.related_btv.click.wow", "box.mob.related_btv.leave_one_pair_out.wow"])],
        ),
        ("btv_vs_alg", "insights_body"): StructuredSlideDraft(
            slide_id="btv_vs_alg",
            section_key="insights_body",
            claims=[StructuredClaim(claim_type="btv_vs_alg_matched", fact_ids=["btv_vs_alg.pc.ctr_ratio.full", "btv_vs_alg.pc.ctp_ratio.full", "btv_vs_alg.pc.uv_diff.full"])],
        ),
        ("pc_mob_divergence", "insights_body"): StructuredSlideDraft(
            slide_id="pc_mob_divergence",
            section_key="insights_body",
            claims=[StructuredClaim(claim_type="mover_single_day_dominated", fact_ids=["box.mob.foryou1.contrib_pp.wow", "box.mob.foryou1.click.wow", "box.mob.foryou1.leave_one_pair_out.wow"], hedge_level="cautious")],
        ),
    }
    assert set(canned_by_target.keys()) == set(LLM_TARGET_SECTIONS)

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            facts_block = contents.split("Facts hợp lệ (eligible=True):\n", 1)[1].split(
                "\n\nFindings liên quan:", 1
            )[0]
            for (sid, sec), draft in canned_by_target.items():
                if f"slide_id={sid!r}, section_key={sec!r}" in contents:
                    for cl in draft.claims:
                        for fid in cl.fact_ids:
                            assert fid in facts_block, (
                                f"Fact {fid!r} required by mock ({sid}, {sec}) is missing from prompt slice!"
                            )
                    return SimpleNamespace(text=draft.model_dump_json())
            raise AssertionError(f"Unexpected prompt target: {contents[:160]}")

    monkeypatch.setattr(
        "report_agent.orchestrator.GeminiClient",
        lambda **kw: GeminiClient(
            api_key="dummy-key",
            model_id="gemini-2.5-flash-mock",
            load_env=False,
            sdk_client=SimpleNamespace(models=_FakeModels()),
            **{k: v for k, v in kw.items() if k not in {"api_key", "model_id", "load_env", "sdk_client"}},
        ),
    )

    out_llm = tmp_path / "out_mock_gemini"
    code_llm = cli.main(
        [
            "--site",
            "thanhnien",
            "--from",
            "2026-11-02",
            "--to",
            "2026-11-15",
            "--out-dir",
            str(out_llm),
        ]
    )
    assert code_llm == 0

    run_dir_llm = out_llm / "thanhnien_20261102_20261115"
    assert (run_dir_llm / "report.pptx").exists()
    assert (run_dir_llm / "report.docx").exists()
    assert (run_dir_llm / "audit" / "llm_trace.json").exists()
    llm_traces = json.loads((run_dir_llm / "audit" / "llm_trace.json").read_text(encoding="utf-8"))
    assert len(llm_traces) == len(LLM_TARGET_SECTIONS)
    assert all(t.get("qa_passed") is True and "error" not in t for t in llm_traces)
    manifest_llm = json.loads((run_dir_llm / "audit" / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest_llm["narrative_source"] == "gemini"
    assert manifest_llm["model_id"] == "gemini-2.5-flash-mock"
    assert "gemini-2.5-flash-mock" in _all_pptx_text(run_dir_llm / "report.pptx")
    assert "gemini-2.5-flash-mock" in _all_docx_text(run_dir_llm / "report.docx")


def test_e2e_cli_synthetic_swapped_w1_w2_shifted_14_days(tmp_path):
    """Build a dynamic SYNTHETIC dataset (W1<->W2 swap + 14-day shift -> 2026-11-16..2026-11-29) and run full CLI."""
    raw_web = pd.read_excel(GOLDEN_WEB, engine="openpyxl")
    raw_box = pd.read_excel(GOLDEN_BOX, engine="openpyxl")

    # Golden Excel serial dates: W1 = 46328..46334, W2 = 46335..46341
    # Swap W1<->W2 AND shift +14 days => W1 becomes 46342..46348 (16-22/11), W2 becomes 46349..46355 (23-29/11)
    for df in (raw_web, raw_box):
        is_w1 = df["Date"] <= 46334
        swapped_date = np.where(is_w1, df["Date"] + 7, df["Date"] - 7)
        df["Date"] = swapped_date + 14
        if "Timestamp" in df.columns:
            ts = pd.to_datetime(df["Timestamp"])
            swapped_ts = ts.where(~is_w1, ts + pd.Timedelta(days=7)).where(is_w1, ts - pd.Timedelta(days=7))
            df["Timestamp"] = swapped_ts + pd.Timedelta(days=14)

    synth_dir = tmp_path / "synth_data"
    synth_dir.mkdir(parents=True, exist_ok=True)
    raw_web.to_excel(synth_dir / "website_synth.xlsx", index=False, sheet_name="Query result")
    raw_box.to_excel(synth_dir / "box_synth.xlsx", index=False, sheet_name="Query result")

    out_synth = tmp_path / "out_synth"
    code = cli.main(
        [
            "--site",
            "thanhnien",
            "--data-dir",
            str(synth_dir),
            "--latest",
            "--no-llm",
            "--dataset-tag",
            "SYNTHETIC",
            "--out-dir",
            str(out_synth),
        ]
    )
    assert code == 0

    run_dir = out_synth / "thanhnien_20261116_20261129"
    pptx_path = run_dir / "report.pptx"
    docx_path = run_dir / "report.docx"
    assert pptx_path.exists()
    assert docx_path.exists()
    prs = Presentation(str(pptx_path))
    assert len(prs.slides) == 14
    doc_synth = Document(str(docx_path))
    assert len(doc_synth.inline_shapes) == 5

    for fig in (
        "fig1_traffic.png",
        "fig2_detail.png",
        "fig3_share.png",
        "fig4_btv_vs_alg.png",
        "fig5_divergence.png",
    ):
        assert (run_dir / "charts" / fig).exists()

    manifest = json.loads((run_dir / "audit" / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["dataset_tag"] == "SYNTHETIC"
    assert manifest["period"]["start_date"] == "2026-11-16"
    assert manifest["period"]["end_date"] == "2026-11-29"
    assert manifest["narrative_source"] == "fallback"

    full_txt = _all_pptx_text(pptx_path)
    assert "16/11 – 29/11/2026" in full_txt
    assert "SYNTHETIC" in full_txt
    assert "{{" not in full_txt and "}}" not in full_txt and "TODO" not in full_txt

    full_docx_txt = _all_docx_text(docx_path)
    assert "16/11 – 29/11/2026" in full_docx_txt
    assert "SYNTHETIC" in full_docx_txt
    assert "{{" not in full_docx_txt and "}}" not in full_docx_txt and "TODO" not in full_docx_txt


def test_e2e_cli_error_paths(tmp_path, capsys, monkeypatch):
    out_err = tmp_path / "out_err"

    # 1. Requested period outside available data coverage
    c1 = cli.main(
        [
            "--site",
            "thanhnien",
            "--from",
            "2026-10-05",
            "--to",
            "2026-10-18",
            "--no-llm",
            "--out-dir",
            str(out_err),
        ]
    )
    err1 = capsys.readouterr().err
    assert c1 != 0
    assert "2026-11-02" in err1 and "2026-11-15" in err1

    # 2. < 14 days
    c2 = cli.main(
        [
            "--site",
            "thanhnien",
            "--from",
            "2026-11-02",
            "--to",
            "2026-11-08",
            "--no-llm",
            "--out-dir",
            str(out_err),
        ]
    )
    err2 = capsys.readouterr().err
    assert c2 != 0
    assert "14 ngày" in err2

    # 3. Does not start on Monday
    c3 = cli.main(
        [
            "--site",
            "thanhnien",
            "--from",
            "2026-11-03",
            "--to",
            "2026-11-16",
            "--no-llm",
            "--out-dir",
            str(out_err),
        ]
    )
    err3 = capsys.readouterr().err
    assert c3 != 0
    assert "Thứ 2" in err3

    # 4. Missing GEMINI_API_KEY without --no-llm
    monkeypatch.setattr("cli.load_dotenv", lambda **kw: False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_USE_VERTEXAI", raising=False)
    monkeypatch.setattr("report_agent.orchestrator.GeminiClient", lambda **kw: GeminiClient(load_env=False, **kw))
    c4 = cli.main(
        [
            "--site",
            "thanhnien",
            "--latest",
            "--out-dir",
            str(out_err),
        ]
    )
    err4 = capsys.readouterr().err
    assert c4 != 0
    assert "GEMINI_API_KEY" in err4


def test_e2e_cli_legacy_notebook_compat_prints_exit_depth_and_alg(tmp_path, capsys):
    out_leg = tmp_path / "out_legacy"
    code = cli.main(
        [
            "--site",
            "thanhnien",
            "--latest",
            "--charts-only",
            "--legacy-notebook-compat",
            "--out-dir",
            str(out_leg),
        ]
    )
    assert code == 0
    out_txt = capsys.readouterr().out
    assert "Đối soát Legacy Notebook (.mean() vs Weighted D1):" in out_txt
    assert "Đối soát Legacy Notebook (Nhóm ALG/Phi-thuật toán _per cũ vs Định nghĩa sạch):" in out_txt
    assert "-5.10% vs -5.03%" in out_txt
    assert "+5.39% vs +5.42%" in out_txt


def test_e2e_cli_format_flags_docx_and_pptx_only(tmp_path):
    # 1. --format docx: only report.docx created
    out_docx = tmp_path / "out_docx"
    c_docx = cli.main(
        ["--site", "thanhnien", "--latest", "--no-llm", "--format", "docx", "--out-dir", str(out_docx)]
    )
    assert c_docx == 0
    dir_docx = out_docx / "thanhnien_20261102_20261115"
    assert (dir_docx / "report.docx").exists()
    assert not (dir_docx / "report.pptx").exists()
    assert len(Document(str(dir_docx / "report.docx")).inline_shapes) == 5

    # 2. --format pptx: only report.pptx created
    out_pptx = tmp_path / "out_pptx"
    c_pptx = cli.main(
        ["--site", "thanhnien", "--latest", "--no-llm", "--format", "pptx", "--out-dir", str(out_pptx)]
    )
    assert c_pptx == 0
    dir_pptx = out_pptx / "thanhnien_20261102_20261115"
    assert (dir_pptx / "report.pptx").exists()
    assert not (dir_pptx / "report.docx").exists()
    assert len(Presentation(str(dir_pptx / "report.pptx")).slides) == 14

    # 3. --skip-doc: neither report.docx nor report.pptx created, charts & audit intact
    out_skip = tmp_path / "out_skip"
    c_skip = cli.main(
        ["--site", "thanhnien", "--latest", "--no-llm", "--skip-doc", "--out-dir", str(out_skip)]
    )
    assert c_skip == 0
    dir_skip = out_skip / "thanhnien_20261102_20261115"
    assert not (dir_skip / "report.docx").exists()
    assert not (dir_skip / "report.pptx").exists()
    assert (dir_skip / "charts" / "fig1_traffic.png").exists()
    assert (dir_skip / "audit" / "run_manifest.json").exists()


def test_a6_stale_file_cleanup_qa_manifest_and_b10_cli_details(tmp_path, capsys):
    from report_agent.mcp_server import list_reports

    out_stale = tmp_path / "out_stale"
    # 1. Run --format both -> both report.docx and report.pptx exist
    c_both = cli.main(
        ["--site", "thanhnien", "--latest", "--no-llm", "--format", "both", "--out-dir", str(out_stale)]
    )
    assert c_both == 0
    run_dir = out_stale / "thanhnien_20261102_20261115"
    assert (run_dir / "report.docx").exists()
    assert (run_dir / "report.pptx").exists()

    # Check qa_summary recorded in run_manifest.json
    manifest = json.loads((run_dir / "audit" / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["qa_summary"]["sections_total"] > 0
    assert manifest["qa_summary"]["sections_failed"] == 0

    # 2. Re-run --format docx on same out_dir -> stale report.pptx must be removed
    c_docx = cli.main(
        ["--site", "thanhnien", "--latest", "--no-llm", "--format", "docx", "--out-dir", str(out_stale)]
    )
    assert c_docx == 0
    assert (run_dir / "report.docx").exists()
    assert not (run_dir / "report.pptx").exists()
    rep = list_reports(out_dir=str(out_stale))
    assert rep["reports"][0]["has_docx"] is True
    assert rep["reports"][0]["has_pptx"] is False

    # 3. Re-run --format pptx -> stale report.docx must be removed
    c_pptx = cli.main(
        ["--site", "thanhnien", "--latest", "--no-llm", "--format", "pptx", "--out-dir", str(out_stale)]
    )
    assert c_pptx == 0
    assert (run_dir / "report.pptx").exists()
    assert not (run_dir / "report.docx").exists()

    # 4. B10: CLI prints DataQualityError details JSON to stderr
    raw_web = pd.read_excel(GOLDEN_WEB, engine="openpyxl")
    raw_box = pd.read_excel(GOLDEN_BOX, engine="openpyxl")
    raw_web.loc[0, "Pageview"] = -100
    bad_dir = tmp_path / "bad_data"
    bad_dir.mkdir()
    raw_web.to_excel(bad_dir / "website_bad.xlsx", index=False, sheet_name="Query result")
    raw_box.to_excel(bad_dir / "box_bad.xlsx", index=False, sheet_name="Query result")
    capsys.readouterr()
    c_err = cli.main(
        ["--site", "thanhnien", "--data-dir", str(bad_dir), "--latest", "--no-llm", "--out-dir", str(tmp_path / "bad_out")]
    )
    err_txt = capsys.readouterr().err
    assert c_err != 0
    assert "Chi tiết [Gate #4:NEGATIVE_WEB_VALUE]" in err_txt
