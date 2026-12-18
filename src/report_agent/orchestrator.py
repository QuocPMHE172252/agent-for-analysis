"""End-to-end pipeline orchestrator connecting Data Gate, Analytics, Charts, Narrative/QA, Audit & Slides."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import os
from pathlib import Path
import sys
from typing import Any, Callable, Literal, Optional, Sequence, Union

from report_agent.agents.analyst import NarrativeAnalyst, NarrativeGenerationResult
from report_agent.analytics.engine import run_analytics
from report_agent.charts.generator import ChartGenerationResult, generate_all_charts
from report_agent.data.base import LoadedDataset
from report_agent.data.local_provider import LocalDataProvider, load_site_config, load_slide_spec
from report_agent.llm.client import GeminiClient
from report_agent.render.audit_exporter import AuditExportResult, export_audit_bundle
from report_agent.render.claim_renderer import DEFAULT_EMPTY_PERIOD_NOTES, load_period_notes
from report_agent.render.docx_builder import build_docx_report
from report_agent.render.slide_builder import build_presentation
from report_agent.render.template_generator import ensure_template
from report_agent.schemas import DeckSpec, MetricsBundle, SiteConfig

ROOT_DIR = Path(__file__).resolve().parents[2]


@dataclass
class PipelineOptions:
    """Configuration flags for a single pipeline execution."""

    site_id: str = "thanhnien"
    data_dir: Optional[Union[str, Path]] = None
    web_files: Optional[Sequence[Union[str, Path]]] = None
    box_files: Optional[Sequence[Union[str, Path]]] = None
    date_from: Optional[Union[str, date]] = None
    date_to: Optional[Union[str, date]] = None
    latest: bool = False
    charts_only: bool = False
    no_llm: bool = False
    skip_slides: bool = False
    output_format: Literal["both", "docx", "pptx"] = "both"
    verify_strict: bool = False
    legacy_notebook_compat: bool = False
    dataset_tag: Literal["REAL", "SYNTHETIC"] = "REAL"
    out_dir: Union[str, Path] = "out"
    period_notes_path: Optional[Union[str, Path]] = None
    knowledge_dir: Optional[Union[str, Path]] = None
    template_path: Optional[Union[str, Path]] = None
    llm_model: Optional[str] = None
    llm_timeout_sec: Optional[float] = None
    llm_delay_sec: Optional[float] = None
    llm_thinking_budget: Optional[int] = None


@dataclass
class PipelineResult:
    """Artifacts and structured state returned by run_pipeline."""

    run_dir: Path
    dataset: LoadedDataset
    bundle: MetricsBundle
    site_config: SiteConfig
    deck_spec: DeckSpec
    charts_result: ChartGenerationResult
    narrative_result: Optional[NarrativeGenerationResult] = None
    audit_result: Optional[AuditExportResult] = None
    pptx_path: Optional[Path] = None
    docx_path: Optional[Path] = None
    legacy_compat_rows: list[dict[str, Any]] = field(default_factory=list)
    legacy_alg_rows: list[dict[str, Any]] = field(default_factory=list)


def _build_legacy_compat_rows(bundle: MetricsBundle) -> list[dict[str, Any]]:
    """Build 1:1 notebook-compatible Exit/Depth (.mean()) & legacy ALG comparison rows for audit/rehearsal."""
    rows: list[dict[str, Any]] = []
    for r in bundle.kpi_rows:
        rows.append(
            {
                "device": r.device,
                "box_id": r.box_id,
                "display_name": r.display_name,
                "exit_view_pct_weighted": r.exit_view_pct,
                "exit_view_pct_legacy": r.exit_view_pct_legacy,
                "click_depth_weighted": r.click_depth,
                "click_depth_legacy": r.click_depth_legacy,
            }
        )
    return rows


def _build_legacy_alg_rows(bundle: MetricsBundle) -> list[dict[str, Any]]:
    """Build 1:1 notebook-compatible ALG vs non-ALG (_per legacy vs clean) comparison rows."""
    rows: list[dict[str, Any]] = []
    for r in bundle.alg_comparison:
        rows.append(
            {
                "device": r.device,
                "group_key": r.group_key,
                "group_label": r.group_label,
                "click_wow_pct_clean": r.click_wow_pct,
                "click_wow_pct_legacy": r.click_wow_pct_legacy,
                "ctp_wow_pct_clean": r.ctp_wow_pct,
                "ctp_wow_pct_legacy": r.ctp_wow_pct_legacy,
            }
        )
    return rows


def run_pipeline(
    options: PipelineOptions,
    *,
    llm_client: Optional[GeminiClient] = None,
    slide_builder_hook: Optional[Callable[..., Path]] = None,
    docx_builder_hook: Optional[Callable[..., Path]] = None,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> PipelineResult:
    """Execute the complete reporting pipeline up to enabled output stages."""
    knowledge_dir = Path(options.knowledge_dir) if options.knowledge_dir else (ROOT_DIR / "knowledge")
    site_yaml = knowledge_dir / "sites" / f"{options.site_id}.yaml"
    slide_spec_yaml = knowledge_dir / "slide_spec.yaml"
    metric_dict_yaml = knowledge_dir / "metric_dictionary.yaml"

    site_config = load_site_config(site_yaml)
    deck_spec = load_slide_spec(slide_spec_yaml)

    if options.period_notes_path is not None:
        period_notes = load_period_notes(Path(options.period_notes_path))
    else:
        default_notes_path = ROOT_DIR / "context" / "period_notes.md"
        if default_notes_path.exists() and load_period_notes(default_notes_path) != DEFAULT_EMPTY_PERIOD_NOTES:
            print(
                "Cảnh báo: Bỏ qua file mặc định context/period_notes.md (đang có nội dung); "
                "truyền --period-notes nếu muốn đưa ghi chú này vào báo cáo.",
                file=sys.stderr,
            )
        period_notes = DEFAULT_EMPTY_PERIOD_NOTES

    if options.web_files or options.box_files:
        if not (options.web_files and options.box_files):
            raise ValueError("Khi truyền file trực tiếp cần truyền đủ cả web_files và box_files.")
        provider = LocalDataProvider(site_config, web_files=options.web_files, box_files=options.box_files)
    else:
        data_dir = Path(options.data_dir) if options.data_dir else (ROOT_DIR / "data" / "golden")
        provider = LocalDataProvider(site_config, data_dir=data_dir)

    dataset = provider.load(
        date_from=options.date_from,
        date_to=options.date_to,
        latest=options.latest,
        verify_strict=options.verify_strict,
    )
    bundle = run_analytics(dataset, site_config)

    out_base = Path(options.out_dir)
    if not out_base.is_absolute():
        out_base = ROOT_DIR / out_base
    run_dir = out_base / f"{options.site_id}_{dataset.period.labels.slug}"
    charts_dir = run_dir / "charts"
    charts_result = generate_all_charts(dataset, bundle, site_config, charts_dir)

    legacy_compat_rows = _build_legacy_compat_rows(bundle) if options.legacy_notebook_compat else []
    legacy_alg_rows = _build_legacy_alg_rows(bundle) if options.legacy_notebook_compat else []

    if options.charts_only:
        return PipelineResult(
            run_dir=run_dir,
            dataset=dataset,
            bundle=bundle,
            site_config=site_config,
            deck_spec=deck_spec,
            charts_result=charts_result,
            legacy_compat_rows=legacy_compat_rows,
            legacy_alg_rows=legacy_alg_rows,
        )

    # Narrative stage (Gemini + QA retry<=2 + Fallback, or direct Fallback with --no-llm)
    active_llm: Optional[GeminiClient] = None
    if not options.no_llm:
        if llm_client is not None:
            active_llm = llm_client
        else:
            llm_kwargs: dict[str, Any] = {"temperature": 0.0}
            if options.llm_model is not None:
                llm_kwargs["model_id"] = options.llm_model
            if options.llm_timeout_sec is not None:
                llm_kwargs["timeout_sec"] = options.llm_timeout_sec
            if options.llm_thinking_budget is not None:
                llm_kwargs["thinking_budget"] = options.llm_thinking_budget
            active_llm = GeminiClient(**llm_kwargs)

    if options.llm_delay_sec is not None:
        request_delay = max(0.0, float(options.llm_delay_sec))
    elif llm_client is not None or (active_llm is not None and getattr(active_llm, "is_mock", False)):
        request_delay = 0.0
    else:
        raw_delay = os.getenv("GEMINI_REQUEST_DELAY_SEC", "1.0").strip()
        try:
            request_delay = max(0.0, float(raw_delay)) if raw_delay else 1.0
        except ValueError:
            request_delay = 1.0

    audit_dir = run_dir / "audit"
    manifest_summary = {
        "quality_warning_count": len([i for i in dataset.quality_report.issues if i.severity == "WARN"]),
        "audit_dir": str(audit_dir),
    }

    analyst = NarrativeAnalyst(llm_client=active_llm, max_retries=2, request_delay_sec=request_delay)
    narrative_result = analyst.generate_deck(
        bundle,
        site_config,
        deck_spec,
        use_llm=(not options.no_llm),
        period_notes=period_notes,
        manifest_summary=manifest_summary,
        progress_callback=progress_callback,
    )

    failed_sections = [
        {
            "section": f"{sid}.{sec}",
            "issues": [iss.model_dump(mode="python") for iss in qa_res.issues],
        }
        for (sid, sec), qa_res in sorted(narrative_result.qa_results.items())
        if not qa_res.passed
    ]
    qa_summary = {
        "sections_total": len(narrative_result.qa_results),
        "sections_passed": len(narrative_result.qa_results) - len(failed_sections),
        "sections_failed": len(failed_sections),
        "failed_sections": failed_sections,
    }

    audit_result = export_audit_bundle(
        dataset=dataset,
        bundle=bundle,
        site_config=site_config,
        audit_dir=audit_dir,
        narrative_source=narrative_result.narrative_source,  # type: ignore[arg-type]
        model_id=narrative_result.model_id,
        llm_traces=narrative_result.llm_traces,
        dataset_tag=options.dataset_tag,
        config_paths={
            "site_yaml": site_yaml,
            "slide_spec_yaml": slide_spec_yaml,
            "metric_dictionary_yaml": metric_dict_yaml,
        },
        llm_sections_succeeded=narrative_result.llm_sections_succeeded,
        llm_sections_total=narrative_result.llm_sections_total,
        fallback_sections=narrative_result.fallback_sections,
        token_usage=narrative_result.token_usage,
        qa_summary=qa_summary,
    )

    if options.skip_slides or options.output_format == "pptx":
        (run_dir / "report.docx").unlink(missing_ok=True)
    if options.skip_slides or options.output_format == "docx":
        (run_dir / "report.pptx").unlink(missing_ok=True)

    pptx_path: Optional[Path] = None
    docx_path: Optional[Path] = None
    if not options.skip_slides:
        if options.output_format in {"both", "pptx"}:
            if slide_builder_hook is not None:
                pptx_path = slide_builder_hook(
                    dataset=dataset,
                    bundle=bundle,
                    site_config=site_config,
                    deck_spec=deck_spec,
                    charts_result=charts_result,
                    narrative_result=narrative_result,
                    audit_result=audit_result,
                    output_path=run_dir / "report.pptx",
                )
            else:
                tpl_path = (
                    Path(options.template_path)
                    if options.template_path is not None
                    else (ROOT_DIR / "templates" / "template.pptx")
                )
                ensure_template(
                    deck_spec=deck_spec,
                    slide_spec_path=slide_spec_yaml,
                    output_path=tpl_path,
                )
                pptx_path = build_presentation(
                    dataset=dataset,
                    bundle=bundle,
                    site_config=site_config,
                    deck_spec=deck_spec,
                    charts_result=charts_result,
                    narrative_result=narrative_result,
                    audit_result=audit_result,
                    template_path=tpl_path,
                    output_path=run_dir / "report.pptx",
                )

        if options.output_format in {"both", "docx"}:
            if docx_builder_hook is not None:
                docx_path = docx_builder_hook(
                    dataset=dataset,
                    bundle=bundle,
                    site_config=site_config,
                    deck_spec=deck_spec,
                    charts_result=charts_result,
                    narrative_result=narrative_result,
                    audit_result=audit_result,
                    output_path=run_dir / "report.docx",
                )
            else:
                docx_path = build_docx_report(
                    dataset=dataset,
                    bundle=bundle,
                    site_config=site_config,
                    deck_spec=deck_spec,
                    charts_result=charts_result,
                    narrative_result=narrative_result,
                    audit_result=audit_result,
                    output_path=run_dir / "report.docx",
                )

    return PipelineResult(
        run_dir=run_dir,
        dataset=dataset,
        bundle=bundle,
        site_config=site_config,
        deck_spec=deck_spec,
        charts_result=charts_result,
        narrative_result=narrative_result,
        audit_result=audit_result,
        pptx_path=pptx_path,
        docx_path=docx_path,
        legacy_compat_rows=legacy_compat_rows,
        legacy_alg_rows=legacy_alg_rows,
    )
