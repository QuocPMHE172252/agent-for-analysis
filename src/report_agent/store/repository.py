"""Repository helpers for reading CSV store tables and computing coverage."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Optional, Sequence, Union

import pandas as pd

from report_agent.store.schema import (
    BOX_DAILY_COLUMNS,
    BOX_DAILY_CSV_DTYPES,
    SITE_DAILY_COLUMNS,
    SITE_DAILY_CSV_DTYPES,
    StoreCoverage,
    coerce_box_daily_dtypes,
    coerce_site_daily_dtypes,
)

DEFAULT_STORE_ROOT = Path(__file__).resolve().parents[3] / "data" / "store"


def get_store_dir(site_id: str, store_root: Optional[Union[Path, str]] = None) -> Path:
    """Return the store directory path for a given site."""
    root = Path(store_root) if store_root is not None else DEFAULT_STORE_ROOT
    return root / site_id


def _normalize_date_str(val: Union[str, date]) -> str:
    if isinstance(val, date):
        return val.isoformat()
    text = str(val).strip()
    # Validate ISO YYYY-MM-DD format
    return date.fromisoformat(text).isoformat()


def _compute_date_stats(date_values: pd.Series) -> tuple[Optional[str], Optional[str], int, list[str]]:
    if date_values.empty:
        return None, None, 0, []
    present = sorted({date.fromisoformat(str(v)) for v in date_values.dropna().tolist()})
    if not present:
        return None, None, 0, []
    min_d = present[0]
    max_d = present[-1]
    present_set = set(present)
    missing: list[str] = []
    cur = min_d
    while cur <= max_d:
        if cur not in present_set:
            missing.append(cur.isoformat())
        cur += timedelta(days=1)
    return min_d.isoformat(), max_d.isoformat(), len(present), missing


def load_box_daily(
    site_id: str,
    *,
    date_from: Optional[Union[str, date]] = None,
    date_to: Optional[Union[str, date]] = None,
    devices: Optional[Sequence[str]] = None,
    box_ids: Optional[Sequence[str]] = None,
    detail_only: bool = False,
    store_root: Optional[Union[Path, str]] = None,
) -> pd.DataFrame:
    """Load box_daily.csv for a site with optional date/device/box filtering."""
    csv_path = get_store_dir(site_id, store_root=store_root) / "box_daily.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"Không tìm thấy kho box_daily: {csv_path}")

    df = pd.read_csv(csv_path, encoding="utf-8", dtype=BOX_DAILY_CSV_DTYPES)
    df = coerce_box_daily_dtypes(df)

    if df.empty:
        return pd.DataFrame(columns=list(BOX_DAILY_COLUMNS))

    if date_from is not None:
        d_from = _normalize_date_str(date_from)
        df = df[df["date"] >= d_from]
    if date_to is not None:
        d_to = _normalize_date_str(date_to)
        df = df[df["date"] <= d_to]
    if devices is not None:
        allowed = {str(d).strip() for d in devices}
        df = df[df["device"].isin(allowed)]
    if box_ids is not None:
        allowed_boxes = {str(b).strip() for b in box_ids}
        df = df[df["box_id"].isin(allowed_boxes)]
    if detail_only:
        df = df[df["is_detail"]]

    return df.reset_index(drop=True)


def load_site_daily(
    site_id: str,
    *,
    date_from: Optional[Union[str, date]] = None,
    date_to: Optional[Union[str, date]] = None,
    devices: Optional[Sequence[str]] = None,
    include_others: bool = True,
    store_root: Optional[Union[Path, str]] = None,
) -> pd.DataFrame:
    """Load site_daily.csv for a site with optional date/device filtering."""
    csv_path = get_store_dir(site_id, store_root=store_root) / "site_daily.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"Không tìm thấy kho site_daily: {csv_path}")

    df = pd.read_csv(csv_path, encoding="utf-8", dtype=SITE_DAILY_CSV_DTYPES)
    df = coerce_site_daily_dtypes(df)

    if df.empty:
        return pd.DataFrame(columns=list(SITE_DAILY_COLUMNS))

    if date_from is not None:
        d_from = _normalize_date_str(date_from)
        df = df[df["date"] >= d_from]
    if date_to is not None:
        d_to = _normalize_date_str(date_to)
        df = df[df["date"] <= d_to]
    if devices is not None:
        allowed = {str(d).strip() for d in devices}
        df = df[df["device"].isin(allowed)]
    elif not include_others:
        df = df[df["device"] != "others"]

    return df.reset_index(drop=True)


def get_coverage(
    site_id: str,
    *,
    store_root: Optional[Union[Path, str]] = None,
) -> StoreCoverage:
    """Inspect coverage and basic stats for a site's CSV store."""
    store_dir = get_store_dir(site_id, store_root=store_root)
    box_path = store_dir / "box_daily.csv"
    site_path = store_dir / "site_daily.csv"

    has_box = box_path.exists()
    has_site = site_path.exists()

    devices_set: set[str] = set()

    box_min: Optional[str] = None
    box_max: Optional[str] = None
    box_days = 0
    box_missing: list[str] = []
    box_row_count = 0
    unmapped_box_count = 0

    if has_box:
        box_df = load_box_daily(site_id, store_root=store_root)
        box_row_count = int(len(box_df))
        if not box_df.empty:
            box_min, box_max, box_days, box_missing = _compute_date_stats(box_df["date"])
            devices_set.update(str(d) for d in box_df["device"].dropna().unique().tolist())
            unmapped_box_count = int(
                box_df.loc[box_df["box_id"] == "unmapped", "box_name_raw"].nunique()
            )

    site_min: Optional[str] = None
    site_max: Optional[str] = None
    site_days = 0
    site_missing: list[str] = []
    site_row_count = 0

    if has_site:
        site_df = load_site_daily(site_id, store_root=store_root)
        site_row_count = int(len(site_df))
        if not site_df.empty:
            site_min, site_max, site_days, site_missing = _compute_date_stats(site_df["date"])
            devices_set.update(str(d) for d in site_df["device"].dropna().unique().tolist())

    return StoreCoverage(
        site_id=site_id,
        has_box_daily=has_box,
        has_site_daily=has_site,
        box_min_date=box_min,
        box_max_date=box_max,
        box_days=box_days,
        box_missing_dates=box_missing,
        site_min_date=site_min,
        site_max_date=site_max,
        site_days=site_days,
        site_missing_dates=site_missing,
        devices=sorted(devices_set),
        box_row_count=box_row_count,
        site_row_count=site_row_count,
        unmapped_box_count=unmapped_box_count,
    )
