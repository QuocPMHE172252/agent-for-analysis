"""MCP Server wrapper exposing report-agent pipeline tools, resources, and prompts."""

import argparse
import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Sequence, TypeVar

import matplotlib

matplotlib.use("Agg")

from dotenv import load_dotenv
from mcp.server.fastmcp import Context, FastMCP

ROOT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(ROOT_DIR / ".env", override=False)

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="[%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

from report_agent.data.local_provider import (
    DataQualityError,
    LocalDataProvider,
    inspect_raw_export_files,
    load_site_config,
)
from report_agent.llm.client import GeminiClient, LlmClientError, MissingApiKeyError
from report_agent.memo import lint_executive, verify_numbers
from report_agent.orchestrator import PipelineOptions, PipelineResult, run_pipeline
from report_agent.period import PeriodValidationError, resolve_period
from report_agent.render.memo_docx import render_memo_docx
from report_agent.store.repository import get_coverage as store_get_coverage
from report_agent.toolkit import (
    ToolLedger,
    calc as toolkit_calc,
    compare_periods as toolkit_compare_periods,
    decompose_change as toolkit_decompose_change,
    get_schema as toolkit_get_schema,
    get_site_context as toolkit_get_site_context,
    plot_chart as toolkit_plot_chart,
    query_data as toolkit_query_data,
)

_T = TypeVar("_T")

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_API_KEY_RE = re.compile(r"AIza[0-9A-Za-z\-_]{20,}")
_STDOUT_REDIRECT_LOCK = threading.Lock()
_LEDGER_LOCK = threading.Lock()
_SESSION_LEDGER = ToolLedger(session_id="mcp-session")
_SESSION_CHART_PATHS: dict[str, Path] = {}
_IMG_EMBED_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_DEFAULT_STORE_ROOT = ROOT_DIR / "data" / "store"
_DEFAULT_LEDGER_DIR = ROOT_DIR / "out" / "mcp_sessions"
_KPI_SUMMARY_KEYS: tuple[str, ...] = (
    "device",
    "box_id",
    "display_name",
    "view_per_day",
    "view_share_pct",
    "click_per_day",
    "click_wow_pct",
    "ctr_pct",
    "ctp_pct",
    "ctp_wow_pct",
    "exit_view_pct",
    "click_depth",
    "tier",
    "verdict",
    "sub_label",
    "eligible_for_wow",
    "robust",
    "contrib_pp",
    "days_present",
)

mcp = FastMCP("thanhnien-report-agent")


def _sanitize_text(text: str) -> str:
    """Redact any configured or AIza-shaped API key from user-facing messages."""
    cleaned = str(text)
    env_key = os.getenv("GEMINI_API_KEY", "").strip()
    if len(env_key) >= 8 and env_key in cleaned:
        cleaned = cleaned.replace(env_key, "[REDACTED_API_KEY]")
    return _API_KEY_RE.sub("[REDACTED_API_KEY]", cleaned)


def _resolve_path(raw: Optional[str], default_rel: str) -> Path:
    val = raw.strip() if (raw is not None and raw.strip()) else default_rel
    p = Path(val)
    return p if p.is_absolute() else (ROOT_DIR / p)


def _resolve_file_list(files: Optional[Sequence[str]]) -> Optional[list[Path]]:
    if files is None:
        return None
    resolved: list[Path] = []
    for item in files:
        p = Path(item.strip())
        resolved.append(p if p.is_absolute() else (ROOT_DIR / p))
    return resolved


def _validate_site_id(site_id: str) -> Path:
    clean = site_id.strip()
    if not _SITE_ID_RE.match(clean):
        raise ValueError(
            f"site_id không hợp lệ '{site_id}'. Phải bắt đầu bằng chữ thường/số và chỉ chứa chữ thường, số, '-' và '_'."
        )
    site_yaml = ROOT_DIR / "knowledge" / "sites" / f"{clean}.yaml"
    if not site_yaml.exists():
        raise FileNotFoundError(f"Không tìm thấy cấu hình site '{site_yaml}'.")
    return site_yaml


def _validate_run_id(run_id: str) -> str:
    clean = run_id.strip()
    if not _RUN_ID_RE.match(clean):
        raise ValueError(
            f"run_id không hợp lệ '{run_id}'. Chỉ chấp nhận chữ cái, số, '-' và '_'."
        )
    return clean


def _error_payload(
    exc: Exception,
    *,
    details: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    err_details: dict[str, Any] = dict(details or {})
    if isinstance(exc, DataQualityError):
        err_details.setdefault("issues", [i.model_dump(mode="json") for i in exc.report.issues])
    elif isinstance(exc, PeriodValidationError):
        err_details.setdefault("code", exc.code)
        err_details.setdefault("missing_dates", exc.missing_dates)
    return {
        "status": "error",
        "error_type": type(exc).__name__,
        "message": _sanitize_text(str(exc)),
        "details": err_details,
    }


def _run_with_stderr_stdout(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Protect MCP JSON-RPC stdout by redirecting any library print() calls to stderr under a lock."""
    with _STDOUT_REDIRECT_LOCK:
        with contextlib.redirect_stdout(sys.stderr):
            return fn(*args, **kwargs)


async def _ctx_info(ctx: Optional[Context], message: str) -> None:
    if ctx is None:
        return
    try:
        await ctx.info(message)
    except Exception:
        pass


def _scan_runs(out_base: Path) -> list[dict[str, Any]]:
    if not out_base.exists() or not out_base.is_dir():
        return []
    runs: list[dict[str, Any]] = []
    for entry in out_base.iterdir():
        if not entry.is_dir():
            continue
        manifest_path = entry / "audit" / "run_manifest.json"
        if not manifest_path.exists():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        period = manifest.get("period") or {}
        labels = period.get("labels") or {}
        docx_file = entry / "report.docx"
        pptx_file = entry / "report.pptx"
        charts_dir = entry / "charts"
        audit_dir = entry / "audit"
        runs.append(
            {
                "run_id": entry.name,
                "site_id": manifest.get("site_id"),
                "dataset_tag": manifest.get("dataset_tag"),
                "period_label": labels.get("full_label"),
                "period_slug": labels.get("slug"),
                "narrative_source": manifest.get("narrative_source"),
                "model_id": manifest.get("model_id"),
                "llm_sections_succeeded": manifest.get("llm_sections_succeeded", 0),
                "llm_sections_total": manifest.get("llm_sections_total", 0),
                "fallback_sections": manifest.get("fallback_sections", []),
                "token_usage": manifest.get("token_usage", {}),
                "run_timestamp_iso": manifest.get("run_timestamp_iso", ""),
                "run_dir": str(entry),
                "docx_path": str(docx_file) if docx_file.exists() else None,
                "pptx_path": str(pptx_file) if pptx_file.exists() else None,
                "charts_dir": str(charts_dir) if charts_dir.exists() else None,
                "audit_dir": str(audit_dir),
                "manifest_path": str(manifest_path),
                "has_docx": docx_file.exists(),
                "has_pptx": pptx_file.exists(),
            }
        )
    runs.sort(key=lambda item: str(item.get("run_timestamp_iso") or ""), reverse=True)
    return runs


def _build_executive_highlights(result: PipelineResult) -> dict[str, Any]:
    bundle = result.bundle
    facts_map = {f.fact_id: f for f in bundle.facts}

    top_findings_src = bundle.top_findings or bundle.findings
    top_findings: list[dict[str, Any]] = []
    for fn in top_findings_src[:5]:
        top_findings.append(
            {
                "finding_id": fn.finding_id,
                "finding_type": fn.finding_type,
                "category": fn.category,
                "device": fn.device,
                "box_id": fn.box_id,
                "salience": round(float(fn.salience), 4),
                "robust": fn.robust,
                "lever_id": fn.lever_id,
                "fact_values": {
                    fid: facts_map[fid].formatted
                    for fid in fn.fact_ids
                    if fid in facts_map
                },
            }
        )

    exec_summary_bullets: dict[str, list[str]] = {}
    if result.narrative_result is not None:
        for sec in ("tier_good", "tier_neutral", "tier_weak", "rec_priority_1", "rec_priority_2"):
            rendered = result.narrative_result.rendered_drafts.get(("executive_summary", sec))
            if rendered is not None and rendered.bullets:
                exec_summary_bullets[sec] = list(rendered.bullets)

    return {
        "baseline_state": dict(bundle.baseline_state),
        "traffic_wow_pct": {row.device: row.pv_wow_pct for row in bundle.traffic_summary},
        "detail_click_wow_pct": {row.device: row.click_wow_pct for row in bundle.detail_overview},
        "detail_ctr_full_pct": {row.device: row.ctr_full_pct for row in bundle.detail_overview},
        "top_findings": top_findings,
        "executive_summary_bullets": exec_summary_bullets,
    }


@mcp.tool()
def list_sites(out_dir: str = "out") -> dict[str, Any]:
    """Liệt kê các site đã cấu hình trong knowledge/sites/*.yaml và 5 lần chạy gần nhất."""

    def _impl() -> dict[str, Any]:
        sites_dir = ROOT_DIR / "knowledge" / "sites"
        sites: list[dict[str, Any]] = []
        if sites_dir.exists():
            for yaml_path in sorted(sites_dir.glob("*.yaml")):
                if yaml_path.stem.startswith("_"):
                    continue
                try:
                    cfg = load_site_config(yaml_path)
                except Exception as exc:
                    logger.warning("Không thể đọc cấu hình site %s: %s", yaml_path.name, exc)
                    continue
                sites.append(
                    {
                        "site_id": cfg.metadata.site_id,
                        "site_display_name": cfg.metadata.site_display_name,
                        "layout_version": cfg.metadata.layout_version,
                        "ui_pc_status": cfg.ui_layout.pc.status,
                        "ui_mob_status": cfg.ui_layout.mob.status,
                        "config_path": str(yaml_path),
                    }
                )
        out_base = _resolve_path(out_dir, "out")
        return {
            "status": "ok",
            "sites": sites,
            "recent_runs": _scan_runs(out_base)[:5],
        }

    return _run_with_stderr_stdout(_impl)


@mcp.tool()
async def check_api_health(
    model: Optional[str] = None,
    timeout_sec: Optional[float] = None,
    ctx: Optional[Context] = None,
) -> dict[str, Any]:
    """Kiểm tra Gemini API key và model sẵn sàng (không tốn token sinh báo cáo)."""
    await _ctx_info(ctx, "Đang kiểm tra kết nối Gemini API...")

    def _run_check() -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if model is not None and model.strip():
            kwargs["model_id"] = model.strip()
        if timeout_sec is not None:
            kwargs["timeout_sec"] = float(timeout_sec)
        client = GeminiClient(**kwargs)
        return client.health_check()

    try:
        health = await asyncio.to_thread(_run_with_stderr_stdout, _run_check)
        return {"status": "ok", **health}
    except (MissingApiKeyError, LlmClientError, ValueError) as exc:
        payload = _error_payload(exc)
        payload["ok"] = False
        return payload


@mcp.tool()
async def inspect_raw_boxes(
    data_dir: Optional[str] = None,
    web_files: Optional[list[str]] = None,
    box_files: Optional[list[str]] = None,
    ctx: Optional[Context] = None,
) -> dict[str, Any]:
    """Khảo sát nhanh file Website & Box Rec thô (Domain, Type, ngày, prefix & danh sách box) để hỗ trợ onboarding site mới."""
    await _ctx_info(ctx, "Đang khảo sát dữ liệu thô (Domain, Type, ngày phủ, danh sách Box Name)...")

    def _inspect_raw() -> dict[str, Any]:
        if web_files is not None or box_files is not None:
            resolved_web = _resolve_file_list(web_files) if web_files is not None else None
            resolved_box = _resolve_file_list(box_files) if box_files is not None else None
            info = inspect_raw_export_files(web_files=resolved_web, box_files=resolved_box)
        else:
            default_data = os.getenv("DATA_DIR", "data/golden")
            resolved_dir = _resolve_path(data_dir, default_data)
            info = inspect_raw_export_files(data_dir=resolved_dir)
        return {"status": "ok", **info}

    try:
        return await asyncio.to_thread(_run_with_stderr_stdout, _inspect_raw)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
async def inspect_data_coverage(
    site_id: str = "thanhnien",
    data_dir: Optional[str] = None,
    web_files: Optional[list[str]] = None,
    box_files: Optional[list[str]] = None,
    ctx: Optional[Context] = None,
) -> dict[str, Any]:
    """Kiểm tra vùng phủ ngày theo cột Date và khả năng chọn kỳ 14 ngày T2–CN mới nhất."""
    await _ctx_info(ctx, f"Đang kiểm tra vùng phủ dữ liệu cho site '{site_id}'...")

    def _inspect() -> dict[str, Any]:
        site_yaml = _validate_site_id(site_id)
        site_cfg = load_site_config(site_yaml)

        if web_files is not None or box_files is not None:
            if not (web_files and box_files):
                raise ValueError("Khi truyền file trực tiếp cần truyền đủ cả web_files và box_files.")
            provider = LocalDataProvider(
                site_cfg,
                web_files=_resolve_file_list(web_files),
                box_files=_resolve_file_list(box_files),
            )
            source_desc: dict[str, Any] = {
                "web_files": [str(p) for p in provider.web_paths],
                "box_files": [str(p) for p in provider.box_paths],
            }
        else:
            default_data = os.getenv("DATA_DIR", "data/golden")
            resolved_dir = _resolve_path(data_dir, default_data)
            provider = LocalDataProvider(site_cfg, data_dir=resolved_dir)
            source_desc = {
                "data_dir": str(resolved_dir),
                "web_files": [str(p) for p in provider.web_paths],
                "box_files": [str(p) for p in provider.box_paths],
            }

        cov = provider.get_date_coverage()
        suggested_latest: Optional[dict[str, str]] = None
        period_issue: Optional[dict[str, Any]] = None
        try:
            win = resolve_period(cov.common_dates, cov.common_dates, latest=True)
            suggested_latest = {
                "start_date": win.start_date.isoformat(),
                "end_date": win.end_date.isoformat(),
                "full_label": win.labels.full_label,
                "slug": win.labels.slug,
                "w1_label": win.labels.w1_label,
                "w2_label": win.labels.w2_label,
            }
        except PeriodValidationError as exc:
            period_issue = {
                "code": exc.code,
                "message": str(exc),
                "missing_dates": exc.missing_dates,
            }

        return {
            "status": "ok",
            "site_id": site_cfg.metadata.site_id,
            "source": source_desc,
            "web_min": cov.web_min.isoformat(),
            "web_max": cov.web_max.isoformat(),
            "box_min": cov.box_min.isoformat(),
            "box_max": cov.box_max.isoformat(),
            "common_days_count": len(cov.common_dates),
            "suggested_latest_period": suggested_latest,
            "period_issue": period_issue,
        }

    try:
        return await asyncio.to_thread(_run_with_stderr_stdout, _inspect)
    except (PeriodValidationError, DataQualityError, FileNotFoundError, ValueError) as exc:
        payload = _error_payload(exc)
        payload["period_issue"] = {
            "code": getattr(exc, "code", type(exc).__name__),
            "message": payload["message"],
        }
        return payload


@mcp.tool()
async def generate_report(
    site_id: str = "thanhnien",
    data_dir: Optional[str] = None,
    web_files: Optional[list[str]] = None,
    box_files: Optional[list[str]] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    latest: Optional[bool] = None,
    output_format: Literal["both", "docx", "pptx"] = "both",
    use_llm: bool = False,
    verify_strict: bool = False,
    charts_only: bool = False,
    skip_doc: bool = False,
    period_notes: Optional[str] = None,
    model: Optional[str] = None,
    llm_delay_sec: Optional[float] = None,
    out_dir: str = "out",
    ctx: Optional[Context] = None,
) -> dict[str, Any]:
    """Chạy trọn quy trình phân tích, xuất Word/PowerPoint, 5 biểu đồ PNG và audit trail."""
    await _ctx_info(
        ctx,
        f"Bắt đầu chạy báo cáo cho site '{site_id}' (output_format={output_format}, use_llm={use_llm})...",
    )
    temp_notes_path: Optional[Path] = None
    loop = asyncio.get_running_loop()

    def _progress_cb(current: int, total: int, message: str) -> None:
        if ctx is None:
            return

        async def _emit() -> None:
            try:
                await ctx.report_progress(float(current), float(total), message)
            except TypeError:
                try:
                    await ctx.report_progress(float(current), float(total))
                except Exception:
                    pass
            except Exception:
                pass

        try:
            asyncio.run_coroutine_threadsafe(_emit(), loop)
        except Exception:
            pass

    def _execute() -> PipelineResult:
        nonlocal temp_notes_path
        _validate_site_id(site_id)

        if output_format not in {"both", "docx", "pptx"}:
            raise ValueError(
                f"output_format không hợp lệ '{output_format}'. Chỉ hỗ trợ: both, docx, pptx."
            )

        effective_latest = (date_from is None and date_to is None) if latest is None else bool(latest)
        if web_files is not None or box_files is not None:
            if not (web_files and box_files):
                raise ValueError("Khi truyền file trực tiếp cần truyền đủ cả web_files và box_files.")
            resolved_data_dir = None
            resolved_web = _resolve_file_list(web_files)
            resolved_box = _resolve_file_list(box_files)
        else:
            resolved_data_dir = _resolve_path(data_dir, os.getenv("DATA_DIR", "data/golden"))
            resolved_web = None
            resolved_box = None

        resolved_out = _resolve_path(out_dir, "out")

        if period_notes is not None and period_notes.strip():
            with tempfile.NamedTemporaryFile(
                mode="w",
                suffix=".md",
                prefix="mcp_period_notes_",
                encoding="utf-8",
                delete=False,
            ) as tmp:
                tmp.write(period_notes.strip() + "\n")
                temp_notes_path = Path(tmp.name)

        options = PipelineOptions(
            site_id=site_id.strip(),
            data_dir=resolved_data_dir,
            web_files=resolved_web,
            box_files=resolved_box,
            date_from=date_from,
            date_to=date_to,
            latest=effective_latest,
            charts_only=charts_only,
            no_llm=(not use_llm),
            skip_slides=skip_doc,
            output_format=output_format,
            verify_strict=verify_strict,
            out_dir=resolved_out,
            period_notes_path=temp_notes_path,
            llm_model=(model.strip() if (model is not None and model.strip()) else None),
            llm_delay_sec=llm_delay_sec,
        )
        return run_pipeline(options, progress_callback=_progress_cb)

    try:
        result = await asyncio.to_thread(_run_with_stderr_stdout, _execute)
        await _ctx_info(ctx, f"Hoàn tất chạy báo cáo tại: {result.run_dir}")
    except (
        PeriodValidationError,
        DataQualityError,
        MissingApiKeyError,
        LlmClientError,
        FileNotFoundError,
        ValueError,
    ) as exc:
        return _error_payload(exc)
    finally:
        if temp_notes_path is not None:
            try:
                temp_notes_path.unlink(missing_ok=True)
            except OSError:
                pass

    period = result.dataset.period
    chart_files = {
        cid: str(art.path)
        for cid, art in result.charts_result.artifacts.items()
    }
    artifacts: dict[str, Any] = {
        "run_dir": str(result.run_dir),
        "docx_path": str(result.docx_path) if result.docx_path is not None else None,
        "pptx_path": str(result.pptx_path) if result.pptx_path is not None else None,
        "charts_dir": str(result.charts_result.output_dir),
        "chart_files": chart_files,
        "audit_dir": str(result.audit_result.audit_dir) if result.audit_result is not None else None,
        "manifest_path": (
            str(result.audit_result.json_files.get("run_manifest.json"))
            if result.audit_result is not None
            else None
        ),
    }

    narrative: dict[str, Any]
    qa_warning_msg: Optional[str] = None
    if result.audit_result is not None:
        m = result.audit_result.manifest
        qa_sum = dict(m.qa_summary)
        narrative = {
            "narrative_source": m.narrative_source,
            "model_id": m.model_id,
            "llm_sections_succeeded": m.llm_sections_succeeded,
            "llm_sections_total": m.llm_sections_total,
            "fallback_sections": list(m.fallback_sections),
            "token_usage": dict(m.token_usage),
            "qa_summary": qa_sum,
        }
        if qa_sum.get("sections_failed", 0) > 0:
            fail_names = [item.get("section", "?") for item in qa_sum.get("failed_sections", [])]
            qa_warning_msg = (
                f"Cảnh báo QA: {qa_sum['sections_failed']}/{qa_sum.get('sections_total', 0)} "
                f"mục chưa đạt QA: {', '.join(fail_names)}"
            )
    else:
        narrative = {
            "narrative_source": "charts_only",
            "model_id": None,
            "llm_sections_succeeded": 0,
            "llm_sections_total": 0,
            "fallback_sections": [],
            "token_usage": {},
            "qa_summary": {},
        }

    warnings = [
        {
            "gate": issue.gate,
            "code": issue.code,
            "message": issue.message,
        }
        for issue in result.dataset.quality_report.issues
        if issue.severity == "WARN"
    ]

    payload: dict[str, Any] = {
        "status": "ok",
        "run_id": result.run_dir.name,
        "site_id": result.site_config.metadata.site_id,
        "period": {
            "start_date": period.start_date.isoformat(),
            "end_date": period.end_date.isoformat(),
            "full_label": period.labels.full_label,
            "slug": period.labels.slug,
            "w1_label": period.labels.w1_label,
            "w2_label": period.labels.w2_label,
        },
        "artifacts": artifacts,
        "narrative": narrative,
        "quality_warnings": warnings,
        "executive_highlights": _build_executive_highlights(result),
    }
    if qa_warning_msg:
        payload["qa_warning"] = qa_warning_msg
    return payload


@mcp.tool()
def list_reports(out_dir: str = "out") -> dict[str, Any]:
    """Liệt kê tất cả các kỳ báo cáo đã chạy trong thư mục out/ (mới nhất lên đầu)."""

    def _impl() -> dict[str, Any]:
        out_base = _resolve_path(out_dir, "out")
        runs = _scan_runs(out_base)
        return {
            "status": "ok",
            "out_dir": str(out_base),
            "count": len(runs),
            "reports": runs,
        }

    return _run_with_stderr_stdout(_impl)


@mcp.tool()
def query_report_facts(
    run_id: Optional[str] = None,
    device: Optional[Literal["pc", "mob"]] = None,
    box_id: Optional[str] = None,
    entity: Optional[str] = None,
    keyword: Optional[str] = None,
    include_findings: bool = True,
    include_kpi_rows: bool = True,
    limit: int = 15,
    out_dir: str = "out",
) -> dict[str, Any]:
    """Tra cứu trực tiếp facts.json, findings.json và bảng KPI từ một lần chạy để trả lời không ảo giác."""

    def _impl() -> dict[str, Any]:
        try:
            out_base = _resolve_path(out_dir, "out")
            if run_id is not None and run_id.strip():
                clean_run_id = _validate_run_id(run_id)
                run_dir = out_base / clean_run_id
            else:
                runs = _scan_runs(out_base)
                if not runs:
                    raise FileNotFoundError(
                        f"Chưa tìm thấy kỳ báo cáo nào trong '{out_base}'. Hãy chạy generate_report trước."
                    )
                clean_run_id = str(runs[0]["run_id"])
                run_dir = Path(str(runs[0]["run_dir"]))

            audit_dir = run_dir / "audit"
            manifest_path = audit_dir / "run_manifest.json"
            facts_path = audit_dir / "facts.json"
            if not manifest_path.exists() or not facts_path.exists():
                raise FileNotFoundError(
                    f"Không tìm thấy dữ liệu audit tại '{audit_dir}' cho run_id='{clean_run_id}'."
                )

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            facts_raw: list[dict[str, Any]] = json.loads(facts_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError) as exc:
            return _error_payload(exc)

        kw_lower = keyword.strip().lower() if (keyword is not None and keyword.strip()) else None
        dev_filter = device.strip().lower() if (device is not None and device.strip()) else None
        box_filter = box_id.strip().lower() if (box_id is not None and box_id.strip()) else None
        ent_filter = entity.strip().lower() if (entity is not None and entity.strip()) else None
        capped_limit = max(1, min(int(limit), 200))

        matching_facts: list[dict[str, Any]] = []
        for fact in facts_raw:
            if dev_filter and str(fact.get("device") or "").lower() != dev_filter:
                continue
            if box_filter and str(fact.get("box_id") or "").lower() != box_filter:
                continue
            if ent_filter and str(fact.get("entity") or "").lower() != ent_filter:
                continue
            if kw_lower:
                haystack = " ".join(
                    [
                        str(fact.get("fact_id") or ""),
                        str(fact.get("metric") or ""),
                        str(fact.get("box_id") or ""),
                        str(fact.get("formatted") or ""),
                        json.dumps(fact.get("metadata") or {}, ensure_ascii=False),
                    ]
                ).lower()
                if kw_lower not in haystack:
                    continue
            matching_facts.append(fact)

        findings_out: list[dict[str, Any]] = []
        findings_path = audit_dir / "findings.json"
        if include_findings and findings_path.exists():
            findings_raw: list[dict[str, Any]] = json.loads(findings_path.read_text(encoding="utf-8"))
            for fn in findings_raw:
                if dev_filter and str(fn.get("device") or "").lower() != dev_filter:
                    continue
                if box_filter and str(fn.get("box_id") or "").lower() != box_filter:
                    continue
                if kw_lower:
                    haystack = " ".join(
                        [
                            str(fn.get("finding_id") or ""),
                            str(fn.get("finding_type") or ""),
                            str(fn.get("box_id") or ""),
                            str(fn.get("lever_id") or ""),
                            " ".join(fn.get("fact_ids") or []),
                            json.dumps(fn.get("metadata") or {}, ensure_ascii=False),
                        ]
                    ).lower()
                    if kw_lower not in haystack:
                        continue
                findings_out.append(fn)

        kpi_rows_out: list[dict[str, Any]] = []
        bundle_path = audit_dir / "metrics_bundle.json"
        if include_kpi_rows and bundle_path.exists():
            bundle_raw: dict[str, Any] = json.loads(bundle_path.read_text(encoding="utf-8"))
            for row in bundle_raw.get("kpi_rows") or []:
                if dev_filter and str(row.get("device") or "").lower() != dev_filter:
                    continue
                if box_filter and str(row.get("box_id") or "").lower() != box_filter:
                    continue
                if kw_lower:
                    haystack = " ".join(
                        [
                            str(row.get("box_id") or ""),
                            str(row.get("display_name") or ""),
                            str(row.get("tier") or ""),
                            str(row.get("verdict") or ""),
                        ]
                    ).lower()
                    if kw_lower not in haystack:
                        continue
                kpi_rows_out.append({k: row.get(k) for k in _KPI_SUMMARY_KEYS})

        quality_warnings: list[dict[str, Any]] = []
        dq_path = audit_dir / "data_quality.json"
        if dq_path.exists():
            dq_raw: dict[str, Any] = json.loads(dq_path.read_text(encoding="utf-8"))
            quality_warnings = [
                {
                    "gate": issue.get("gate"),
                    "code": issue.get("code"),
                    "message": issue.get("message"),
                }
                for issue in (dq_raw.get("issues") or [])
                if issue.get("severity") == "WARN"
            ]

        return {
            "status": "ok",
            "run_id": clean_run_id,
            "site_id": manifest.get("site_id"),
            "period": manifest.get("period"),
            "total_matching_facts": len(matching_facts),
            "facts": matching_facts[:capped_limit],
            "findings": findings_out[:capped_limit],
            "kpi_rows": kpi_rows_out[:capped_limit],
            "quality_warnings": quality_warnings,
        }

    return _run_with_stderr_stdout(_impl)


def get_session_ledger() -> ToolLedger:
    """Return the active MCP session ToolLedger instance."""
    return _SESSION_LEDGER


def reset_session_ledger(session_id: Optional[str] = None) -> ToolLedger:
    """Reset the active MCP session ToolLedger (useful for tests or starting a new memo session)."""
    global _SESSION_LEDGER
    with _LEDGER_LOCK:
        _SESSION_LEDGER = ToolLedger(session_id=session_id)
        _SESSION_CHART_PATHS.clear()
        return _SESSION_LEDGER


def _resolve_memo_run_id(
    site_id: str,
    run_id: Optional[str] = None,
    store_root: Path = _DEFAULT_STORE_ROOT,
) -> str:
    """Shared run_id resolver for plot_chart and save_memo so chart PNGs stay aligned."""
    clean_site = site_id.strip()
    if run_id is not None and run_id.strip():
        return _validate_run_id(run_id)
    cov = store_get_coverage(clean_site, store_root=store_root)
    if cov.box_min_date and cov.box_max_date:
        return (
            f"{clean_site}_memo_"
            f"{cov.box_min_date.replace('-', '')}_{cov.box_max_date.replace('-', '')}"
        )
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"{clean_site}_memo_{ts}"


def save_session_ledger(path: Optional[str] = None) -> Path:
    """Persist the active MCP session ToolLedger to tool_ledger.json."""
    with _LEDGER_LOCK:
        if path is not None and path.strip():
            dst = _resolve_path(path, f"out/mcp_sessions/{_SESSION_LEDGER.session_id}_tool_ledger.json")
        else:
            dst = _DEFAULT_LEDGER_DIR / f"{_SESSION_LEDGER.session_id}_tool_ledger.json"
        return _SESSION_LEDGER.save(dst)


def _call_toolkit_tool(
    fn: Callable[..., Any],
    *args: Any,
    validate_site: Optional[str] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run a toolkit function safely under stdout redirection and shared session ToolLedger."""

    def _impl() -> dict[str, Any]:
        if validate_site is not None:
            _validate_site_id(validate_site)
        with _LEDGER_LOCK:
            res = fn(*args, ledger=_SESSION_LEDGER, **kwargs)
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def get_schema(
    site_id: str = "thanhnien",
    reset_ledger: bool = False,
) -> dict[str, Any]:
    """Trả schema bảng box_daily/site_daily, mô tả cột, đơn vị, danh sách box_id, thiết bị, vùng phủ ngày và caveats."""

    def _impl() -> dict[str, Any]:
        _validate_site_id(site_id)
        if reset_ledger:
            reset_session_ledger(session_id="mcp-session")
        with _LEDGER_LOCK:
            res = toolkit_get_schema(
                site_id.strip(),
                ledger=_SESSION_LEDGER,
                store_root=_DEFAULT_STORE_ROOT,
            )
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def query_data(
    site_id: str = "thanhnien",
    sql: str = "",
    limit: int = 500,
) -> dict[str, Any]:
    """Chạy truy vấn SQL chỉ đọc (SELECT/WITH) qua DuckDB in-memory trên box_daily và site_daily (giới hạn 500 dòng, có sql_guard)."""
    return _call_toolkit_tool(
        toolkit_query_data,
        site_id.strip(),
        sql,
        validate_site=site_id,
        limit=limit,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def compare_periods(
    site_id: str = "thanhnien",
    a_from: str = "",
    a_to: str = "",
    b_from: str = "",
    b_to: str = "",
    metrics: Optional[list[str]] = None,
    group_by: Literal["box", "device", "site"] = "box",
    device: Optional[Literal["pc", "mob"]] = None,
    box_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """So sánh 2 khoảng ngày bất kỳ trên kho dữ liệu (delta, %, pp, eligible_for_wow, robust cho cặp 7 ngày)."""
    return _call_toolkit_tool(
        toolkit_compare_periods,
        site_id.strip(),
        a_from,
        a_to,
        b_from,
        b_to,
        validate_site=site_id,
        metrics=metrics,
        group_by=group_by,
        device=device,
        box_ids=box_ids,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def decompose_change(
    site_id: str = "thanhnien",
    a_from: str = "",
    a_to: str = "",
    b_from: str = "",
    b_to: str = "",
    device: Literal["pc", "mob"] = "mob",
) -> dict[str, Any]:
    """Phân rã biến động tổng click Detail theo từng box (contrib_pp, click/ngày, leave_one_pair_out, days_up/7)."""
    return _call_toolkit_tool(
        toolkit_decompose_change,
        site_id.strip(),
        a_from,
        a_to,
        b_from,
        b_to,
        validate_site=site_id,
        device=device,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def calc(
    expression: str,
    inputs: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Tính toán biểu thức số học phái sinh an toàn bằng AST (+, -, *, /, round, abs; cấm eval) và ghi vào ToolLedger."""
    return _call_toolkit_tool(
        toolkit_calc,
        expression,
        inputs=inputs,
    )


@mcp.tool()
def get_site_context(site_id: str = "thanhnien") -> dict[str, Any]:
    """Trả ngữ cảnh tĩnh của site (sơ đồ UI PC, cảnh báo UI Mobile unknown, vai trò box, ngưỡng tham khảo; không chứa số kỳ nào)."""
    return _call_toolkit_tool(
        toolkit_get_site_context,
        site_id.strip(),
        validate_site=site_id,
    )


@mcp.tool()
def plot_chart(
    chart_type: Literal[
        "line_trend",
        "waterfall_contrib",
        "grouped_bar",
        "horizontal_bar",
        "stacked_bar",
    ],
    title: str,
    site_id: str = "thanhnien",
    source_call_id: Optional[str] = None,
    sql: Optional[str] = None,
    x_field: Optional[str] = None,
    y_fields: Optional[list[str]] = None,
    series_field: Optional[str] = None,
    split_date: Optional[str] = None,
    highlight_x: Optional[list[str]] = None,
    top_n: Optional[int] = None,
    value_format: Literal["auto", "int", "pct", "pp", "float1", "float2"] = "auto",
    subtitle: Optional[str] = None,
    footnote: Optional[str] = None,
    run_id: Optional[str] = None,
    out_dir: str = "out",
) -> dict[str, Any]:
    """Vẽ biểu đồ khai báo Canva-ready (200 DPI, Segoe UI), kiểm tra Zero LLM Math trên tiêu đề/chú thích và ghi plotted_data vào ToolLedger."""

    def _impl() -> dict[str, Any]:
        _validate_site_id(site_id)
        clean_site = site_id.strip()
        resolved_run_id = _resolve_memo_run_id(clean_site, run_id)
        resolved_out = _resolve_path(out_dir, "out")
        with _LEDGER_LOCK:
            res = toolkit_plot_chart(
                chart_type=chart_type,
                title=title,
                site_id=clean_site,
                source_call_id=source_call_id,
                sql=sql,
                x_field=x_field,
                y_fields=y_fields,
                series_field=series_field,
                split_date=split_date,
                highlight_x=highlight_x,
                top_n=top_n,
                value_format=value_format,
                subtitle=subtitle,
                footnote=footnote,
                run_id=resolved_run_id,
                out_dir=str(resolved_out),
                ledger=_SESSION_LEDGER,
                store_root=_DEFAULT_STORE_ROOT,
            )
            if res.status == "ok" and isinstance(res.data, dict):
                raw_chart_path = res.data.get("chart_path")
                rel_path = res.data.get("relative_path")
                if raw_chart_path:
                    cpath = Path(str(raw_chart_path))
                    if rel_path:
                        _SESSION_CHART_PATHS[str(rel_path).replace("\\", "/")] = cpath
                    _SESSION_CHART_PATHS[cpath.name] = cpath
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def save_memo(
    markdown: str,
    site_id: str = "thanhnien",
    run_id: Optional[str] = None,
    export_docx: bool = True,
    out_dir: str = "out",
) -> dict[str, Any]:
    """Lưu memo.md, tool_ledger.json, chạy verify_numbers ghi memo_numbers_check.json và xuất memo.docx (nếu bật)."""

    def _impl() -> dict[str, Any]:
        _validate_site_id(site_id)
        clean_site = site_id.strip()
        if not markdown or not markdown.strip():
            raise ValueError("Nội dung markdown của memo rỗng.")

        out_base = _resolve_path(out_dir, "out")
        clean_run_id = _resolve_memo_run_id(clean_site, run_id)

        run_dir = out_base / clean_run_id
        audit_dir = run_dir / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)

        # Auto-copy referenced session chart PNGs into run_dir/charts/ so output is self-contained
        charts_dst_dir = run_dir / "charts"
        with _LEDGER_LOCK:
            chart_map = dict(_SESSION_CHART_PATHS)
        for match in _IMG_EMBED_RE.finditer(markdown):
            raw_target = match.group(1).strip()
            if raw_target.startswith("<") and ">" in raw_target:
                raw_target = raw_target[1 : raw_target.index(">")].strip()
            else:
                raw_target = re.sub(r"""\s+(?:"[^"]*"|'[^']*')\s*$""", "", raw_target).strip()
            norm_target = raw_target.replace("\\", "/")
            src_png = chart_map.get(norm_target) or chart_map.get(Path(norm_target).name)
            if src_png is not None and src_png.exists() and src_png.is_file():
                dst_png = charts_dst_dir / src_png.name
                if src_png.resolve() != dst_png.resolve():
                    charts_dst_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_png, dst_png)

        memo_md_path = run_dir / "memo.md"
        memo_md_path.write_text(markdown, encoding="utf-8")

        ledger_path = audit_dir / "tool_ledger.json"
        check_path = audit_dir / "memo_numbers_check.json"
        style_check_path = audit_dir / "memo_style_check.json"
        cfg_path = ROOT_DIR / "knowledge" / "sites" / f"{clean_site}.yaml"
        site_cfg = load_site_config(cfg_path) if cfg_path.exists() else None
        style_report = lint_executive(
            markdown,
            site_cfg=site_cfg,
            output_path=style_check_path,
        )
        with _LEDGER_LOCK:
            _SESSION_LEDGER.save(ledger_path)
            check_report = verify_numbers(
                markdown,
                _SESSION_LEDGER,
                output_path=check_path,
                strict=False,
            )

        memo_docx_path: Optional[str] = None
        if export_docx:
            docx_out = render_memo_docx(
                markdown,
                run_dir / "memo.docx",
                base_dir=run_dir,
                root_dir=ROOT_DIR,
                strip_audit_refs=True,
            )
            memo_docx_path = str(docx_out)

        needs_revision = not bool(check_report["ok"])
        needs_style_polish = not bool(style_report["ok"])
        revision_hint = (
            "Còn con số chưa khớp ToolLedger trong `verify_numbers.unmatched`. "
            "Hãy đối chiếu hoặc gọi `calc`, sửa lại các con số đó và gọi `save_memo` lại (tối đa 2 vòng)."
            if needs_revision
            else (
                "Số liệu đã khớp ToolLedger, nhưng còn cảnh báo văn phong trong `style_warnings` "
                "(hãy làm sạch trước khi gửi lãnh đạo)."
                if needs_style_polish
                else "Toàn bộ số liệu trong memo đã khớp ToolLedger và sạch cảnh báo Executive lint."
            )
        )
        return {
            "status": "ok",
            "site_id": clean_site,
            "run_id": clean_run_id,
            "memo_md_path": str(memo_md_path),
            "memo_docx_path": memo_docx_path,
            "tool_ledger_path": str(ledger_path),
            "memo_numbers_check_path": str(check_path),
            "memo_style_check_path": str(style_check_path),
            "verify_numbers": check_report,
            "style_warnings": style_report["warnings"],
            "needs_style_polish": needs_style_polish,
            "needs_revision": needs_revision,
            "revision_hint": revision_hint,
        }

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.resource("report://sites")
def resource_sites() -> str:
    """Resource JSON liệt kê các site được hỗ trợ và trạng thái UI."""
    return json.dumps(list_sites(), ensure_ascii=False, indent=2)


@mcp.resource("report://runs/{run_id}/manifest")
def resource_run_manifest(run_id: str) -> str:
    """Resource JSON trả về run_manifest.json của kỳ chạy run_id."""
    try:
        clean_run_id = _validate_run_id(run_id)
        manifest_path = ROOT_DIR / "out" / clean_run_id / "audit" / "run_manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(
                f"Không tìm thấy run_manifest.json cho run_id='{clean_run_id}'."
            )
        return manifest_path.read_text(encoding="utf-8")
    except (FileNotFoundError, ValueError) as exc:
        return json.dumps(_error_payload(exc), ensure_ascii=False, indent=2)


@mcp.prompt()
def weekly_report_workflow(
    site_id: str = "thanhnien",
    data_dir: str = "data/golden",
    period_notes: str = "",
) -> str:
    """Workflow chuẩn 3 bước để Agent kiểm tra dữ liệu, sinh báo cáo và trả kết quả cho người dùng."""
    clean_site = site_id.strip() or "thanhnien"
    notes_hint = (
        f'Ghi chú kỳ chạy từ người dùng: "{period_notes.strip()}".'
        if period_notes and period_notes.strip()
        else "Chưa có ghi chú sự kiện riêng cho kỳ này."
    )
    return (
        f"Hãy thực hiện quy trình tạo báo cáo Box Rec cho site '{clean_site}' theo đúng 3 bước sau "
        "(tuyệt đối chỉ dùng số liệu từ tool trả về, không tự tính hoặc tự bịa số):\n"
        f"1. Gọi `inspect_data_coverage(site_id='{clean_site}', data_dir='{data_dir}')` để kiểm tra "
        "vùng phủ ngày và kỳ 14 ngày Thứ 2 → Chủ nhật mới nhất (nếu chưa có YAML site, gọi `inspect_raw_boxes` trước).\n"
        f"2. Nếu dữ liệu hợp lệ (hoặc người dùng đã xác nhận dải ngày), gọi `generate_report` với "
        f"`site_id='{clean_site}', data_dir='{data_dir}'`, truyền `period_notes` nếu có.\n"
        f"   - {notes_hint}\n"
        "3. Tóm tắt ngắn gọn `executive_highlights`, nêu rõ cảnh báo Quality Gate hoặc mục fallback (nếu có), "
        "và gửi cho người dùng đường dẫn mở file `report.docx` cùng thư mục `charts/`."
    )


@mcp.prompt()
def weekly_analyst_memo(
    site_id: str = "thanhnien",
    date_from: str = "2026-11-02",
    date_to: str = "2026-11-15",
) -> str:
    """Nạp Analyst Playbook + site context để Agent tự điều tra bằng toolkit và lưu memo.md/memo.docx."""
    clean_site = site_id.strip() or "thanhnien"
    playbook_path = ROOT_DIR / "knowledge" / "analyst_playbook.md"
    playbook_text = (
        playbook_path.read_text(encoding="utf-8")
        if playbook_path.exists()
        else "Đọc knowledge/analyst_playbook.md trước khi phân tích."
    )
    ctx_res = toolkit_get_site_context(clean_site)
    if ctx_res.status == "ok" and isinstance(ctx_res.data, dict):
        site_ctx_text = str(ctx_res.data.get("content") or "")
    else:
        site_ctx_text = f"(Chưa tải được site context cho '{clean_site}'; hãy gọi `get_site_context('{clean_site}')`.)"

    return (
        f"Bạn là Analyst Agent phụ trách viết **Weekly Analyst Memo** cho site `{clean_site}` "
        f"trong khoảng ngày `{date_from}` → `{date_to}`.\n\n"
        "Hãy thực hiện tuần tự bằng các MCP tools có sẵn (`get_schema(site_id=..., reset_ledger=True)` khi bắt đầu kỳ mới, "
        "`get_site_context`, `compare_periods`, `decompose_change`, `query_data`, `calc`, `plot_chart`) — "
        "tuyệt đối KHÔNG tính nhẩm và KHÔNG bịa số ngoài `ToolLedger`.\n"
        "Khi soạn bản nháp gửi lãnh đạo (Executive Surface), tuyệt đối KHÔNG chèn mã `(c-000X)`, `box_id` thô "
        "hay cờ/cú pháp kỹ thuật vào memo và biểu đồ (truy vết nằm trong `audit/tool_ledger.json`); "
        "làm tròn số nguyên cho số lượng >= 10, dùng `robust_summary_vi` cho cột Độ bền, "
        "không lặp chuỗi `%` trong mục Câu hỏi, tính Opportunity Sizing bằng `calc` khi có khoảng cách hiệu suất lớn, "
        "và tách rõ đầu mối Action Plan (`BI / Tracking`, `Product / Frontend`, `RecSys / Biên tập`) kèm hạn chốt đề xuất.\n"
        "Khi hoàn tất bản nháp, hãy gọi `save_memo(markdown=..., site_id='"
        f"{clean_site}', export_docx=True)`. Nếu `verify_numbers.unmatched` không rỗng hoặc "
        "`needs_style_polish` là `True` (`style_warnings` không rỗng), hãy sửa lại số liệu/văn phong "
        "(hoặc tính qua `calc`) và gọi `save_memo` lại tối đa **2 vòng**.\n\n"
        "---\n\n"
        f"{playbook_text}\n\n"
        "---\n\n"
        f"{site_ctx_text}"
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report-agent-mcp",
        description="MCP Server cho quy trình phân tích & xuất báo cáo Box Rec đa đầu báo.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="Giao thức MCP transport (mặc định: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Địa chỉ bind khi dùng --transport streamable-http (mặc định: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Cổng bind khi dùng --transport streamable-http (mặc định: 8000).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = build_arg_parser().parse_args(argv)
    mcp.settings.host = args.host
    mcp.settings.port = int(args.port)
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
