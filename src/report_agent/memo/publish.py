"""Shared Hard Gate evaluation and memo publication module for MCP Server and Agent Runner."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from report_agent.memo.lint_executive import lint_executive
from report_agent.memo.run_summary import normalize_period, write_run_summary
from report_agent.memo.verify_numbers import verify_numbers
from report_agent.render.memo_docx import render_memo_docx
from report_agent.schemas import SiteConfig
from report_agent.toolkit.envelope import ToolLedger

ROOT_DIR = Path(__file__).resolve().parents[3]
DEFAULT_MAX_SAVE_ATTEMPTS = 2
_IMG_EMBED_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")


def build_revision_hint(
    check_report: dict[str, Any],
    style_report: dict[str, Any],
    *,
    attempt: Optional[int] = None,
    max_attempts: int = DEFAULT_MAX_SAVE_ATTEMPTS,
    is_empty: bool = False,
) -> str:
    """Build a concise Vietnamese revision hint from verify_numbers and lint_executive reports."""
    unmatched = check_report.get("unmatched") or []
    semantic = check_report.get("semantic_mismatches") or []
    warnings = style_report.get("warnings") or []

    parts: list[str] = []
    if is_empty:
        parts.append("Nội dung markdown của memo đang rỗng.")
    if unmatched:
        sample = [f"{item['token']} (dòng {item['line']})" for item in unmatched[:8]]
        parts.append(
            f"Còn {len(unmatched)} số chưa khớp ToolLedger: {', '.join(sample)}. "
            "Đối chiếu lại nguồn dữ liệu hoặc tính qua `calc(inputs=[...])`."
        )
    if semantic:
        sem_sample = [str(item.get("message") or item.get("found_token")) for item in semantic[:3]]
        parts.append(
            f"Còn {len(semantic)} lỗi sai ngữ nghĩa bảng KPI: {' | '.join(sem_sample)}."
        )
    if warnings:
        warn_sample = [
            f"{w['rule']}='{w['match']}' (dòng {w['line']})"
            for w in warnings[:6]
        ]
        parts.append(
            f"Còn {len(warnings)} cảnh báo Executive lint: {', '.join(warn_sample)}."
        )

    if not parts:
        return "Toàn bộ số liệu trong memo đã khớp ToolLedger và sạch cảnh báo Executive lint."

    suffix = ""
    if attempt is not None:
        if attempt > max_attempts:
            suffix = (
                f" Đã vượt quá {max_attempts} vòng tự sửa (lần thử {attempt}); "
                "cần analyst rà soát thủ công bản nháp trước khi xuất bản."
            )
        else:
            suffix = (
                f" (Vòng {attempt}/{max_attempts}: hãy sửa các lỗi trên và gọi `save_memo` lại; "
                "chưa xuất memo.md / memo.docx chính thức.)"
            )
    return " ".join(parts) + suffix


def copy_referenced_charts(
    markdown: str,
    chart_map: Mapping[str, Path],
    run_dir: Path,
) -> None:
    """Copy chart PNG files referenced by Markdown image embeds into `run_dir / 'charts'`."""
    charts_dst_dir = run_dir / "charts"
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


def _extract_retention_box_labels(site_cfg: Optional[SiteConfig]) -> Optional[list[str]]:
    if site_cfg is None:
        return None
    labels: list[str] = []
    for box in site_cfg.registry.boxes:
        if box.exit_semantics == "retention_proxy":
            labels.append(box.box_id)
            labels.append(box.display_name)
            if box.short_name:
                labels.append(box.short_name)
    return labels or None


def _infer_period_from_ledger(ledger: ToolLedger) -> Optional[dict[str, str]]:
    """Best-effort extraction of (a_from, a_to, b_from, b_to) from the latest period-scoped ledger call."""
    for entry in reversed(ledger.entries):
        if entry.status != "ok":
            continue
        if entry.tool in {"build_weekly_snapshot", "compare_periods", "decompose_change"} and isinstance(
            entry.params, Mapping
        ):
            inferred = normalize_period(entry.params)
            if inferred and all(k in inferred for k in ("a_from", "a_to", "b_from", "b_to")):
                return inferred
    return None


def evaluate_and_publish_memo(
    markdown: str,
    *,
    site_id: str,
    run_id: str,
    run_dir: Union[Path, str],
    ledger: ToolLedger,
    site_cfg: Optional[SiteConfig] = None,
    chart_map: Optional[Mapping[str, Path]] = None,
    attempt: int = 1,
    max_attempts: int = DEFAULT_MAX_SAVE_ATTEMPTS,
    export_docx: bool = True,
    force_export: bool = False,
    root_dir: Optional[Union[Path, str]] = None,
    period: Optional[Mapping[str, Any]] = None,
    require_executive_structure: bool = False,
) -> dict[str, Any]:
    """Single source of truth for Hard Gate verification and memo publication.

    1. Saves `audit/tool_ledger.json`, runs `lint_executive()` and `verify_numbers()`.
    2. When Hard Gate fails and `force_export=False`:
       writes `audit/draft_v{attempt}.md` ONLY (never `memo.md` / `memo.docx`) and returns
       a unified rejection payload (`status='needs_revision'` or `'needs_human_review'`).
    3. When Hard Gate passes OR `force_export=True`:
       copies referenced charts into `run_dir/charts`, writes `memo.md`, optionally renders
       `memo.docx`, writes `audit/publication_status.json` (`VERIFIED` or `UNVERIFIED_DRAFT`),
       and writes `audit/run_summary.json` (only when `gate_passed=True`).
    """
    clean_site = str(site_id).strip()
    clean_run_id = str(run_id).strip()
    run_dir_path = Path(run_dir)
    audit_dir = run_dir_path / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)

    ledger_path = audit_dir / "tool_ledger.json"
    check_path = audit_dir / "memo_numbers_check.json"
    style_check_path = audit_dir / "memo_style_check.json"
    pub_status_path = audit_dir / "publication_status.json"

    ledger.save(ledger_path)
    style_report = lint_executive(
        markdown,
        site_cfg=site_cfg,
        output_path=style_check_path,
        require_executive_structure=require_executive_structure,
    )
    check_report = verify_numbers(
        markdown,
        ledger,
        site_cfg=site_cfg,
        output_path=check_path,
        strict=False,
    )

    is_empty = not bool(markdown and markdown.strip())
    needs_revision = is_empty or (not bool(check_report["ok"]))
    needs_style_polish = not bool(style_report["ok"])
    gate_passed = (not is_empty) and bool(check_report["ok"]) and bool(style_report["ok"])

    if not gate_passed and not force_export:
        draft_path = audit_dir / f"draft_v{attempt}.md"
        draft_path.write_text(markdown, encoding="utf-8")
        status_val = "needs_human_review" if attempt > max_attempts else "needs_revision"
        revision_hint = build_revision_hint(
            check_report,
            style_report,
            attempt=attempt,
            max_attempts=max_attempts,
            is_empty=is_empty,
        )
        return {
            "status": status_val,
            "site_id": clean_site,
            "run_id": clean_run_id,
            "attempt": attempt,
            "max_attempts": max_attempts,
            "gate_passed": False,
            "draft_md_path": str(draft_path),
            "memo_md_path": None,
            "memo_docx_path": None,
            "publication_status_path": None,
            "run_summary_path": None,
            "tool_ledger_path": str(ledger_path),
            "memo_numbers_check_path": str(check_path),
            "memo_style_check_path": str(style_check_path),
            "verify_numbers": check_report,
            "style_warnings": style_report["warnings"],
            "needs_style_polish": needs_style_polish,
            "needs_revision": needs_revision,
            "revision_hint": revision_hint,
        }

    # Gate passed OR force_export=True -> publish artifacts
    copy_referenced_charts(markdown, chart_map or {}, run_dir_path)

    memo_md_path = run_dir_path / "memo.md"
    memo_md_path.write_text(markdown, encoding="utf-8")

    resolved_root_dir = Path(root_dir) if root_dir is not None else ROOT_DIR
    site_display_name = (
        site_cfg.metadata.site_display_name if site_cfg is not None else None
    )
    retention_labels = _extract_retention_box_labels(site_cfg)

    memo_docx_path: Optional[str] = None
    if export_docx:
        docx_out = render_memo_docx(
            markdown,
            run_dir_path / "memo.docx",
            base_dir=run_dir_path,
            root_dir=resolved_root_dir,
            strip_audit_refs=True,
            site_display_name=site_display_name,
            retention_box_labels=retention_labels,
        )
        memo_docx_path = str(docx_out)

    published_at = datetime.now(timezone.utc).isoformat()
    quality_flag = "VERIFIED" if gate_passed else "UNVERIFIED_DRAFT"
    pub_status_payload = {
        "site_id": clean_site,
        "run_id": clean_run_id,
        "status": quality_flag,
        "gate_passed": gate_passed,
        "force_export": bool(force_export),
        "numbers_ok": bool(check_report["ok"]),
        "style_ok": bool(style_report["ok"]),
        "recorded_at": published_at,
    }
    pub_status_path.write_text(
        json.dumps(pub_status_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    run_summary_path: Optional[str] = None
    if gate_passed:
        resolved_period = normalize_period(period) or _infer_period_from_ledger(ledger)
        summary_dst = audit_dir / "run_summary.json"
        write_run_summary(
            markdown,
            summary_dst,
            site_id=clean_site,
            run_id=clean_run_id,
            published_at=published_at,
            period=resolved_period,
        )
        run_summary_path = str(summary_dst)

    revision_hint = build_revision_hint(check_report, style_report, is_empty=is_empty)
    return {
        "status": "ok",
        "site_id": clean_site,
        "run_id": clean_run_id,
        "gate_passed": gate_passed,
        "export_quality_flag": quality_flag,
        "publication_status_path": str(pub_status_path),
        "run_summary_path": run_summary_path,
        "draft_md_path": None,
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
