"""Unstructured raw file inspector (no canonical schema required).

Reads .xlsx/.csv files strictly within ``data_root``, rejects Excel date1904
workbooks, auto-detects header rows / encoding / delimiters, and returns compact
JSON-serializable profiles with at most 5 sample rows per file/sheet.
"""

from __future__ import annotations

import csv
import io
import math
import warnings
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional, Sequence, Union

import numpy as np
import openpyxl
import pandas as pd

from report_agent.data.local_provider import LocalDataProvider
from report_agent.store.ingest import _validate_path_within_root

_SUPPORTED_SUFFIXES = {".xlsx", ".csv"}
_CSV_ENCODINGS = ("utf-8-sig", "utf-8", "cp1258", "latin1")
_CSV_DELIMITERS = (",", ";", "\t")
_HEADER_SCAN_ROWS = 15
_MAX_DISTINCT_CARDINALITY = 50
_MAX_DISTINCT_VALUES = 25
_MAX_SAMPLE_ROWS = 5
_TYPE_INFERENCE_THRESHOLD = 0.9


@dataclass
class RawFileProfile:
    """Compact schema and statistical profile for a single raw file or sheet."""

    file: str
    sheet_name: Optional[str]
    sheet_names: list[str]
    header_row: int
    row_count: int
    columns: list[dict[str, Any]]
    distinct_values: dict[str, list[str]] = field(default_factory=dict)
    numeric_stats: dict[str, dict[str, float]] = field(default_factory=dict)
    sample_rows: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _resolve_root(data_root: Union[Path, str]) -> Path:
    root = Path(data_root).expanduser().resolve()
    return root


def _resolve_target_files(
    allowed_root: Path,
    data_dir: Optional[Union[Path, str]] = None,
    files: Optional[Sequence[Union[Path, str]]] = None,
) -> list[Path]:
    """Validate and resolve input file paths strictly within ``allowed_root``."""
    base_dir = allowed_root
    if data_dir is not None:
        raw_dir = Path(str(data_dir).strip())
        candidate_dir = raw_dir if raw_dir.is_absolute() else allowed_root / raw_dir
        base_dir = _validate_path_within_root(
            candidate_dir,
            allowed_root,
            label="data_dir",
        )
        if not base_dir.is_dir():
            raise FileNotFoundError(f"Thư mục dữ liệu không tồn tại: '{data_dir}'.")

    if files is not None:
        resolved_files: list[Path] = []
        for raw_file in files:
            raw_str = str(raw_file).strip()
            if not raw_str:
                raise ValueError("Đường dẫn file rỗng.")
            candidate = Path(raw_str)
            if not candidate.is_absolute():
                candidate = base_dir / candidate
            resolved = _validate_path_within_root(
                candidate,
                allowed_root,
                label="raw file",
            )
            if not resolved.is_file():
                raise FileNotFoundError(f"Không tìm thấy file: '{raw_file}'.")
            if resolved.suffix.lower() not in _SUPPORTED_SUFFIXES:
                raise ValueError(
                    f"Định dạng file chưa hỗ trợ '{resolved.name}' "
                    f"(chỉ nhận {sorted(_SUPPORTED_SUFFIXES)})."
                )
            resolved_files.append(resolved)
        return resolved_files

    discovered = [
        p
        for p in sorted(base_dir.iterdir())
        if p.is_file()
        and not p.name.startswith("~$")
        and p.suffix.lower() in _SUPPORTED_SUFFIXES
    ]
    return discovered


def _detect_header_row(preview_df: pd.DataFrame) -> int:
    """Return 0-indexed first row with the most non-empty string cells."""
    if preview_df.empty:
        return 0

    best_row = 0
    best_count = -1
    for idx in range(len(preview_df)):
        row_values = preview_df.iloc[idx].tolist()
        non_empty_str_count = sum(
            1
            for val in row_values
            if isinstance(val, str) and val.strip() != ""
        )
        if non_empty_str_count > best_count:
            best_count = non_empty_str_count
            best_row = idx
    return best_row


def _detect_csv_encoding(path: Path) -> tuple[str, str]:
    """Decode CSV bytes trying common encodings in priority order."""
    raw_bytes = path.read_bytes()
    last_error: Optional[Exception] = None
    for enc in _CSV_ENCODINGS:
        try:
            text = raw_bytes.decode(enc)
            return enc, text
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError(
        f"Không thể dò encoding cho file CSV '{path.name}': {last_error}"
    )


def _detect_csv_delimiter(text: str) -> str:
    """Choose the best delimiter among ',', ';', '\\t' from top non-empty lines."""
    sample_lines = [line for line in text.splitlines() if line.strip()][:15]
    if not sample_lines:
        return ","

    best_delim = ","
    best_score = (-1, -1.0)
    for delim in _CSV_DELIMITERS:
        col_counts: list[int] = []
        reader = csv.reader(sample_lines, delimiter=delim)
        for row in reader:
            if row:
                col_counts.append(len(row))
        if not col_counts:
            continue
        max_cols = max(col_counts)
        if max_cols <= 1:
            continue
        # Score by number of columns (most common count) and consistency ratio.
        mode_cols = max(set(col_counts), key=col_counts.count)
        consistency = col_counts.count(mode_cols) / len(col_counts)
        score = (mode_cols, consistency)
        if score > best_score:
            best_score = score
            best_delim = delim
    return best_delim


def _clean_column_names(raw_cols: Sequence[Any]) -> list[str]:
    cleaned: list[str] = []
    seen: dict[str, int] = {}
    for idx, col in enumerate(raw_cols):
        name = "" if col is None or (isinstance(col, float) and math.isnan(col)) else str(col).strip()
        if not name:
            name = f"unnamed_{idx}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 0
        cleaned.append(name)
    return cleaned


def _apply_header_row(raw_df: pd.DataFrame, header_row: int) -> pd.DataFrame:
    """Promote ``header_row`` to column names and return data rows below it."""
    if raw_df.empty or header_row >= len(raw_df):
        return pd.DataFrame()
    col_names = _clean_column_names(raw_df.iloc[header_row].tolist())
    data_df = raw_df.iloc[header_row + 1 :].copy().reset_index(drop=True)
    data_df.columns = col_names
    data_df = data_df.dropna(how="all").reset_index(drop=True)
    return data_df


def _to_json_scalar(val: Any) -> Any:
    """Convert numpy/pandas/datetime scalars and NaN/NaT into clean JSON values."""
    if val is None:
        return None
    if isinstance(val, (pd.Timestamp, datetime, date)):
        if pd.isna(val):
            return None
        return val.isoformat()
    if isinstance(val, (np.bool_, bool)):
        return bool(val)
    if isinstance(val, (np.integer, int)):
        return int(val)
    if isinstance(val, (np.floating, float)):
        fval = float(val)
        if math.isnan(fval) or math.isinf(fval):
            return None
        return fval
    if isinstance(val, str):
        return val
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return str(val)


def _infer_column_type(series: pd.Series) -> str:
    """Infer column type as one of 'string', 'numeric', or 'date_like'."""
    non_null = series.dropna()
    if non_null.empty:
        return "string"

    if pd.api.types.is_datetime64_any_dtype(series):
        return "date_like"

    if pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series):
        return "numeric"

    # Normalize strings for inference
    as_str = non_null.astype(str).str.strip()
    as_str = as_str[as_str != ""]
    if as_str.empty:
        return "string"

    # Check numeric first so pure integer columns aren't misclassified as dates
    parsed_num = pd.to_numeric(as_str, errors="coerce")
    num_ratio = float(parsed_num.notna().mean())
    if num_ratio >= _TYPE_INFERENCE_THRESHOLD:
        return "numeric"

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        parsed_dt = pd.to_datetime(as_str, errors="coerce")
    dt_ratio = float(parsed_dt.notna().mean())
    if dt_ratio >= _TYPE_INFERENCE_THRESHOLD:
        return "date_like"

    return "string"


def _build_profile(
    df: pd.DataFrame,
    *,
    rel_file: str,
    sheet_name: Optional[str],
    sheet_names: list[str],
    header_row: int,
) -> RawFileProfile:
    row_count = int(len(df))
    columns: list[dict[str, Any]] = []
    distinct_values: dict[str, list[str]] = {}
    numeric_stats: dict[str, dict[str, float]] = {}

    for col in df.columns:
        series = df[col]
        # Treat blank strings as null for profiling consistency
        if series.dtype == object or pd.api.types.is_string_dtype(series):
            stripped = series.apply(
                lambda x: None if (x is None or (isinstance(x, float) and math.isnan(x)) or (isinstance(x, str) and x.strip() == "")) else x
            )
        else:
            stripped = series

        null_count = int(stripped.isna().sum())
        null_pct = round((null_count / row_count * 100.0), 2) if row_count > 0 else 0.0
        inferred_type = _infer_column_type(stripped)

        columns.append(
            {
                "name": str(col),
                "inferred_type": inferred_type,
                "null_count": null_count,
                "null_pct": null_pct,
            }
        )

        if inferred_type == "string":
            vals = [str(v).strip() for v in stripped.dropna().tolist() if str(v).strip() != ""]
            unique_vals = list(dict.fromkeys(vals))
            if len(unique_vals) <= _MAX_DISTINCT_CARDINALITY:
                distinct_values[str(col)] = unique_vals[:_MAX_DISTINCT_VALUES]
        elif inferred_type == "numeric":
            num_series = pd.to_numeric(stripped, errors="coerce").dropna()
            if not num_series.empty:
                numeric_stats[str(col)] = {
                    "min": float(num_series.min()),
                    "max": float(num_series.max()),
                    "p50": float(num_series.median()),
                }

    sample_rows: list[dict[str, Any]] = []
    for record in df.head(_MAX_SAMPLE_ROWS).to_dict(orient="records"):
        sample_rows.append({str(k): _to_json_scalar(v) for k, v in record.items()})

    return RawFileProfile(
        file=rel_file,
        sheet_name=sheet_name,
        sheet_names=sheet_names,
        header_row=header_row,
        row_count=row_count,
        columns=columns,
        distinct_values=distinct_values,
        numeric_stats=numeric_stats,
        sample_rows=sample_rows,
    )


def _inspect_xlsx(
    path: Path,
    *,
    rel_file: str,
    sheet_name: Optional[Union[str, int]] = None,
    header_row: Optional[int] = None,
) -> list[RawFileProfile]:
    LocalDataProvider._check_xlsx_1904(path)

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        all_sheet_names = list(wb.sheetnames)
    finally:
        wb.close()

    if sheet_name is None:
        target_sheets: list[str] = all_sheet_names
    elif isinstance(sheet_name, int):
        if sheet_name < 0 or sheet_name >= len(all_sheet_names):
            raise ValueError(
                f"Sheet index {sheet_name} không hợp lệ cho '{rel_file}' "
                f"(có {len(all_sheet_names)} sheet: {all_sheet_names})."
            )
        target_sheets = [all_sheet_names[sheet_name]]
    else:
        if sheet_name not in all_sheet_names:
            raise ValueError(
                f"Không tìm thấy sheet '{sheet_name}' trong '{rel_file}' "
                f"(các sheet hiện có: {all_sheet_names})."
            )
        target_sheets = [sheet_name]

    profiles: list[RawFileProfile] = []
    for sname in target_sheets:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            raw_df = pd.read_excel(
                path,
                sheet_name=sname,
                header=None,
                engine="openpyxl",
            )
        chosen_header = (
            _detect_header_row(raw_df.head(_HEADER_SCAN_ROWS))
            if header_row is None
            else int(header_row)
        )
        data_df = _apply_header_row(raw_df, chosen_header)
        profiles.append(
            _build_profile(
                data_df,
                rel_file=rel_file,
                sheet_name=sname,
                sheet_names=all_sheet_names,
                header_row=chosen_header,
            )
        )
    return profiles


def _inspect_csv(
    path: Path,
    *,
    rel_file: str,
    header_row: Optional[int] = None,
) -> list[RawFileProfile]:
    _, text = _detect_csv_encoding(path)
    delimiter = _detect_csv_delimiter(text)
    raw_df = pd.read_csv(
        io.StringIO(text),
        sep=delimiter,
        header=None,
        dtype=str,
        keep_default_na=True,
    )
    chosen_header = (
        _detect_header_row(raw_df.head(_HEADER_SCAN_ROWS))
        if header_row is None
        else int(header_row)
    )
    data_df = _apply_header_row(raw_df, chosen_header)
    return [
        _build_profile(
            data_df,
            rel_file=rel_file,
            sheet_name=None,
            sheet_names=[],
            header_row=chosen_header,
        )
    ]


def inspect_unstructured_files(
    data_root: Union[Path, str],
    data_dir: Optional[Union[Path, str]] = None,
    files: Optional[Sequence[Union[Path, str]]] = None,
    sheet_name: Optional[Union[str, int]] = None,
    header_row: Optional[int] = None,
) -> dict[str, Any]:
    """Inspect arbitrary .xlsx/.csv raw export files without requiring canonical columns.

    Args:
        data_root: Allowed root directory; all resolved paths must stay inside it.
        data_dir: Optional subdirectory inside ``data_root`` to scan.
        files: Optional explicit list of file paths (relative to ``data_dir`` or
            ``data_root``; or absolute paths inside ``data_root``).
        sheet_name: Optional sheet name or 0-based index for ``.xlsx`` files.
        header_row: Optional 0-based header row index; auto-detected when ``None``.

    Returns:
        Compact JSON-serializable dict containing ``profiles`` (list of
        ``RawFileProfile`` dicts).
    """
    allowed_root = _resolve_root(data_root)
    target_files = _resolve_target_files(allowed_root, data_dir=data_dir, files=files)

    profiles: list[RawFileProfile] = []
    for path in target_files:
        rel_file = path.relative_to(allowed_root).as_posix()
        suffix = path.suffix.lower()
        if suffix == ".xlsx":
            profiles.extend(
                _inspect_xlsx(
                    path,
                    rel_file=rel_file,
                    sheet_name=sheet_name,
                    header_row=header_row,
                )
            )
        elif suffix == ".csv":
            profiles.extend(
                _inspect_csv(
                    path,
                    rel_file=rel_file,
                    header_row=header_row,
                )
            )

    return {
        "file_count": len(target_files),
        "profiles": [p.to_dict() for p in profiles],
    }
