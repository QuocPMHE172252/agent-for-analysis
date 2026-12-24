"""Idempotent CSV ingestion reusing LocalDataProvider parsers and BoxRegistryClassifier."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union

import numpy as np
import pandas as pd
import yaml

from report_agent.data.local_provider import (
    BoxRegistryClassifier,
    LocalDataProvider,
    _read_and_normalize_raw_tables,
    _sha256_file,
    build_detail_mask,
    load_site_config,
)
from report_agent.schemas import SiteConfig
from report_agent.store.repository import DEFAULT_STORE_ROOT, get_store_dir, load_box_daily, load_site_daily
from report_agent.store.schema import (
    BOX_DAILY_DEDUP_KEY,
    SITE_DAILY_DEDUP_KEY,
    IngestReport,
    coerce_box_daily_dtypes,
    coerce_site_daily_dtypes,
)
from report_agent.store.transform_schemas import RawTransformSpec

_ROOT_DIR = Path(__file__).resolve().parents[3]
_DEFAULT_SITES_DIR = _ROOT_DIR / "knowledge" / "sites"
_DEFAULT_TRANSFORMS_DIR = _ROOT_DIR / "knowledge" / "transforms"
DEFAULT_ALLOWED_DATA_ROOT = _ROOT_DIR / "data"
_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _validate_site_id(site_id: str) -> str:
    """Validate site_id against strict slug pattern to prevent path traversal."""
    if not isinstance(site_id, str):
        raise ValueError(
            f"site_id không hợp lệ '{site_id}'. Phải bắt đầu bằng chữ thường/số và chỉ chứa chữ thường, số, '-' và '_'."
        )
    clean = site_id.strip()
    if not _SITE_ID_RE.match(clean):
        raise ValueError(
            f"site_id không hợp lệ '{site_id}'. Phải bắt đầu bằng chữ thường/số và chỉ chứa chữ thường, số, '-' và '_'."
        )
    return clean


def _resolve_allowed_data_root(allowed_data_root: Optional[Union[Path, str]]) -> Path:
    """Resolve the allowed root directory for raw data ingestion (defaults to ROOT_DIR / 'data')."""
    if allowed_data_root is None:
        return DEFAULT_ALLOWED_DATA_ROOT.resolve()
    candidate = Path(allowed_data_root)
    if not candidate.is_absolute():
        candidate = _ROOT_DIR / candidate
    return candidate.resolve()


def _validate_path_within_root(
    raw_path: Union[Path, str],
    allowed_root: Path,
    *,
    label: str = "data path",
) -> Path:
    """Ensure raw_path resolves strictly inside allowed_root (blocks path traversal & escaping symlinks)."""
    raw_str = str(raw_path).strip()
    if not raw_str:
        raise ValueError(f"Đường dẫn {label} rỗng.")
    candidate = Path(raw_str)
    if not candidate.is_absolute():
        candidate = _ROOT_DIR / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(allowed_root):
        raise ValueError(
            f"Đường dẫn {label} bị từ chối vì nằm ngoài thư mục dữ liệu được phép ({allowed_root}): '{raw_path}'."
        )
    return resolved


def _validate_and_normalize_files(
    files: Union[Path, str, Sequence[Union[Path, str]]],
    allowed_root: Path,
    *,
    label: str = "files",
) -> list[Path]:
    """Validate every file path against allowed_root before checking existence."""
    if isinstance(files, (Path, str)):
        raw_items: list[Union[Path, str]] = [files]
    else:
        raw_items = list(files)
    if not raw_items:
        raise ValueError("Danh sách file đầu vào rỗng.")
    validated = [
        _validate_path_within_root(item, allowed_root, label=label)
        for item in raw_items
    ]
    return LocalDataProvider._normalize_paths(validated)


def _resolve_site_config(
    site_id: str,
    *,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
) -> SiteConfig:
    clean_site = _validate_site_id(site_id)
    if site_config is not None:
        return site_config
    cfg_path = (
        Path(site_config_path)
        if site_config_path is not None
        else (_DEFAULT_SITES_DIR / f"{clean_site}.yaml")
    )
    if not cfg_path.exists():
        raise FileNotFoundError(f"Không tìm thấy cấu hình site: {cfg_path}")
    return load_site_config(cfg_path)


def _allowed_domains(cfg: SiteConfig, site_id: str) -> set[str]:
    return {
        d.strip()
        for d in (cfg.metadata.domain_values or [site_id])
        if d and d.strip()
    } or {site_id}


def _read_raw_with_sha(
    paths: list[Path],
    table_kind: Literal["web", "box"],
    *,
    sort_by_mtime: bool = False,
) -> pd.DataFrame:
    """Reuse _read_and_normalize_raw_tables per file so each row keeps its source_file_sha."""
    ordered_paths = (
        sorted(paths, key=lambda p: (p.stat().st_mtime, p.name)) if sort_by_mtime else list(paths)
    )
    key_cols = (
        ["date_dt", "Domain", "Type"]
        if table_kind == "web"
        else ["date_dt", "Domain", "Box Name", "Type"]
    )
    frames: list[pd.DataFrame] = []
    for path in ordered_paths:
        df = _read_and_normalize_raw_tables([path], table_kind, sort_by_mtime=False)
        if df.empty:
            continue
        df = df.copy()
        df["source_file_sha"] = _sha256_file(path)
        frames.append(df)

    if not frames:
        return pd.DataFrame()
    if len(frames) == 1:
        return frames[0].reset_index(drop=True)
    combined = pd.concat(frames, ignore_index=True)
    dup_across = combined.duplicated(subset=key_cols, keep="last")
    return combined.loc[~dup_across].reset_index(drop=True)


def _numeric_col_or_nan(df: pd.DataFrame, col_name: str) -> pd.Series:
    if col_name not in df.columns:
        return pd.Series(np.nan, index=df.index, dtype="float64")
    return pd.to_numeric(df[col_name], errors="coerce").astype("float64")


def _mark_partial_day_box(df: pd.DataFrame, drop_threshold: float) -> pd.Series:
    """Flag last day rows as partial when Detail views < drop_threshold vs same weekday -7d."""
    flags = pd.Series(False, index=df.index, dtype=bool)
    if df.empty:
        return flags

    for dev in ("pc", "mob"):
        dev_mask = df["device"] == dev
        dev_df = df.loc[dev_mask]
        if dev_df.empty:
            continue
        dev_dates = {date.fromisoformat(str(d)) for d in dev_df["date"].dropna().tolist()}
        if not dev_dates:
            continue
        max_d = max(dev_dates)
        prev_d = max_d - timedelta(days=7)
        if prev_d not in dev_dates:
            continue
        max_iso = max_d.isoformat()
        prev_iso = prev_d.isoformat()
        prev_views = float(
            dev_df.loc[(dev_df["date"] == prev_iso) & (dev_df["is_detail"]), "views"].sum()
        )
        cur_views = float(
            dev_df.loc[(dev_df["date"] == max_iso) & (dev_df["is_detail"]), "views"].sum()
        )
        if prev_views > 0.0 and (cur_views / prev_views) < drop_threshold:
            flags.loc[dev_mask & (df["date"] == max_iso)] = True

    return flags


def _mark_partial_day_site(df: pd.DataFrame, drop_threshold: float) -> pd.Series:
    """Flag last day rows as partial when Pageview < drop_threshold vs same weekday -7d."""
    flags = pd.Series(False, index=df.index, dtype=bool)
    if df.empty:
        return flags

    for dev in ("pc", "mob"):
        dev_mask = df["device"] == dev
        dev_df = df.loc[dev_mask]
        if dev_df.empty:
            continue
        dev_dates = {date.fromisoformat(str(d)) for d in dev_df["date"].dropna().tolist()}
        if not dev_dates:
            continue
        max_d = max(dev_dates)
        prev_d = max_d - timedelta(days=7)
        if prev_d not in dev_dates:
            continue
        max_iso = max_d.isoformat()
        prev_iso = prev_d.isoformat()
        prev_pv = float(dev_df.loc[dev_df["date"] == prev_iso, "pageviews"].sum())
        cur_pv = float(dev_df.loc[dev_df["date"] == max_iso, "pageviews"].sum())
        if prev_pv > 0.0 and (cur_pv / prev_pv) < drop_threshold:
            flags.loc[dev_mask & (df["date"] == max_iso)] = True

    return flags


def _resolve_transform_spec(
    clean_site: str,
    *,
    transform_spec: Optional[Union[RawTransformSpec, Path, str]] = None,
    auto_apply_transform: bool = True,
) -> Optional[RawTransformSpec]:
    """Load an explicit RawTransformSpec or auto-discover knowledge/transforms/<site_id>.yaml."""
    if transform_spec is not None:
        if isinstance(transform_spec, RawTransformSpec):
            return transform_spec
        spec_path = Path(transform_spec)
        if not spec_path.is_file():
            raise FileNotFoundError(f"Không tìm thấy file RawTransformSpec: {spec_path}")
        raw = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
        return RawTransformSpec.model_validate(raw)

    if auto_apply_transform:
        auto_path = _DEFAULT_TRANSFORMS_DIR / f"{clean_site}.yaml"
        if auto_path.is_file():
            raw = yaml.safe_load(auto_path.read_text(encoding="utf-8"))
            return RawTransformSpec.model_validate(raw)
    return None


def _override_spec_sources(
    spec: RawTransformSpec,
    allowed_root: Path,
    *,
    data_dir: Optional[Union[Path, str]],
    web_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]],
    box_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]],
) -> RawTransformSpec:
    """Replace recipe source files with explicitly supplied data_dir / web_files / box_files."""
    if data_dir is not None and (web_files is not None or box_files is not None):
        raise ValueError("Chỉ truyền data_dir HOẶC (web_files / box_files), không truyền cả hai.")

    def _rels(paths: list[Path]) -> list[str]:
        return [p.relative_to(allowed_root).as_posix() for p in paths]

    new_spec = spec.model_copy(deep=True)
    if data_dir is not None:
        safe_dir = _validate_path_within_root(data_dir, allowed_root, label="data_dir")
        if not safe_dir.is_dir():
            raise FileNotFoundError(f"Thư mục dữ liệu không tồn tại: '{data_dir}'.")
        found = [
            p
            for p in sorted(safe_dir.iterdir())
            if p.is_file()
            and not p.name.startswith("~$")
            and p.suffix.lower() in {".xlsx", ".csv"}
        ]
        if not found:
            raise FileNotFoundError(f"Không có file .xlsx/.csv nào trong '{data_dir}'.")
        rels = _rels(found)
        for tspec in (new_spec.website, new_spec.box_rec):
            if tspec is not None:
                tspec.source.files = list(rels)
        return new_spec

    if web_files is not None and new_spec.website is not None:
        new_spec.website.source.files = _rels(
            _validate_and_normalize_files(web_files, allowed_root, label="web_files")
        )
    if box_files is not None and new_spec.box_rec is not None:
        new_spec.box_rec.source.files = _rels(
            _validate_and_normalize_files(box_files, allowed_root, label="box_files")
        )
    return new_spec


def _combine_source_shas(source_shas: dict[str, str]) -> str:
    """Return the sole SHA-256 directly, or a deterministic combined digest for multiple files."""
    if not source_shas:
        return ""
    if len(source_shas) == 1:
        return next(iter(source_shas.values()))
    payload = "\n".join(f"{k}:{v}" for k, v in sorted(source_shas.items()))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_box_daily_from_df(
    site_id: str,
    raw_box_df: pd.DataFrame,
    site_cfg: SiteConfig,
    source_file_sha: str = "",
    *,
    ingested_at: Optional[str] = None,
) -> pd.DataFrame:
    """Build a normalized box_daily DataFrame from an in-memory canonical Box Rec DataFrame."""
    clean_site = _validate_site_id(site_id)
    if raw_box_df.empty:
        return coerce_box_daily_dtypes(pd.DataFrame())

    df = raw_box_df.copy()
    if "date_dt" not in df.columns:
        if "Date" not in df.columns:
            raise ValueError("raw_box_df thiếu cả cột 'date_dt' lẫn 'Date'.")
        df["date_dt"] = df["Date"].map(LocalDataProvider._parse_single_date)
    if "source_file_sha" not in df.columns:
        df["source_file_sha"] = str(source_file_sha)

    allowed = _allowed_domains(site_cfg, clean_site)
    work = df[df["Domain"].isin(allowed) & df["Type"].isin(["pc", "mob"])].copy()
    if work.empty:
        return coerce_box_daily_dtypes(pd.DataFrame())

    # Normalize numeric columns and match LocalDataProvider Gates #4/#5 NaN fill semantics
    for col in ("Total View", "Total User View", "Total Click", "Total User Click"):
        work[col] = pd.to_numeric(work[col], errors="coerce").fillna(0.0).astype("float64")

    classifier = BoxRegistryClassifier(site_cfg)
    work = classifier.partition_dataframe(work)
    detail_mask = build_detail_mask(work, site_cfg)

    box_by_id = {b.box_id: b for b in site_cfg.registry.boxes}
    pc_tier_by_box_id: dict[str, int] = {}
    if site_cfg.ui_layout.pc.status == "verified":
        for tier_def in site_cfg.ui_layout.pc.tiers:
            for b_id in tier_def.boxes:
                pc_tier_by_box_id[b_id] = int(tier_def.tier)

    box_ids: list[str] = []
    display_names: list[Optional[str]] = []
    source_types: list[Optional[str]] = []
    groups: list[Optional[str]] = []
    tiers: list[Optional[int]] = []

    for bucket, dev in zip(work["table_bucket"].astype(str), work["Type"].astype(str)):
        entry = box_by_id.get(bucket)
        if entry is not None:
            box_ids.append(entry.box_id)
            display_names.append(entry.display_name)
            source_types.append(entry.source_type)
            groups.append(entry.group)
            tiers.append(pc_tier_by_box_id.get(entry.box_id) if dev == "pc" else None)
        else:
            box_ids.append("unmapped")
            display_names.append(None)
            source_types.append(None)
            groups.append(None)
            tiers.append(None)

    ts_ingested = ingested_at or datetime.now(timezone.utc).isoformat()
    out = pd.DataFrame(
        {
            "site_id": clean_site,
            "date": work["date_dt"].map(lambda d: d.isoformat()),
            "device": work["Type"].astype(str),
            "box_id": box_ids,
            "box_name_raw": work["Box Name"].astype(str),
            "display_name": display_names,
            "source_type": source_types,
            "group": groups,
            "tier": tiers,
            "table_bucket": work["table_bucket"].astype(str),
            "chart3_group": work["chart3_group"].astype(str),
            "is_detail": detail_mask.astype(bool).values,
            "views": work["Total View"].values,
            "user_views": work["Total User View"].values,
            "clicks": work["Total Click"].values,
            "user_clicks": work["Total User Click"].values,
            "unique_item_views": _numeric_col_or_nan(work, "Total Unique Item View").values,
            "unique_item_clicks": _numeric_col_or_nan(work, "Total Unique Item Click").values,
            "sessions": _numeric_col_or_nan(work, "Total Session").values,
            "exit_view_rate": _numeric_col_or_nan(work, "Exit View Rate").values,
            "click_depth_avg": _numeric_col_or_nan(work, "Click Depth Avg").values,
            "is_partial_day": False,
            "source_file_sha": work["source_file_sha"].astype(str).values,
            "ingested_at": ts_ingested,
        }
    )

    out = coerce_box_daily_dtypes(out)
    out = out.drop_duplicates(subset=list(BOX_DAILY_DEDUP_KEY), keep="last").reset_index(drop=True)
    out["is_partial_day"] = _mark_partial_day_box(
        out, site_cfg.thresholds.quality_gate_limits.last_day_drop_warn
    )
    out = out.sort_values(list(BOX_DAILY_DEDUP_KEY)).reset_index(drop=True)
    return coerce_box_daily_dtypes(out)


def build_box_daily(
    site_id: str,
    files: Union[Path, str, Sequence[Union[Path, str]]],
    *,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
    sort_by_mtime: bool = False,
    ingested_at: Optional[str] = None,
    allowed_data_root: Optional[Union[Path, str]] = None,
) -> pd.DataFrame:
    """Build a normalized box_daily DataFrame from raw Box Rec export files.

    Reuses `_read_and_normalize_raw_tables`, `BoxRegistryClassifier`, and
    `build_detail_mask` from `local_provider.py`. Does not require 14 days
    and never drops unmapped boxes (sets `box_id='unmapped'`).
    """
    clean_site = _validate_site_id(site_id)
    allowed_root = _resolve_allowed_data_root(allowed_data_root)
    paths = _validate_and_normalize_files(files, allowed_root, label="box_files")
    cfg = _resolve_site_config(clean_site, site_config=site_config, site_config_path=site_config_path)
    raw_df = _read_raw_with_sha(paths, "box", sort_by_mtime=sort_by_mtime)
    return build_box_daily_from_df(
        clean_site,
        raw_df,
        cfg,
        ingested_at=ingested_at,
    )


def build_site_daily_from_df(
    site_id: str,
    raw_web_df: pd.DataFrame,
    site_cfg: SiteConfig,
    source_file_sha: str = "",
    *,
    ingested_at: Optional[str] = None,
) -> pd.DataFrame:
    """Build a normalized site_daily DataFrame from an in-memory canonical Website Overview DataFrame."""
    clean_site = _validate_site_id(site_id)
    if raw_web_df.empty:
        return coerce_site_daily_dtypes(pd.DataFrame())

    df = raw_web_df.copy()
    if "date_dt" not in df.columns:
        if "Date" not in df.columns:
            raise ValueError("raw_web_df thiếu cả cột 'date_dt' lẫn 'Date'.")
        df["date_dt"] = df["Date"].map(LocalDataProvider._parse_single_date)
    if "source_file_sha" not in df.columns:
        df["source_file_sha"] = str(source_file_sha)

    allowed = _allowed_domains(site_cfg, clean_site)
    work = df[df["Domain"].isin(allowed) & df["Type"].isin(["pc", "mob", "others"])].copy()
    if work.empty:
        return coerce_site_daily_dtypes(pd.DataFrame())

    ts_ingested = ingested_at or datetime.now(timezone.utc).isoformat()
    out = pd.DataFrame(
        {
            "site_id": clean_site,
            "date": work["date_dt"].map(lambda d: d.isoformat()),
            "device": work["Type"].astype(str),
            "pageviews": _numeric_col_or_nan(work, "Pageview").values,
            "users": _numeric_col_or_nan(work, "Total User").values,
            "new_users": _numeric_col_or_nan(work, "New User").values,
            "continue_users": _numeric_col_or_nan(work, "Continue User").values,
            "sessions": _numeric_col_or_nan(work, "Session").values,
            "duration_sec": _numeric_col_or_nan(work, "Duration").values,
            "user_click": _numeric_col_or_nan(work, "User Click").values,
            "is_partial_day": False,
            "source_file_sha": work["source_file_sha"].astype(str).values,
            "ingested_at": ts_ingested,
        }
    )

    out = coerce_site_daily_dtypes(out)
    out = out.drop_duplicates(subset=list(SITE_DAILY_DEDUP_KEY), keep="last").reset_index(drop=True)
    out["is_partial_day"] = _mark_partial_day_site(
        out, site_cfg.thresholds.quality_gate_limits.last_day_drop_warn
    )
    out = out.sort_values(list(SITE_DAILY_DEDUP_KEY)).reset_index(drop=True)
    return coerce_site_daily_dtypes(out)


def build_site_daily(
    site_id: str,
    files: Union[Path, str, Sequence[Union[Path, str]]],
    *,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
    sort_by_mtime: bool = False,
    ingested_at: Optional[str] = None,
    allowed_data_root: Optional[Union[Path, str]] = None,
) -> pd.DataFrame:
    """Build a normalized site_daily DataFrame from raw Website Overview export files."""
    clean_site = _validate_site_id(site_id)
    allowed_root = _resolve_allowed_data_root(allowed_data_root)
    paths = _validate_and_normalize_files(files, allowed_root, label="web_files")
    cfg = _resolve_site_config(clean_site, site_config=site_config, site_config_path=site_config_path)
    raw_df = _read_raw_with_sha(paths, "web", sort_by_mtime=sort_by_mtime)
    return build_site_daily_from_df(
        clean_site,
        raw_df,
        cfg,
        ingested_at=ingested_at,
    )


def _merge_and_save_box_daily(
    clean_site: str,
    new_box_df: pd.DataFrame,
    store_dir: Path,
    resolved_root: Path,
    drop_threshold: float,
) -> tuple[str, int, int, int, list[str], list[str]]:
    target_box_path = store_dir / "box_daily.csv"
    box_rows_ingested = int(len(new_box_df))

    if target_box_path.exists():
        existing_box_df = load_box_daily(clean_site, store_root=resolved_root)
        combined_box = pd.concat([existing_box_df, new_box_df], ignore_index=True)
        before_dedup = len(combined_box)
        merged_box = combined_box.drop_duplicates(
            subset=list(BOX_DAILY_DEDUP_KEY), keep="last"
        ).reset_index(drop=True)
        box_rows_deduped = int(before_dedup - len(merged_box))
    else:
        merged_box = new_box_df.copy()
        box_rows_deduped = 0

    merged_box = coerce_box_daily_dtypes(merged_box)
    merged_box["is_partial_day"] = _mark_partial_day_box(merged_box, drop_threshold)
    merged_box = merged_box.sort_values(list(BOX_DAILY_DEDUP_KEY)).reset_index(drop=True)
    merged_box.to_csv(target_box_path, index=False, encoding="utf-8")

    dates: list[str] = []
    unmapped_box_names: list[str] = []
    if not merged_box.empty:
        dates = merged_box["date"].dropna().astype(str).tolist()
        unmapped_box_names = sorted(
            merged_box.loc[merged_box["box_id"] == "unmapped", "box_name_raw"]
            .dropna()
            .astype(str)
            .unique()
            .tolist()
        )
    return (
        str(target_box_path),
        box_rows_ingested,
        int(len(merged_box)),
        box_rows_deduped,
        unmapped_box_names,
        dates,
    )


def _merge_and_save_site_daily(
    clean_site: str,
    new_site_df: pd.DataFrame,
    store_dir: Path,
    resolved_root: Path,
    drop_threshold: float,
) -> tuple[str, int, int, int, list[str]]:
    target_site_path = store_dir / "site_daily.csv"
    site_rows_ingested = int(len(new_site_df))

    if target_site_path.exists():
        existing_site_df = load_site_daily(clean_site, store_root=resolved_root)
        combined_site = pd.concat([existing_site_df, new_site_df], ignore_index=True)
        before_dedup = len(combined_site)
        merged_site = combined_site.drop_duplicates(
            subset=list(SITE_DAILY_DEDUP_KEY), keep="last"
        ).reset_index(drop=True)
        site_rows_deduped = int(before_dedup - len(merged_site))
    else:
        merged_site = new_site_df.copy()
        site_rows_deduped = 0

    merged_site = coerce_site_daily_dtypes(merged_site)
    merged_site["is_partial_day"] = _mark_partial_day_site(merged_site, drop_threshold)
    merged_site = merged_site.sort_values(list(SITE_DAILY_DEDUP_KEY)).reset_index(drop=True)
    merged_site.to_csv(target_site_path, index=False, encoding="utf-8")

    dates: list[str] = []
    if not merged_site.empty:
        dates = merged_site["date"].dropna().astype(str).tolist()
    return (
        str(target_site_path),
        site_rows_ingested,
        int(len(merged_site)),
        site_rows_deduped,
        dates,
    )


def ingest_to_csv(
    site_id: str,
    *,
    data_dir: Optional[Union[Path, str]] = None,
    web_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
    box_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
    store_root: Optional[Union[Path, str]] = None,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
    allowed_data_root: Optional[Union[Path, str]] = None,
    transform_spec: Optional[Union[RawTransformSpec, Path, str]] = None,
    auto_apply_transform: bool = True,
    stage_debug_csv: bool = False,
) -> IngestReport:
    """Ingest raw Website and/or Box Rec files into data/store/<site_id>/*.csv (idempotent)."""
    clean_site = _validate_site_id(site_id)
    allowed_root = _resolve_allowed_data_root(allowed_data_root)

    # Check RawTransformSpec FIRST — before LocalDataProvider._discover_in_dir
    effective_spec = _resolve_transform_spec(
        clean_site,
        transform_spec=transform_spec,
        auto_apply_transform=auto_apply_transform,
    )
    if effective_spec is not None:
        from report_agent.store.transform import execute_transform

        if data_dir is not None or web_files is not None or box_files is not None:
            effective_spec = _override_spec_sources(
                effective_spec,
                allowed_root,
                data_dir=data_dir,
                web_files=web_files,
                box_files=box_files,
            )

        cfg = _resolve_site_config(
            clean_site, site_config=site_config, site_config_path=site_config_path
        )
        drop_threshold = cfg.thresholds.quality_gate_limits.last_day_drop_warn
        tx_result = execute_transform(effective_spec, data_root=allowed_root, site_cfg=cfg)
        if not tx_result.report.ok:
            raise ValueError(
                f"Transform thất bại cho site '{clean_site}': "
                + "; ".join(tx_result.report.errors or ["reconciliation failed"])
            )

        if stage_debug_csv:
            staged_dir = allowed_root / "_staged" / clean_site
            staged_dir.mkdir(parents=True, exist_ok=True)
            if tx_result.website_df is not None:
                tx_result.website_df.to_csv(staged_dir / "website.csv", index=False, encoding="utf-8")
            if tx_result.box_df is not None:
                tx_result.box_df.to_csv(staged_dir / "box_rec.csv", index=False, encoding="utf-8")

        resolved_root = Path(store_root) if store_root is not None else DEFAULT_STORE_ROOT
        store_dir = get_store_dir(clean_site, store_root=resolved_root)
        store_dir.mkdir(parents=True, exist_ok=True)

        ts_ingested = datetime.now(timezone.utc).isoformat()
        combined_sha = _combine_source_shas(tx_result.source_shas)
        source_files = list(tx_result.source_shas.keys())

        box_daily_path: Optional[str] = None
        box_rows_ingested = 0
        box_rows_total = 0
        box_rows_deduped = 0
        unmapped_box_names: list[str] = []
        all_dates: list[str] = []

        if tx_result.box_df is not None:
            new_box_df = build_box_daily_from_df(
                clean_site,
                tx_result.box_df,
                cfg,
                source_file_sha=combined_sha,
                ingested_at=ts_ingested,
            )
            (
                box_daily_path,
                box_rows_ingested,
                box_rows_total,
                box_rows_deduped,
                unmapped_box_names,
                box_dates,
            ) = _merge_and_save_box_daily(
                clean_site, new_box_df, store_dir, resolved_root, drop_threshold
            )
            all_dates.extend(box_dates)

        site_daily_path: Optional[str] = None
        site_rows_ingested = 0
        site_rows_total = 0
        site_rows_deduped = 0

        if tx_result.website_df is not None:
            new_site_df = build_site_daily_from_df(
                clean_site,
                tx_result.website_df,
                cfg,
                source_file_sha=combined_sha,
                ingested_at=ts_ingested,
            )
            (
                site_daily_path,
                site_rows_ingested,
                site_rows_total,
                site_rows_deduped,
                site_dates,
            ) = _merge_and_save_site_daily(
                clean_site, new_site_df, store_dir, resolved_root, drop_threshold
            )
            all_dates.extend(site_dates)

        reconciliation_summary: dict[str, Any] = {
            "ok": tx_result.report.ok,
            "website": (
                tx_result.report.website.reconciliation if tx_result.report.website is not None else None
            ),
            "box_rec": (
                tx_result.report.box_rec.reconciliation if tx_result.report.box_rec is not None else None
            ),
        }
        return IngestReport(
            site_id=clean_site,
            store_dir=str(store_dir),
            box_daily_path=box_daily_path,
            site_daily_path=site_daily_path,
            box_rows_ingested=box_rows_ingested,
            box_rows_total=box_rows_total,
            box_rows_deduped=box_rows_deduped,
            site_rows_ingested=site_rows_ingested,
            site_rows_total=site_rows_total,
            site_rows_deduped=site_rows_deduped,
            unmapped_box_names=unmapped_box_names,
            date_min=min(all_dates) if all_dates else None,
            date_max=max(all_dates) if all_dates else None,
            source_files=source_files,
            transform_applied=True,
            reconciliation_summary=reconciliation_summary,
        )

    if data_dir is not None and (web_files is not None or box_files is not None):
        raise ValueError("Chỉ truyền data_dir HOẶC (web_files / box_files), không truyền cả hai.")
    if data_dir is None and web_files is None and box_files is None:
        raise ValueError("Phải truyền data_dir hoặc ít nhất một trong web_files / box_files.")

    if data_dir is not None:
        safe_data_dir = _validate_path_within_root(data_dir, allowed_root, label="data_dir")
        discovered_web, discovered_box = LocalDataProvider._discover_in_dir(safe_data_dir)
        web_paths = [
            _validate_path_within_root(p, allowed_root, label="web_files")
            for p in discovered_web
        ]
        box_paths = [
            _validate_path_within_root(p, allowed_root, label="box_files")
            for p in discovered_box
        ]
        sort_by_mtime = True
    else:
        web_paths = (
            _validate_and_normalize_files(web_files, allowed_root, label="web_files")
            if web_files is not None
            else []
        )
        box_paths = (
            _validate_and_normalize_files(box_files, allowed_root, label="box_files")
            if box_files is not None
            else []
        )
        sort_by_mtime = False

    cfg = _resolve_site_config(clean_site, site_config=site_config, site_config_path=site_config_path)
    drop_threshold = cfg.thresholds.quality_gate_limits.last_day_drop_warn

    resolved_root = Path(store_root) if store_root is not None else DEFAULT_STORE_ROOT
    store_dir = get_store_dir(clean_site, store_root=resolved_root)
    store_dir.mkdir(parents=True, exist_ok=True)

    ts_ingested = datetime.now(timezone.utc).isoformat()
    source_files = [str(p) for p in (web_paths + box_paths)]

    box_daily_path = None
    box_rows_ingested = 0
    box_rows_total = 0
    box_rows_deduped = 0
    unmapped_box_names = []
    all_dates = []

    if box_paths:
        new_box_df = build_box_daily(
            clean_site,
            box_paths,
            site_config=cfg,
            sort_by_mtime=sort_by_mtime,
            ingested_at=ts_ingested,
            allowed_data_root=allowed_root,
        )
        (
            box_daily_path,
            box_rows_ingested,
            box_rows_total,
            box_rows_deduped,
            unmapped_box_names,
            box_dates,
        ) = _merge_and_save_box_daily(
            clean_site, new_box_df, store_dir, resolved_root, drop_threshold
        )
        all_dates.extend(box_dates)

    site_daily_path = None
    site_rows_ingested = 0
    site_rows_total = 0
    site_rows_deduped = 0

    if web_paths:
        new_site_df = build_site_daily(
            clean_site,
            web_paths,
            site_config=cfg,
            sort_by_mtime=sort_by_mtime,
            ingested_at=ts_ingested,
            allowed_data_root=allowed_root,
        )
        (
            site_daily_path,
            site_rows_ingested,
            site_rows_total,
            site_rows_deduped,
            site_dates,
        ) = _merge_and_save_site_daily(
            clean_site, new_site_df, store_dir, resolved_root, drop_threshold
        )
        all_dates.extend(site_dates)

    date_min = min(all_dates) if all_dates else None
    date_max = max(all_dates) if all_dates else None

    return IngestReport(
        site_id=clean_site,
        store_dir=str(store_dir),
        box_daily_path=box_daily_path,
        site_daily_path=site_daily_path,
        box_rows_ingested=box_rows_ingested,
        box_rows_total=box_rows_total,
        box_rows_deduped=box_rows_deduped,
        site_rows_ingested=site_rows_ingested,
        site_rows_total=site_rows_total,
        site_rows_deduped=site_rows_deduped,
        unmapped_box_names=unmapped_box_names,
        date_min=date_min,
        date_max=date_max,
        source_files=source_files,
        transform_applied=False,
        reconciliation_summary=None,
    )
