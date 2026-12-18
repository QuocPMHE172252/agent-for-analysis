"""Audit JSON & CSV exporter producing reproducible audit/ artifacts and run_manifest.json."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional, Union

import pandas as pd

from report_agent.data.base import LoadedDataset
from report_agent.schemas import (
    BtvVsAlgRow,
    MetricsBundle,
    RunManifest,
    SiteConfig,
    to_strict_json,
)


@dataclass
class AuditExportResult:
    """Paths and manifest produced by export_audit_bundle."""

    audit_dir: Path
    tables_dir: Path
    manifest: RunManifest
    json_files: dict[str, Path]
    csv_files: dict[str, Path]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_strict_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_strict_json(payload), encoding="utf-8")
    return path


def _export_csv_tables(
    bundle: MetricsBundle,
    tables_dir: Path,
) -> dict[str, Path]:
    tables_dir.mkdir(parents=True, exist_ok=True)
    csv_files: dict[str, Path] = {}

    def _dump(name: str, rows: list[dict[str, Any]], columns: Optional[list[str]] = None) -> None:
        if rows:
            df = pd.DataFrame(rows)
            if columns is not None:
                df = df.reindex(columns=columns)
        else:
            df = pd.DataFrame(columns=columns) if columns is not None else pd.DataFrame(rows)
        out_path = tables_dir / name
        df.to_csv(out_path, index=False, encoding="utf-8-sig")
        csv_files[name] = out_path

    _dump("traffic_summary.csv", [r.model_dump(mode="python") for r in bundle.traffic_summary])
    _dump("detail_overview.csv", [r.model_dump(mode="python") for r in bundle.detail_overview])
    _dump("internal_share.csv", [r.model_dump(mode="python") for r in bundle.internal_share])
    _dump(
        "btv_vs_alg.csv",
        [r.model_dump(mode="python") for r in bundle.btv_vs_alg],
        columns=list(BtvVsAlgRow.model_fields.keys()),
    )

    box_cols = [
        "device",
        "box_id",
        "display_name",
        "table_bucket",
        "view_per_day",
        "view_share_pct",
        "user_box_days_view_per_day",
        "click_per_day",
        "click_share_pct",
        "click_wow_pct",
        "ctr_pct",
        "ctp_pct",
        "ctp_wow_pct",
        "exit_view_pct",
        "exit_view_pct_legacy",
        "click_depth",
        "click_depth_legacy",
        "tier",
        "verdict",
        "sub_label",
        "margin_to_threshold_pct",
        "near_threshold",
        "eligible_for_wow",
        "robust",
        "contrib_pp",
        "efficiency_ratio",
        "days_present",
        "show_in_kpi_table",
        "is_caution_volume",
    ]
    for dev, fname in (("pc", "pc_boxes.csv"), ("mob", "mob_boxes.csv")):
        dev_rows = [
            {k: getattr(r, k) for k in box_cols}
            for r in bundle.kpi_rows
            if r.device == dev
        ]
        _dump(fname, dev_rows, columns=box_cols)

    waterfall_rows: list[dict[str, Any]] = []
    for dev in ("pc", "mob"):
        for r in bundle.kpi_rows:
            if r.device != dev:
                continue
            waterfall_rows.append(
                {
                    "device": dev,
                    "box_id": r.box_id,
                    "display_name": r.display_name,
                    "click_w1": r.click_w1,
                    "click_w2": r.click_w2,
                    "contrib_pp": r.contrib_pp,
                    "eligible_for_wow": r.eligible_for_wow,
                    "robust": r.robust,
                }
            )
        ms = bundle.movers.get(dev)
        if ms is not None:
            waterfall_rows.append(
                {
                    "device": dev,
                    "box_id": "unmapped_detail",
                    "display_name": "Unmapped Detail",
                    "click_w1": None,
                    "click_w2": None,
                    "contrib_pp": ms.unmapped_contrib_pp,
                    "eligible_for_wow": False,
                    "robust": None,
                }
            )
    _dump("waterfall_contrib.csv", waterfall_rows)
    return csv_files


def export_audit_bundle(
    *,
    dataset: LoadedDataset,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    audit_dir: Union[str, Path],
    narrative_source: Literal["gemini", "fallback", "charts_only"],
    model_id: Optional[str] = None,
    llm_traces: Optional[list[dict[str, Any]]] = None,
    dataset_tag: Literal["REAL", "SYNTHETIC"] = "REAL",
    config_paths: Optional[dict[str, Path]] = None,
    llm_sections_succeeded: int = 0,
    llm_sections_total: int = 0,
    fallback_sections: Optional[list[str]] = None,
    token_usage: Optional[dict[str, int]] = None,
    qa_summary: Optional[dict[str, Any]] = None,
) -> AuditExportResult:
    """Write all strict JSON audit artifacts, 7 CSV tables, and run_manifest.json."""
    out_audit = Path(audit_dir)
    tables_dir = out_audit / "tables"
    out_audit.mkdir(parents=True, exist_ok=True)
    tables_dir.mkdir(parents=True, exist_ok=True)

    config_hashes: dict[str, str] = {"layout_version": site_config.metadata.layout_version}
    if config_paths:
        for key, cpath in config_paths.items():
            if cpath.exists():
                config_hashes[key] = _sha256_file(cpath)

    nm_fact_count = sum(1 for f in bundle.facts if (not f.eligible) or f.formatted == "n/m")
    quality_warnings = [i for i in dataset.quality_report.issues if i.severity == "WARN"]

    manifest = RunManifest(
        run_timestamp_iso=datetime.now(timezone.utc).isoformat(),
        site_id=bundle.site_id,
        dataset_tag=dataset_tag,
        period=bundle.period,
        source_files=dataset.quality_report.source_files,
        config_hashes=config_hashes,
        narrative_source=narrative_source,
        model_id=model_id,
        applied_overrides=bundle.applied_overrides,
        bucket_totals=dataset.quality_report.bucket_summaries,
        nm_fact_count=nm_fact_count,
        quality_warnings=quality_warnings,
        audit_dir=str(out_audit),
        llm_sections_succeeded=llm_sections_succeeded,
        llm_sections_total=llm_sections_total,
        fallback_sections=list(fallback_sections or []),
        token_usage=dict(token_usage or {}),
        qa_summary=dict(qa_summary or {}),
    )

    json_files: dict[str, Path] = {
        "metrics_bundle.json": _write_strict_json(out_audit / "metrics_bundle.json", bundle),
        "facts.json": _write_strict_json(out_audit / "facts.json", bundle.facts),
        "findings.json": _write_strict_json(out_audit / "findings.json", bundle.findings),
        "data_quality.json": _write_strict_json(out_audit / "data_quality.json", dataset.quality_report),
        "run_manifest.json": _write_strict_json(out_audit / "run_manifest.json", manifest),
    }

    if llm_traces or narrative_source == "gemini":
        json_files["llm_trace.json"] = _write_strict_json(
            out_audit / "llm_trace.json",
            llm_traces or [],
        )

    csv_files = _export_csv_tables(bundle, tables_dir)
    return AuditExportResult(
        audit_dir=out_audit,
        tables_dir=tables_dir,
        manifest=manifest,
        json_files=json_files,
        csv_files=csv_files,
    )
