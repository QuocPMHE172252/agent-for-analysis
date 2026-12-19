"""Idempotent CSV ingestion reusing LocalDataProvider parsers and BoxRegistryClassifier."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional, Sequence, Union

import numpy as np
import pandas as pd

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

_DEFAULT_SITES_DIR = Path(__file__).resolve().parents[3] / "knowledge" / "sites"


def _resolve_site_config(
    site_id: str,
    *,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
) -> SiteConfig:
    if site_config is not None:
        return site_config
    cfg_path = Path(site_config_path) if site_config_path is not None else (_DEFAULT_SITES_DIR / f"{site_id}.yaml")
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


def build_box_daily(
    site_id: str,
    files: Union[Path, str, Sequence[Union[Path, str]]],
    *,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
    sort_by_mtime: bool = False,
    ingested_at: Optional[str] = None,
) -> pd.DataFrame:
    """Build a normalized box_daily DataFrame from raw Box Rec export files.

    Reuses `_read_and_normalize_raw_tables`, `BoxRegistryClassifier`, and
    `build_detail_mask` from `local_provider.py`. Does not require 14 days
    and never drops unmapped boxes (sets `box_id='unmapped'`).
    """
    cfg = _resolve_site_config(site_id, site_config=site_config, site_config_path=site_config_path)
    paths = LocalDataProvider._normalize_paths(files)
    raw_df = _read_raw_with_sha(paths, "box", sort_by_mtime=sort_by_mtime)

    if raw_df.empty:
        return coerce_box_daily_dtypes(pd.DataFrame())

    allowed = _allowed_domains(cfg, site_id)
    work = raw_df[raw_df["Domain"].isin(allowed) & raw_df["Type"].isin(["pc", "mob"])].copy()
    if work.empty:
        return coerce_box_daily_dtypes(pd.DataFrame())

    # Normalize numeric columns and match LocalDataProvider Gates #4/#5 NaN fill semantics
    for col in ("Total View", "Total User View", "Total Click", "Total User Click"):
        work[col] = pd.to_numeric(work[col], errors="coerce").fillna(0.0).astype("float64")

    classifier = BoxRegistryClassifier(cfg)
    work = classifier.partition_dataframe(work)
    detail_mask = build_detail_mask(work, cfg)

    box_by_id = {b.box_id: b for b in cfg.registry.boxes}
    pc_tier_by_box_id: dict[str, int] = {}
    if cfg.ui_layout.pc.status == "verified":
        for tier_def in cfg.ui_layout.pc.tiers:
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
            "site_id": site_id,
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
        out, cfg.thresholds.quality_gate_limits.last_day_drop_warn
    )
    out = out.sort_values(list(BOX_DAILY_DEDUP_KEY)).reset_index(drop=True)
    return coerce_box_daily_dtypes(out)


def build_site_daily(
    site_id: str,
    files: Union[Path, str, Sequence[Union[Path, str]]],
    *,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
    sort_by_mtime: bool = False,
    ingested_at: Optional[str] = None,
) -> pd.DataFrame:
    """Build a normalized site_daily DataFrame from raw Website Overview export files."""
    cfg = _resolve_site_config(site_id, site_config=site_config, site_config_path=site_config_path)
    paths = LocalDataProvider._normalize_paths(files)
    raw_df = _read_raw_with_sha(paths, "web", sort_by_mtime=sort_by_mtime)

    if raw_df.empty:
        return coerce_site_daily_dtypes(pd.DataFrame())

    allowed = _allowed_domains(cfg, site_id)
    work = raw_df[raw_df["Domain"].isin(allowed) & raw_df["Type"].isin(["pc", "mob", "others"])].copy()
    if work.empty:
        return coerce_site_daily_dtypes(pd.DataFrame())

    ts_ingested = ingested_at or datetime.now(timezone.utc).isoformat()
    out = pd.DataFrame(
        {
            "site_id": site_id,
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
        out, cfg.thresholds.quality_gate_limits.last_day_drop_warn
    )
    out = out.sort_values(list(SITE_DAILY_DEDUP_KEY)).reset_index(drop=True)
    return coerce_site_daily_dtypes(out)


def ingest_to_csv(
    site_id: str,
    *,
    data_dir: Optional[Union[Path, str]] = None,
    web_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
    box_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
    store_root: Optional[Union[Path, str]] = None,
    site_config: Optional[SiteConfig] = None,
    site_config_path: Optional[Union[Path, str]] = None,
) -> IngestReport:
    """Ingest raw Website and/or Box Rec files into data/store/<site_id>/*.csv (idempotent)."""
    if data_dir is not None and (web_files is not None or box_files is not None):
        raise ValueError("Chỉ truyền data_dir HOẶC (web_files / box_files), không truyền cả hai.")
    if data_dir is None and web_files is None and box_files is None:
        raise ValueError("Phải truyền data_dir hoặc ít nhất một trong web_files / box_files.")

    cfg = _resolve_site_config(site_id, site_config=site_config, site_config_path=site_config_path)
    drop_threshold = cfg.thresholds.quality_gate_limits.last_day_drop_warn

    if data_dir is not None:
        web_paths, box_paths = LocalDataProvider._discover_in_dir(Path(data_dir))
        sort_by_mtime = True
    else:
        web_paths = LocalDataProvider._normalize_paths(web_files) if web_files is not None else []
        box_paths = LocalDataProvider._normalize_paths(box_files) if box_files is not None else []
        sort_by_mtime = False

    resolved_root = Path(store_root) if store_root is not None else DEFAULT_STORE_ROOT
    store_dir = get_store_dir(site_id, store_root=resolved_root)
    store_dir.mkdir(parents=True, exist_ok=True)

    ts_ingested = datetime.now(timezone.utc).isoformat()
    source_files = [str(p) for p in (web_paths + box_paths)]

    box_daily_path: Optional[str] = None
    box_rows_ingested = 0
    box_rows_total = 0
    box_rows_deduped = 0
    unmapped_box_names: list[str] = []
    all_dates: list[str] = []

    if box_paths:
        target_box_path = store_dir / "box_daily.csv"
        new_box_df = build_box_daily(
            site_id,
            box_paths,
            site_config=cfg,
            sort_by_mtime=sort_by_mtime,
            ingested_at=ts_ingested,
        )
        box_rows_ingested = int(len(new_box_df))

        if target_box_path.exists():
            existing_box_df = load_box_daily(site_id, store_root=resolved_root)
            combined_box = pd.concat([existing_box_df, new_box_df], ignore_index=True)
            before_dedup = len(combined_box)
            merged_box = combined_box.drop_duplicates(
                subset=list(BOX_DAILY_DEDUP_KEY), keep="last"
            ).reset_index(drop=True)
            box_rows_deduped = int(before_dedup - len(merged_box))
        else:
            merged_box = new_box_df.copy()

        merged_box = coerce_box_daily_dtypes(merged_box)
        merged_box["is_partial_day"] = _mark_partial_day_box(merged_box, drop_threshold)
        merged_box = merged_box.sort_values(list(BOX_DAILY_DEDUP_KEY)).reset_index(drop=True)
        merged_box.to_csv(target_box_path, index=False, encoding="utf-8")

        box_daily_path = str(target_box_path)
        box_rows_total = int(len(merged_box))
        if not merged_box.empty:
            all_dates.extend(merged_box["date"].dropna().astype(str).tolist())
            unmapped_box_names = sorted(
                merged_box.loc[merged_box["box_id"] == "unmapped", "box_name_raw"]
                .dropna()
                .astype(str)
                .unique()
                .tolist()
            )

    site_daily_path: Optional[str] = None
    site_rows_ingested = 0
    site_rows_total = 0
    site_rows_deduped = 0

    if web_paths:
        target_site_path = store_dir / "site_daily.csv"
        new_site_df = build_site_daily(
            site_id,
            web_paths,
            site_config=cfg,
            sort_by_mtime=sort_by_mtime,
            ingested_at=ts_ingested,
        )
        site_rows_ingested = int(len(new_site_df))

        if target_site_path.exists():
            existing_site_df = load_site_daily(site_id, store_root=resolved_root)
            combined_site = pd.concat([existing_site_df, new_site_df], ignore_index=True)
            before_dedup = len(combined_site)
            merged_site = combined_site.drop_duplicates(
                subset=list(SITE_DAILY_DEDUP_KEY), keep="last"
            ).reset_index(drop=True)
            site_rows_deduped = int(before_dedup - len(merged_site))
        else:
            merged_site = new_site_df.copy()

        merged_site = coerce_site_daily_dtypes(merged_site)
        merged_site["is_partial_day"] = _mark_partial_day_site(merged_site, drop_threshold)
        merged_site = merged_site.sort_values(list(SITE_DAILY_DEDUP_KEY)).reset_index(drop=True)
        merged_site.to_csv(target_site_path, index=False, encoding="utf-8")

        site_daily_path = str(target_site_path)
        site_rows_total = int(len(merged_site))
        if not merged_site.empty:
            all_dates.extend(merged_site["date"].dropna().astype(str).tolist())

    date_min = min(all_dates) if all_dates else None
    date_max = max(all_dates) if all_dates else None

    return IngestReport(
        site_id=site_id,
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
    )
