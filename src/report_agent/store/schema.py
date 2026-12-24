"""Schema definitions, dtype coercion helpers, and Pydantic models for the CSV data store."""

from __future__ import annotations

from typing import Any, Optional

import pandas as pd
from pydantic import BaseModel, ConfigDict

BOX_DAILY_COLUMNS: tuple[str, ...] = (
    "site_id",
    "date",
    "device",
    "box_id",
    "box_name_raw",
    "display_name",
    "source_type",
    "group",
    "tier",
    "table_bucket",
    "chart3_group",
    "is_detail",
    "views",
    "user_views",
    "clicks",
    "user_clicks",
    "unique_item_views",
    "unique_item_clicks",
    "sessions",
    "exit_view_rate",
    "click_depth_avg",
    "is_partial_day",
    "source_file_sha",
    "ingested_at",
)

BOX_DAILY_DEDUP_KEY: tuple[str, ...] = ("date", "device", "box_name_raw")

SITE_DAILY_COLUMNS: tuple[str, ...] = (
    "site_id",
    "date",
    "device",
    "pageviews",
    "users",
    "new_users",
    "continue_users",
    "sessions",
    "duration_sec",
    "user_click",
    "is_partial_day",
    "source_file_sha",
    "ingested_at",
)

SITE_DAILY_DEDUP_KEY: tuple[str, ...] = ("date", "device")

_BOX_STRING_COLS: tuple[str, ...] = (
    "site_id",
    "date",
    "device",
    "box_id",
    "box_name_raw",
    "display_name",
    "source_type",
    "group",
    "table_bucket",
    "chart3_group",
    "source_file_sha",
    "ingested_at",
)

_BOX_FLOAT_COLS: tuple[str, ...] = (
    "views",
    "user_views",
    "clicks",
    "user_clicks",
    "unique_item_views",
    "unique_item_clicks",
    "sessions",
    "exit_view_rate",
    "click_depth_avg",
)

_BOX_BOOL_COLS: tuple[str, ...] = ("is_detail", "is_partial_day")

_SITE_STRING_COLS: tuple[str, ...] = (
    "site_id",
    "date",
    "device",
    "source_file_sha",
    "ingested_at",
)

_SITE_FLOAT_COLS: tuple[str, ...] = (
    "pageviews",
    "users",
    "new_users",
    "continue_users",
    "sessions",
    "duration_sec",
    "user_click",
)

_SITE_BOOL_COLS: tuple[str, ...] = ("is_partial_day",)

BOX_DAILY_CSV_DTYPES: dict[str, str] = {col: "string" for col in _BOX_STRING_COLS}
SITE_DAILY_CSV_DTYPES: dict[str, str] = {col: "string" for col in _SITE_STRING_COLS}


def _to_bool_series(series: pd.Series) -> pd.Series:
    """Safely convert boolean/string/numeric CSV values to strict bool."""
    if pd.api.types.is_bool_dtype(series):
        return series.fillna(False).astype(bool)

    def _parse(val: object) -> bool:
        if pd.isna(val):
            return False
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        text = str(val).strip().lower()
        return text in {"true", "1", "yes", "y", "t"}

    return series.map(_parse).astype(bool)


def coerce_box_daily_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure canonical column order and dtypes for box_daily DataFrames."""
    out = df.copy()
    for col in BOX_DAILY_COLUMNS:
        if col not in out.columns:
            out[col] = pd.NA

    out = out.loc[:, list(BOX_DAILY_COLUMNS)]

    for col in _BOX_STRING_COLS:
        out[col] = out[col].astype("string")

    out["tier"] = pd.to_numeric(out["tier"], errors="coerce").astype("Int64")

    for col in _BOX_FLOAT_COLS:
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")

    for col in _BOX_BOOL_COLS:
        out[col] = _to_bool_series(out[col])

    return out


def coerce_site_daily_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure canonical column order and dtypes for site_daily DataFrames."""
    out = df.copy()
    for col in SITE_DAILY_COLUMNS:
        if col not in out.columns:
            out[col] = pd.NA

    out = out.loc[:, list(SITE_DAILY_COLUMNS)]

    for col in _SITE_STRING_COLS:
        out[col] = out[col].astype("string")

    for col in _SITE_FLOAT_COLS:
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")

    for col in _SITE_BOOL_COLS:
        out[col] = _to_bool_series(out[col])

    return out


class IngestReport(BaseModel):
    """Summary returned after ingesting raw exports into the CSV store."""

    model_config = ConfigDict(extra="forbid")

    site_id: str
    store_dir: str
    box_daily_path: Optional[str] = None
    site_daily_path: Optional[str] = None
    box_rows_ingested: int = 0
    box_rows_total: int = 0
    box_rows_deduped: int = 0
    site_rows_ingested: int = 0
    site_rows_total: int = 0
    site_rows_deduped: int = 0
    unmapped_box_names: list[str] = []
    date_min: Optional[str] = None
    date_max: Optional[str] = None
    source_files: list[str] = []
    transform_applied: bool = False
    reconciliation_summary: Optional[dict[str, Any]] = None


class StoreCoverage(BaseModel):
    """Date coverage and row summary for a site's CSV store."""

    model_config = ConfigDict(extra="forbid")

    site_id: str
    has_box_daily: bool = False
    has_site_daily: bool = False
    box_min_date: Optional[str] = None
    box_max_date: Optional[str] = None
    box_days: int = 0
    box_missing_dates: list[str] = []
    site_min_date: Optional[str] = None
    site_max_date: Optional[str] = None
    site_days: int = 0
    site_missing_dates: list[str] = []
    devices: list[str] = []
    box_row_count: int = 0
    site_row_count: int = 0
    unmapped_box_count: int = 0
