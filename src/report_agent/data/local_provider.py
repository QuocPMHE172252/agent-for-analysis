"""LocalDataProvider (.xlsx / .csv) with Date hardening, Single Box Registry, and 8 Quality Gates."""

from __future__ import annotations

import difflib
import hashlib
import re
import warnings
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Literal, Optional, Sequence, Union

import numpy as np
import pandas as pd
import yaml

from report_agent.data.base import DataProvider, LoadedDataset
from report_agent.period import infer_date_coverage, resolve_period
from report_agent.schemas import (
    BoxNanStats,
    BucketSummary,
    DataQualityReport,
    DateCoverage,
    DeckSpec,
    PeriodWindow,
    QualityIssue,
    SiteConfig,
    SourceFileInfo,
)

_MIN_VALID_DATE = date(2020, 1, 1)
_MAX_VALID_DATE = date(2035, 12, 31)
_EXCEL_1899_ORIGIN = date(1899, 12, 30)

_WEB_REQUIRED_COLS = ["Date", "Domain", "Type", "Total User", "Pageview", "Duration"]
_WEB_OPTIONAL_COLS = ["New User", "Continue User", "Session", "User Click"]

_BOX_REQUIRED_COLS = [
    "Date",
    "Domain",
    "Box Name",
    "Type",
    "Total View",
    "Total User View",
    "Total Click",
    "Total User Click",
    "Exit View Rate",
    "Click Depth Avg",
]
_BOX_OPTIONAL_COLS = [
    "Total Unique Item View",
    "Total Unique Item Click",
    "Total Session",
    "Exit Rate",
    "View Rate",
    "Block View",
    "Timestamp",
    "Tor",
    "User Click Any Rec",
]

_COLUMN_ALIASES: dict[str, str] = {
    "date": "Date",
    "ngay": "Date",
    "domain": "Domain",
    "site": "Domain",
    "type": "Type",
    "device": "Type",
    "platform": "Type",
    "total user": "Total User",
    "total_user": "Total User",
    "users": "Total User",
    "new user": "New User",
    "new_user": "New User",
    "continue user": "Continue User",
    "continue_user": "Continue User",
    "pageview": "Pageview",
    "pageviews": "Pageview",
    "page_view": "Pageview",
    "session": "Session",
    "sessions": "Session",
    "duration": "Duration",
    "avg_duration": "Duration",
    "user click": "User Click",
    "user_click": "User Click",
    "box name": "Box Name",
    "box_name": "Box Name",
    "box": "Box Name",
    "total view": "Total View",
    "total_view": "Total View",
    "views": "Total View",
    "total user view": "Total User View",
    "total_user_view": "Total User View",
    "user view": "Total User View",
    "user_view": "Total User View",
    "total click": "Total Click",
    "total_click": "Total Click",
    "clicks": "Total Click",
    "total user click": "Total User Click",
    "total_user_click": "Total User Click",
    "user click rec": "Total User Click",
    "total unique item view": "Total Unique Item View",
    "total unique item click": "Total Unique Item Click",
    "total session": "Total Session",
    "exit rate": "Exit Rate",
    "view rate": "View Rate",
    "block view": "Block View",
    "timestamp": "Timestamp",
    "tor": "Tor",
    "user click any rec": "User Click Any Rec",
    "user_click_any_rec": "User Click Any Rec",
    "exit view rate": "Exit View Rate",
    "exit_view_rate": "Exit View Rate",
    "click depth avg": "Click Depth Avg",
    "click_depth_avg": "Click Depth Avg",
}


class DataQualityError(ValueError):
    """Raised when one or more blocking (FAIL) Data Quality Gates trigger."""

    def __init__(self, report: DataQualityReport) -> None:
        self.report = report
        fails = [f"[Gate #{i.gate}:{i.code}] {i.message}" for i in report.issues if i.severity == "FAIL"]
        summary = "; ".join(fails) if fails else "Data Quality Gate failed."
        super().__init__(summary)


def load_site_config(path: Union[str, Path]) -> SiteConfig:
    """Load and validate a site YAML configuration against SiteConfig."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return SiteConfig.model_validate(raw)


def load_slide_spec(path: Union[str, Path]) -> DeckSpec:
    """Load and validate slide_spec.yaml against DeckSpec."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return DeckSpec.model_validate(raw)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class BoxRegistryClassifier:
    """Single Box Registry compiler enforcing 1-to-1 anchored regex partitioning."""

    def __init__(self, site_config: SiteConfig) -> None:
        self.config = site_config
        reg = site_config.registry

        self._device_rules: dict[str, list[tuple[re.Pattern[str], str, str, str]]] = {"pc": [], "mob": []}
        for dev in ("pc", "mob"):
            for box in reg.boxes:
                patterns = box.pc_patterns if dev == "pc" else box.mob_patterns
                for pat in patterns:
                    self._device_rules[dev].append(
                        (re.compile(pat), box.table_bucket, box.chart3_group, f"box:{box.box_id}")
                    )
            cd_patterns = reg.cross_device_known.pc_patterns if dev == "pc" else reg.cross_device_known.mob_patterns
            for pat in cd_patterns:
                self._device_rules[dev].append(
                    (
                        re.compile(pat),
                        reg.cross_device_known.table_bucket,
                        reg.cross_device_known.chart3_group,
                        "cross_device_known",
                    )
                )
            for special in reg.special_unmapped_detail:
                self._device_rules[dev].append(
                    (
                        re.compile(special.pattern),
                        special.table_bucket,
                        special.chart3_group,
                        "special_unmapped_detail",
                    )
                )

        self._home_re = re.compile(reg.chart3_prefixes.home_pattern)
        self._cate_re = re.compile(reg.chart3_prefixes.category_pattern)
        self._detail_re = re.compile(reg.chart3_prefixes.detail_pattern)
        self._detail_aux_re = re.compile(reg.chart3_prefixes.detail_aux_fallback_pattern)
        self._labels = reg.chart3_prefixes.labels

    def classify(self, box_name: str, device: str) -> tuple[str, str]:
        """Classify a single (box_name, device) into (table_bucket, chart3_group)."""
        if device not in self._device_rules:
            raise ValueError(f"Unsupported device for BoxRegistryClassifier: {device!r}")

        matches: list[tuple[str, str, str]] = []
        for regex, t_bucket, c3_group, rule_name in self._device_rules[device]:
            if regex.match(box_name):
                matches.append((t_bucket, c3_group, rule_name))

        if len(matches) > 1:
            rule_names = [m[2] for m in matches]
            raise ValueError(
                f"Phân hoạch Registry bị chồng lấn cho box '{box_name}' ({device}): khớp {rule_names}"
            )
        if len(matches) == 1:
            return matches[0][0], matches[0][1]

        if self._home_re.match(box_name):
            return "non_detail_home", self._labels["home"]
        if self._cate_re.match(box_name):
            return "non_detail_category", self._labels["category"]
        if self._detail_re.match(box_name):
            c3 = (
                self._labels["detail_aux"]
                if self._detail_aux_re.match(box_name)
                else self._labels["detail_rec"]
            )
            return "unmapped_detail", c3
        return "non_detail_other", self._labels["other_site"]

    def partition_dataframe(self, df_box: pd.DataFrame) -> pd.DataFrame:
        """Assign table_bucket and chart3_group to every row and verify 1-to-1 integrity."""
        out = df_box.copy()
        buckets: list[str] = []
        c3_groups: list[str] = []
        for bn, dev in zip(out["Box Name"].astype(str), out["Type"].astype(str)):
            tb, c3 = self.classify(bn, dev)
            buckets.append(tb)
            c3_groups.append(c3)
        out["table_bucket"] = buckets
        out["chart3_group"] = c3_groups
        if len(out) != len(df_box) or out["table_bucket"].isna().any() or out["chart3_group"].isna().any():
            raise ValueError("Phân hoạch Registry làm sai lệch số dòng hoặc tạo giá trị null.")
        return out


def build_detail_mask(box_df: pd.DataFrame, site_config: SiteConfig) -> pd.Series:
    """Return a boolean mask selecting rows matching site_config.registry.chart3_prefixes.detail_pattern."""
    if box_df.empty:
        return pd.Series(dtype=bool, index=box_df.index)
    rx = re.compile(site_config.registry.chart3_prefixes.detail_pattern)
    return box_df["Box Name"].astype(str).map(lambda s: bool(rx.match(s))).astype(bool)


class LocalDataProvider(DataProvider):
    """Loads local Metabase .xlsx/.csv exports and enforces all 8 Data Quality Gates."""

    def __init__(
        self,
        site_config: SiteConfig,
        *,
        web_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
        box_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
        data_dir: Optional[Union[Path, str]] = None,
    ) -> None:
        self.site_config = site_config
        self.classifier = BoxRegistryClassifier(site_config)

        if data_dir is not None and (web_files is not None or box_files is not None):
            raise ValueError("Chỉ truyền data_dir HOẶC (web_files + box_files), không truyền cả hai.")

        if data_dir is not None:
            self.web_paths, self.box_paths = self._discover_in_dir(Path(data_dir))
            self._sort_by_mtime = True
        else:
            if web_files is None or box_files is None:
                raise ValueError("Phải truyền đủ web_files và box_files (hoặc truyền data_dir).")
            self.web_paths = self._normalize_paths(web_files)
            self.box_paths = self._normalize_paths(box_files)
            self._sort_by_mtime = False

    @staticmethod
    def _normalize_paths(files: Union[Path, str, Sequence[Union[Path, str]]]) -> list[Path]:
        if isinstance(files, (Path, str)):
            paths = [Path(files)]
        else:
            paths = [Path(p) for p in files]
        if not paths:
            raise ValueError("Danh sách file đầu vào rỗng.")
        for p in paths:
            if not p.exists():
                raise FileNotFoundError(f"Không tìm thấy file dữ liệu: {p}")
        return paths

    @staticmethod
    def _discover_in_dir(data_dir: Path) -> tuple[list[Path], list[Path]]:
        if not data_dir.exists():
            raise FileNotFoundError(f"Không tìm thấy thư mục dữ liệu: {data_dir}")
        candidates = sorted(
            [p for p in data_dir.iterdir() if p.is_file() and p.suffix.lower() in {".xlsx", ".csv"}],
            key=lambda p: p.stat().st_mtime,
        )
        web_paths = [p for p in candidates if "website" in p.name.lower()]
        box_paths = [p for p in candidates if "box_rec" in p.name.lower() or "box" in p.name.lower()]
        box_paths = [p for p in box_paths if p not in web_paths]
        if not web_paths or not box_paths:
            raise FileNotFoundError(
                f"Không tìm thấy đủ cặp file website & box_rec (.xlsx/.csv) trong {data_dir}."
            )
        return web_paths, box_paths

    # ------------------------------------------------------------------
    # Reading & Gate #1 / #2 helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _check_xlsx_1904(path: Path) -> None:
        try:
            with zipfile.ZipFile(path) as zf:
                if "xl/workbook.xml" not in zf.namelist():
                    return
                root = ET.fromstring(zf.read("xl/workbook.xml"))
                ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                wb_pr = root.find(".//s:workbookPr", ns)
                if wb_pr is None:
                    wb_pr = root.find(".//workbookPr")
                if wb_pr is not None:
                    val = str(wb_pr.attrib.get("date1904", "")).strip().lower()
                    if val in {"1", "true"}:
                        raise ValueError(
                            f"File '{path.name}' dùng hệ ngày Excel 1904 (date1904={val!r}), "
                            "bị chặn theo Gate #2 để tránh lệch 4 năm (1,462 ngày)."
                        )
        except zipfile.BadZipFile as exc:
            raise ValueError(f"File Excel không hợp lệ '{path.name}': {exc}") from exc

    @staticmethod
    def _read_single_file(path: Path) -> pd.DataFrame:
        suffix = path.suffix.lower()
        if suffix == ".xlsx":
            LocalDataProvider._check_xlsx_1904(path)
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message="Workbook contains no default style.*",
                    category=UserWarning,
                )
                # MUST use default read_only=False because Metabase exports have broken dimension metadata.
                df = pd.read_excel(path, engine="openpyxl")
        elif suffix == ".csv":
            df = pd.read_csv(path, encoding="utf-8-sig")
            for col in df.columns:
                if df[col].dtype == object:
                    stripped = df[col].astype(str).str.strip()
                    # Only strip commas on stringified thousands-formatted numbers
                    looks_numeric = stripped.str.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$", na=False)
                    if looks_numeric.any():
                        cleaned = df[col].where(~looks_numeric, stripped.str.replace(",", "", regex=False))
                        try:
                            df[col] = pd.to_numeric(cleaned)
                        except (ValueError, TypeError):
                            pass
        else:
            raise ValueError(f"Định dạng file không được hỗ trợ: {path.name} (chỉ hỗ trợ .xlsx/.csv).")
        return df

    @staticmethod
    def _normalize_and_check_schema(
        df: pd.DataFrame,
        required_cols: list[str],
        table_label: str,
        issues: list[QualityIssue],
    ) -> pd.DataFrame:
        all_known = required_cols + (_WEB_OPTIONAL_COLS if table_label == "Website" else _BOX_OPTIONAL_COLS)
        renamed: dict[str, str] = {}
        seen_targets: set[str] = set()
        for raw_col in df.columns:
            trimmed = str(raw_col).strip()
            canonical = _COLUMN_ALIASES.get(trimmed.lower(), trimmed)
            if canonical in seen_targets and canonical != trimmed:
                continue
            renamed[raw_col] = canonical
            seen_targets.add(canonical)
        df = df.rename(columns=renamed)

        missing = [c for c in required_cols if c not in df.columns]
        if missing:
            suggestions: dict[str, list[str]] = {}
            available = [str(c) for c in df.columns]
            for m in missing:
                suggestions[m] = difflib.get_close_matches(m, available, n=3, cutoff=0.45)
            sug_str = "; ".join(
                f"{m} (gợi ý: {', '.join(suggestions[m]) or 'không có'})" for m in missing
            )
            issues.append(
                QualityIssue(
                    gate=1,
                    severity="FAIL",
                    code="MISSING_REQUIRED_COLUMNS",
                    message=f"Bảng {table_label} thiếu cột bắt buộc: {sug_str}.",
                    details={"table": table_label, "missing": missing, "suggestions": suggestions},
                )
            )
        return df

    @staticmethod
    def _parse_single_date(val: Any) -> date:
        if pd.isna(val):
            raise ValueError("Giá trị Date bị null/NaN.")
        if isinstance(val, pd.Timestamp):
            if val.tzinfo is not None:
                return val.tz_convert("Asia/Ho_Chi_Minh").date()
            return val.date()
        if isinstance(val, datetime):
            if val.tzinfo is not None:
                return val.astimezone(timezone(timedelta(hours=7))).date()
            return val.date()
        if isinstance(val, date):
            return val

        if isinstance(val, (int, float, np.integer, np.floating)):
            if isinstance(val, (float, np.floating)) and not float(val).is_integer():
                num_f = float(val)
                if 40000 <= num_f <= 55000:
                    return _EXCEL_1899_ORIGIN + timedelta(days=int(num_f))
                raise ValueError(f"Số thực Date không hợp lệ: {val!r}")
            num = int(val)
            if 40000 <= num <= 55000:
                return _EXCEL_1899_ORIGIN + timedelta(days=num)
            if 20200101 <= num <= 20351231:
                return datetime.strptime(str(num), "%Y%m%d").date()
            raise ValueError(
                f"Số nguyên Date={num} nằm ngoài miền Excel serial [40000..55000] và YYYYMMDD [20200101..20351231]."
            )

        s = str(val).strip()
        if re.fullmatch(r"\d{5}", s):
            num = int(s)
            if 40000 <= num <= 55000:
                return _EXCEL_1899_ORIGIN + timedelta(days=num)
        if re.fullmatch(r"\d{8}", s):
            num = int(s)
            if 20200101 <= num <= 20351231:
                return datetime.strptime(s, "%Y%m%d").date()
            raise ValueError(f"Chuỗi YYYYMMDD ngoài miền hợp lệ [2020..2035]: {s!r}")
        if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", s):
            return datetime.strptime(s, "%d/%m/%Y").date()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return date.fromisoformat(s)

        # ISO datetime with optional tz (e.g., 2026-11-02T10:15:00+07:00 or ...Z)
        try:
            iso_s = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso_s)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone(timedelta(hours=7)))
            return dt.date()
        except Exception as exc:
            raise ValueError(f"Không thể parse Date={val!r}: {exc}") from exc

    def _parse_and_harden_dates(
        self,
        df: pd.DataFrame,
        table_label: str,
        issues: list[QualityIssue],
    ) -> pd.DataFrame:
        parsed: list[date] = []
        for idx, raw_val in enumerate(df["Date"].tolist()):
            try:
                d = self._parse_single_date(raw_val)
            except ValueError as exc:
                issues.append(
                    QualityIssue(
                        gate=2,
                        severity="FAIL",
                        code="DATE_PARSE_ERROR",
                        message=f"Bảng {table_label} dòng {idx}: {exc}",
                    )
                )
                return df
            if not (_MIN_VALID_DATE <= d <= _MAX_VALID_DATE):
                issues.append(
                    QualityIssue(
                        gate=2,
                        severity="FAIL",
                        code="DATE_OUT_OF_RANGE",
                        message=(
                            f"Bảng {table_label} dòng {idx}: ngày {d} nằm ngoài miền hợp lệ "
                            f"[{_MIN_VALID_DATE}..{_MAX_VALID_DATE}]."
                        ),
                    )
                )
                return df
            parsed.append(d)

        out = df.copy()
        out["date_dt"] = parsed

        if table_label == "Box Rec" and "Timestamp" in out.columns and not out["Timestamp"].isna().all():
            try:
                ts_series = pd.to_datetime(out["Timestamp"], errors="raise")
                if getattr(ts_series.dt, "tz", None) is not None:
                    ts_dates = ts_series.dt.tz_convert("Asia/Ho_Chi_Minh").dt.date
                else:
                    ts_dates = ts_series.dt.date
                mismatches = out[out["date_dt"] != ts_dates]
                if not mismatches.empty:
                    first_d = mismatches["date_dt"].iloc[0]
                    first_ts = ts_dates.loc[mismatches.index[0]]
                    diff_days = abs((first_ts - first_d).days)
                    hint = " (nghi ngờ lệch hệ ngày Excel 1904 = 1,462 ngày)" if diff_days in (1461, 1462) else ""
                    issues.append(
                        QualityIssue(
                            gate=2,
                            severity="FAIL",
                            code="DATE_TIMESTAMP_MISMATCH",
                            message=(
                                f"Bảng Box Rec có {len(mismatches)} dòng lệch giữa cột Date ({first_d}) "
                                f"và Timestamp ({first_ts}){hint}."
                            ),
                            details={"mismatch_count": int(len(mismatches)), "diff_days": int(diff_days)},
                        )
                    )
            except Exception as exc:
                issues.append(
                    QualityIssue(
                        gate=2,
                        severity="FAIL",
                        code="TIMESTAMP_PARSE_ERROR",
                        message=f"Không thể parse cột Timestamp trong bảng Box Rec: {exc}",
                    )
                )
        return out

    def _load_and_merge_table(
        self,
        paths: list[Path],
        table_kind: Literal["web", "box"],
        issues: list[QualityIssue],
    ) -> tuple[pd.DataFrame, list[SourceFileInfo]]:
        table_label = "Website" if table_kind == "web" else "Box Rec"
        required = _WEB_REQUIRED_COLS if table_kind == "web" else _BOX_REQUIRED_COLS
        key_cols = (
            ["date_dt", "Domain", "Type"]
            if table_kind == "web"
            else ["date_dt", "Domain", "Box Name", "Type"]
        )

        ordered_paths = (
            sorted(paths, key=lambda p: (p.stat().st_mtime, p.name)) if self._sort_by_mtime else list(paths)
        )

        frames: list[pd.DataFrame] = []
        infos: list[SourceFileInfo] = []
        for idx, path in enumerate(ordered_paths):
            try:
                raw_df = self._read_single_file(path)
            except ValueError as exc:
                issues.append(
                    QualityIssue(
                        gate=2,
                        severity="FAIL",
                        code="FILE_READ_OR_1904_ERROR",
                        message=str(exc),
                        details={"file": path.name},
                    )
                )
                return pd.DataFrame(), infos

            df = self._normalize_and_check_schema(raw_df, required, table_label, issues)
            if any(i.severity == "FAIL" and i.gate == 1 for i in issues):
                return pd.DataFrame(), infos

            for str_col in [c for c in ("Domain", "Type", "Box Name") if c in df.columns]:
                df[str_col] = df[str_col].astype(str).str.strip()

            df = self._parse_and_harden_dates(df, table_label, issues)
            if any(i.severity == "FAIL" and i.gate == 2 for i in issues):
                return pd.DataFrame(), infos

            dup_mask = df.duplicated(subset=key_cols, keep=False)
            if dup_mask.any():
                sample_keys = df.loc[dup_mask, key_cols].head(5).to_dict(orient="records")
                issues.append(
                    QualityIssue(
                        gate=3,
                        severity="FAIL",
                        code="DUPLICATE_KEY_IN_FILE",
                        message=(
                            f"File '{path.name}' ({table_label}) có {int(dup_mask.sum())} dòng trùng "
                            f"khóa chính {key_cols}."
                        ),
                        details={"file": path.name, "sample_keys": sample_keys},
                    )
                )
                return pd.DataFrame(), infos

            df["_source_order"] = idx
            frames.append(df)
            mtime_iso = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
            infos.append(
                SourceFileInfo(
                    table=table_kind,
                    path=str(path),
                    filename=path.name,
                    sha256=_sha256_file(path),
                    row_count=int(len(df)),
                    mtime_iso=mtime_iso,
                    overwritten_rows=0,
                )
            )

        if len(frames) == 1:
            merged = frames[0].drop(columns=["_source_order"]).reset_index(drop=True)
            return merged, infos

        combined = pd.concat(frames, ignore_index=True)
        # Keep the last file's row when overlapping keys exist across multiple files
        dup_across = combined.duplicated(subset=key_cols, keep="last")
        if dup_across.any():
            for order_idx, cnt in combined.loc[dup_across, "_source_order"].value_counts().items():
                infos[int(order_idx)].overwritten_rows += int(cnt)
        merged = combined.loc[~dup_across].drop(columns=["_source_order"]).reset_index(drop=True)
        return merged, infos

    # ------------------------------------------------------------------
    # Public DataProvider API
    # ------------------------------------------------------------------

    def get_date_coverage(self) -> DateCoverage:
        issues: list[QualityIssue] = []
        web_df, _ = self._load_and_merge_table(self.web_paths, "web", issues)
        box_df, _ = self._load_and_merge_table(self.box_paths, "box", issues)
        if issues:
            dummy_cov = DateCoverage(
                web_min=date(2020, 1, 1),
                web_max=date(2020, 1, 1),
                box_min=date(2020, 1, 1),
                box_max=date(2020, 1, 1),
                common_dates=[],
            )
            raise DataQualityError(
                DataQualityReport(
                    site_id=self.site_config.metadata.site_id,
                    passed=False,
                    raw_web_rows=len(web_df),
                    raw_box_rows=len(box_df),
                    filtered_web_rows=0,
                    filtered_box_rows=0,
                    web_others_rows=0,
                    unique_box_names=0,
                    date_coverage=dummy_cov,
                    issues=issues,
                )
            )
        return infer_date_coverage(web_df["date_dt"].tolist(), box_df["date_dt"].tolist())

    def load(
        self,
        *,
        date_from: Optional[Union[str, date]] = None,
        date_to: Optional[Union[str, date]] = None,
        latest: bool = False,
        verify_strict: bool = False,
    ) -> LoadedDataset:
        site_id = self.site_config.metadata.site_id
        limits = self.site_config.thresholds.quality_gate_limits
        issues: list[QualityIssue] = []

        web_df, web_infos = self._load_and_merge_table(self.web_paths, "web", issues)
        box_df, box_infos = self._load_and_merge_table(self.box_paths, "box", issues)
        source_files = web_infos + box_infos

        if any(i.severity == "FAIL" for i in issues):
            dummy_cov = DateCoverage(
                web_min=date(2020, 1, 1),
                web_max=date(2020, 1, 1),
                box_min=date(2020, 1, 1),
                box_max=date(2020, 1, 1),
                common_dates=[],
            )
            raise DataQualityError(
                DataQualityReport(
                    site_id=site_id,
                    passed=False,
                    verify_strict=verify_strict,
                    raw_web_rows=int(len(web_df)),
                    raw_box_rows=int(len(box_df)),
                    filtered_web_rows=0,
                    filtered_box_rows=0,
                    web_others_rows=0,
                    unique_box_names=0,
                    date_coverage=dummy_cov,
                    source_files=source_files,
                    issues=issues,
                )
            )

        raw_web_rows = int(len(web_df))
        raw_box_rows = int(len(box_df))
        coverage = infer_date_coverage(web_df["date_dt"].tolist(), box_df["date_dt"].tolist())

        # Resolve 14-day Mon-Sun window strictly from Date column values
        period: PeriodWindow = resolve_period(
            web_df["date_dt"].tolist(),
            box_df["date_dt"].tolist(),
            date_from=date_from,
            date_to=date_to,
            latest=latest,
        )

        web_df = web_df[(web_df["date_dt"] >= period.start_date) & (web_df["date_dt"] <= period.end_date)].copy()
        box_df = box_df[(box_df["date_dt"] >= period.start_date) & (box_df["date_dt"] <= period.end_date)].copy()

        # ------------------------------------------------------------------
        # Gate #7 (Early part): Domain filter & Device Type split/isolation
        # ------------------------------------------------------------------
        allowed_domains = {
            d.strip()
            for d in (self.site_config.metadata.domain_values or [site_id])
            if d and d.strip()
        } or {site_id}
        allowed_domains_label = ", ".join(sorted(allowed_domains))

        foreign_web = web_df[~web_df["Domain"].isin(allowed_domains)]
        if not foreign_web.empty:
            issues.append(
                QualityIssue(
                    gate=7,
                    severity="WARN",
                    code="FOREIGN_DOMAIN_WEB",
                    message=(
                        f"Bảng Website có {len(foreign_web)} dòng thuộc Domain ngoài [{allowed_domains_label}]: "
                        f"{sorted(foreign_web['Domain'].unique().tolist())}; đã loại khỏi phân tích."
                    ),
                    details={"domains": sorted(foreign_web["Domain"].unique().tolist()), "rows": int(len(foreign_web))},
                )
            )
            web_df = web_df[web_df["Domain"].isin(allowed_domains)].copy()

        foreign_box = box_df[~box_df["Domain"].isin(allowed_domains)]
        if not foreign_box.empty:
            issues.append(
                QualityIssue(
                    gate=7,
                    severity="WARN",
                    code="FOREIGN_DOMAIN_BOX",
                    message=(
                        f"Bảng Box Rec có {len(foreign_box)} dòng thuộc Domain ngoài [{allowed_domains_label}]: "
                        f"{sorted(foreign_box['Domain'].unique().tolist())}; đã loại khỏi phân tích."
                    ),
                    details={"domains": sorted(foreign_box["Domain"].unique().tolist()), "rows": int(len(foreign_box))},
                )
            )
            box_df = box_df[box_df["Domain"].isin(allowed_domains)].copy()

        # Unknown device types
        unknown_web_types = web_df[~web_df["Type"].isin(["pc", "mob", "others"])]
        if not unknown_web_types.empty:
            issues.append(
                QualityIssue(
                    gate=7,
                    severity="WARN",
                    code="UNKNOWN_TYPE_WEB",
                    message=(
                        f"Bảng Website xuất hiện Type lạ {sorted(unknown_web_types['Type'].unique().tolist())} "
                        f"({len(unknown_web_types)} dòng); đã loại khỏi KPI."
                    ),
                    details={"types": sorted(unknown_web_types["Type"].unique().tolist())},
                )
            )
            web_df = web_df[web_df["Type"].isin(["pc", "mob", "others"])].copy()

        unknown_box_types = box_df[~box_df["Type"].isin(["pc", "mob"])]
        if not unknown_box_types.empty:
            issues.append(
                QualityIssue(
                    gate=7,
                    severity="WARN",
                    code="UNKNOWN_TYPE_BOX",
                    message=(
                        f"Bảng Box Rec xuất hiện Type lạ {sorted(unknown_box_types['Type'].unique().tolist())} "
                        f"({len(unknown_box_types)} dòng); đã loại khỏi KPI."
                    ),
                    details={"types": sorted(unknown_box_types["Type"].unique().tolist())},
                )
            )
            box_df = box_df[box_df["Type"].isin(["pc", "mob"])].copy()

        # Separate Website Type=='others' & check daily anomalies
        web_others_df = web_df[web_df["Type"] == "others"].copy()
        if not web_others_df.empty:
            day_totals = web_df.groupby("date_dt")["Total User"].sum().to_dict()
            anomalies: list[dict[str, Any]] = []
            for _, row in web_others_df.sort_values("date_dt").iterrows():
                tot_u = day_totals.get(row["date_dt"], 0.0)
                share = (float(row["Total User"]) / float(tot_u) * 100.0) if tot_u > 0 else 0.0
                dur = float(row["Duration"])
                if share > limits.others_user_share_warn_pct or dur < limits.others_duration_warn_sec:
                    anomalies.append(
                        {
                            "date": row["date_dt"].isoformat(),
                            "total_user": int(row["Total User"]),
                            "user_share_pct": round(share, 2),
                            "duration_sec": round(dur, 1),
                        }
                    )
            if anomalies:
                issues.append(
                    QualityIssue(
                        gate=7,
                        severity="WARN",
                        code="WEB_OTHERS_ANOMALY",
                        message=(
                            f"Traffic Type='others' bất thường ở {len(anomalies)} ngày "
                            f"(VD {anomalies[0]['date']}: {anomalies[0]['total_user']:,} user, "
                            f"{anomalies[0]['duration_sec']}s)."
                        ),
                        details={"anomalies": anomalies},
                    )
                )

        web_kpi_df = web_df[web_df["Type"].isin(["pc", "mob"])].copy()

        # Gate #3 check: 14 days complete for BOTH pc and mob after site/type filter
        expected_14 = {period.start_date + timedelta(days=i) for i in range(14)}
        for dev in ("pc", "mob"):
            web_dev_dates = set(web_kpi_df.loc[web_kpi_df["Type"] == dev, "date_dt"].tolist())
            box_dev_dates = set(box_df.loc[box_df["Type"] == dev, "date_dt"].tolist())
            miss_w = sorted(d.isoformat() for d in expected_14 - web_dev_dates)
            miss_b = sorted(d.isoformat() for d in expected_14 - box_dev_dates)
            if miss_w or miss_b:
                issues.append(
                    QualityIssue(
                        gate=3,
                        severity="FAIL",
                        code="MISSING_DEVICE_DATES",
                        message=(
                            f"Thiết bị '{dev}' thiếu ngày trong kỳ {period.start_date}..{period.end_date}: "
                            f"Web thiếu {miss_w or '0'}, Box thiếu {miss_b or '0'}."
                        ),
                        details={"device": dev, "missing_web": miss_w, "missing_box": miss_b},
                    )
                )

        # ------------------------------------------------------------------
        # Gate #4: Row-level Sanity Checks
        # ------------------------------------------------------------------
        isolated_rows: list[dict[str, Any]] = []
        for col in ("Total User", "Pageview", "Duration"):
            neg_web = web_df[pd.to_numeric(web_df[col], errors="coerce") < 0]
            if not neg_web.empty:
                issues.append(
                    QualityIssue(
                        gate=4,
                        severity="FAIL",
                        code="NEGATIVE_WEB_VALUE",
                        message=f"Bảng Website có {len(neg_web)} dòng âm ở cột '{col}'.",
                        details={"column": col, "rows": int(len(neg_web))},
                    )
                )

        for col in ("Total View", "Total Click", "Total User View", "Total User Click", "Click Depth Avg", "Exit View Rate"):
            s = pd.to_numeric(box_df[col], errors="coerce")
            neg_mask = s < 0
            if neg_mask.any():
                issues.append(
                    QualityIssue(
                        gate=4,
                        severity="FAIL",
                        code="NEGATIVE_BOX_VALUE",
                        message=f"Bảng Box Rec có {int(neg_mask.sum())} dòng âm ở cột '{col}'.",
                        details={"column": col, "rows": int(neg_mask.sum())},
                    )
                )

        evr_gt_1 = box_df["Exit View Rate"] > 1.0
        if evr_gt_1.any():
            issues.append(
                QualityIssue(
                    gate=4,
                    severity="FAIL",
                    code="EXIT_VIEW_RATE_GT_1",
                    message=f"Bảng Box Rec có {int(evr_gt_1.sum())} dòng có Exit View Rate > 1.0.",
                    details={"rows": int(evr_gt_1.sum())},
                )
            )

        # Isolate rows with NaN Total View (e.g., 18_-9891-h1 in golden)
        nan_view_mask = box_df["Total View"].isna()
        if nan_view_mask.any():
            for _, r in box_df[nan_view_mask].iterrows():
                isolated_rows.append(
                    {
                        "date": r["date_dt"].isoformat(),
                        "box_name": str(r["Box Name"]),
                        "type": str(r["Type"]),
                        "reason": "Total View is NaN",
                        "total_click": None if pd.isna(r["Total Click"]) else float(r["Total Click"]),
                    }
                )
            issues.append(
                QualityIssue(
                    gate=4,
                    severity="WARN",
                    code="NULL_TOTAL_VIEW",
                    message=(
                        f"Có {int(nan_view_mask.sum())} dòng có Total View = NaN "
                        f"({[x['box_name'] for x in isolated_rows]}); đã ghi nhận và chuẩn hóa về 0.0."
                    ),
                    details={"rows": isolated_rows},
                )
            )
            box_df.loc[nan_view_mask, "Total View"] = 0.0
            box_df.loc[box_df["Total User View"].isna(), "Total User View"] = 0.0

        # ------------------------------------------------------------------
        # Gate #5: NaN-click on Large Box vs Safe fillna(0.0)
        # ------------------------------------------------------------------
        nan_click_stats: list[BoxNanStats] = []
        nan_click_mask = box_df["Total Click"].isna()
        if nan_click_mask.any():
            for (bn, dev), grp in box_df.groupby(["Box Name", "Type"]):
                nc = grp["Total Click"].isna()
                if nc.any():
                    max_v = float(grp.loc[nc, "Total View"].max())
                    nan_click_stats.append(
                        BoxNanStats(
                            box_name=str(bn),
                            device=str(dev),
                            total_rows=int(len(grp)),
                            nan_click_rows=int(nc.sum()),
                            nan_click_rate_pct=round(float(nc.sum()) / float(len(grp)) * 100.0, 2),
                            max_view_when_nan_click=max_v,
                        )
                    )

            low_ctr_res = [re.compile(p) for p in limits.nan_click_low_ctr_patterns]
            large_nan_rows = box_df[nan_click_mask & (box_df["Total View"] >= limits.nan_click_view_fail)]
            if not large_nan_rows.empty:
                blocking_rows: list[dict[str, Any]] = []
                low_ctr_warn_rows: list[dict[str, Any]] = []
                for _, r in large_nan_rows.iterrows():
                    bn = str(r["Box Name"])
                    tv = float(r["Total View"])
                    is_low_ctr_strip = any(rx.match(bn) for rx in low_ctr_res)
                    entry = {
                        "date": r["date_dt"].isoformat(),
                        "box_name": bn,
                        "type": str(r["Type"]),
                        "total_view": tv,
                    }
                    if is_low_ctr_strip and tv < limits.nan_click_low_ctr_view_fail:
                        low_ctr_warn_rows.append(entry)
                    else:
                        blocking_rows.append(entry)

                if low_ctr_warn_rows:
                    issues.append(
                        QualityIssue(
                            gate=5,
                            severity="WARN",
                            code="NAN_CLICK_LOW_CTR_BOX",
                            message=(
                                f"Có {len(low_ctr_warn_rows)} dòng nhóm box CTR thấp có Total Click = NaN ở "
                                f"Total View >= {limits.nan_click_view_fail:,} (nhưng < {limits.nan_click_low_ctr_view_fail:,}); "
                                "đã điền 0.0."
                            ),
                            details={"count": len(low_ctr_warn_rows), "sample": low_ctr_warn_rows[:5]},
                        )
                    )
                if blocking_rows:
                    issues.append(
                        QualityIssue(
                            gate=5,
                            severity="FAIL",
                            code="NAN_CLICK_LARGE_BOX",
                            message=(
                                f"Phát hiện {len(blocking_rows)} dòng box lớn (Total View >= {limits.nan_click_view_fail:,}) "
                                f"bị NaN Total Click (VD: {blocking_rows[0]['box_name']} ngày {blocking_rows[0]['date']} "
                                f"với {blocking_rows[0]['total_view']:,.0f} views). Chặn để tránh sập WoW."
                            ),
                            details={"rows": blocking_rows},
                        )
                    )

            box_df["Total Click"] = box_df["Total Click"].fillna(0.0)
            box_df["Total User Click"] = box_df["Total User Click"].fillna(0.0)
        else:
            box_df["Total User Click"] = box_df["Total User Click"].fillna(0.0)

        # Row inequality checks (Gate #4 continued after Total Click filled)
        tol_mult = 1.0 + limits.row_inequality_tolerance_pct / 100.0
        ineq_checks = [
            ("Total User Click > Total Click", box_df["Total User Click"] > box_df["Total Click"] * tol_mult),
            ("Total User View > Total View", box_df["Total User View"] > box_df["Total View"] * tol_mult),
            ("Total Click > Total View", box_df["Total Click"] > box_df["Total View"] * tol_mult),
        ]
        for label, mask in ineq_checks:
            if mask.any():
                bad = [
                    {
                        "date": r["date_dt"].isoformat(),
                        "box_name": str(r["Box Name"]),
                        "type": str(r["Type"]),
                        "total_view": float(r["Total View"]),
                        "total_click": float(r["Total Click"]),
                        "total_user_view": float(r["Total User View"]),
                        "total_user_click": float(r["Total User Click"]),
                    }
                    for _, r in box_df[mask].head(10).iterrows()
                ]
                issues.append(
                    QualityIssue(
                        gate=4,
                        severity="WARN",
                        code="ROW_INEQUALITY_WARNING",
                        message=f"Phát hiện {int(mask.sum())} dòng vi phạm bất đẳng thức '{label}'.",
                        details={"rule": label, "count": int(mask.sum()), "sample": bad},
                    )
                )

        # ------------------------------------------------------------------
        # Gate #8: Single Box Registry 1-to-1 Partition & Bucket Thresholds
        # ------------------------------------------------------------------
        try:
            box_df = self.classifier.partition_dataframe(box_df)
        except ValueError as exc:
            issues.append(
                QualityIssue(
                    gate=8,
                    severity="FAIL",
                    code="REGISTRY_PARTITION_ERROR",
                    message=str(exc),
                )
            )
            raise DataQualityError(
                DataQualityReport(
                    site_id=site_id,
                    passed=False,
                    verify_strict=verify_strict,
                    raw_web_rows=raw_web_rows,
                    raw_box_rows=raw_box_rows,
                    filtered_web_rows=int(len(web_kpi_df)),
                    filtered_box_rows=int(len(box_df)),
                    web_others_rows=int(len(web_others_df)),
                    unique_box_names=int(box_df["Box Name"].nunique()),
                    date_coverage=coverage,
                    selected_period=period,
                    source_files=source_files,
                    issues=issues,
                    nan_click_stats=nan_click_stats,
                    isolated_rows=isolated_rows,
                )
            ) from exc

        # Box-level missing days check (A1): warn & disable WoW if a non-whitelisted box has < 14 days
        for dev in ("pc", "mob"):
            dev_box_df = box_df[box_df["Type"] == dev]
            for box in self.site_config.registry.boxes:
                if box.allow_partial_days:
                    continue
                patterns = box.pc_patterns if dev == "pc" else box.mob_patterns
                if not patterns:
                    continue
                present_dates = set(
                    dev_box_df.loc[dev_box_df["table_bucket"] == box.table_bucket, "date_dt"].tolist()
                )
                if len(present_dates) < 14:
                    missing_dates = sorted(d.isoformat() for d in expected_14 - present_dates)
                    issues.append(
                        QualityIssue(
                            gate=3,
                            severity="WARN",
                            code="BOX_MISSING_DAYS",
                            message=(
                                f"[{dev.upper()}] Box '{box.box_id}' chỉ có dữ liệu {len(present_dates)}/14 ngày "
                                f"(thiếu {missing_dates}); đã tắt tính WoW (n/m) cho box này."
                            ),
                            details={
                                "device": dev,
                                "box_id": box.box_id,
                                "days_present": len(present_dates),
                                "missing_dates": missing_dates,
                            },
                        )
                    )

        bucket_summaries: list[BucketSummary] = []
        detail_mask_all = build_detail_mask(box_df, self.site_config)

        for dev in ("pc", "mob"):
            dev_df = box_df[box_df["Type"] == dev]
            dev_detail = dev_df[detail_mask_all.loc[dev_df.index]]
            tot_detail_v = float(dev_detail["Total View"].sum())
            tot_detail_c = float(dev_detail["Total Click"].sum())
            tot_site_c = float(dev_df["Total Click"].sum())

            for bucket_name in ("cross_device_known", "unmapped_detail", "non_detail_other"):
                b_df = dev_df[dev_df["table_bucket"] == bucket_name]
                b_v = float(b_df["Total View"].sum())
                b_c = float(b_df["Total Click"].sum())
                v_share_det = (b_v / tot_detail_v * 100.0) if (bucket_name != "non_detail_other" and tot_detail_v > 0) else None
                c_share_det = (b_c / tot_detail_c * 100.0) if (bucket_name != "non_detail_other" and tot_detail_c > 0) else None
                c_share_site = (b_c / tot_site_c * 100.0) if tot_site_c > 0 else 0.0
                b_names = sorted(b_df["Box Name"].unique().tolist())

                bucket_summaries.append(
                    BucketSummary(
                        device=dev,
                        bucket=bucket_name,
                        rows=int(len(b_df)),
                        total_view=b_v,
                        total_click=b_c,
                        view_share_detail_pct=round(v_share_det, 4) if v_share_det is not None else None,
                        click_share_detail_pct=round(c_share_det, 4) if c_share_det is not None else None,
                        click_share_site_pct=round(c_share_site, 4),
                        box_names=b_names,
                    )
                )

                if bucket_name == "unmapped_detail" and not b_df.empty:
                    v_share_val = v_share_det or 0.0
                    c_share_val = c_share_det or 0.0
                    if v_share_val > limits.unmapped_view_fail or c_share_val > limits.unmapped_click_fail:
                        issues.append(
                            QualityIssue(
                                gate=8,
                                severity="FAIL",
                                code="UNMAPPED_DETAIL_EXCEEDED",
                                message=(
                                    f"[{dev.upper()}] Nhóm unmapped_detail vượt ngưỡng cho phép: "
                                    f"{v_share_val:.2f}% view (ngưỡng fail > {limits.unmapped_view_fail}%), "
                                    f"{c_share_val:.2f}% click (ngưỡng fail > {limits.unmapped_click_fail}%). "
                                    f"Boxes: {b_names}."
                                ),
                                details={"device": dev, "view_share_pct": v_share_val, "click_share_pct": c_share_val, "boxes": b_names},
                            )
                        )
                    elif v_share_val > limits.unmapped_view_warn:
                        issues.append(
                            QualityIssue(
                                gate=8,
                                severity="WARN",
                                code="UNMAPPED_DETAIL_WARN",
                                message=(
                                    f"[{dev.upper()}] Nhóm unmapped_detail đạt {v_share_val:.2f}% view "
                                    f"(> {limits.unmapped_view_warn}%). Boxes: {b_names}."
                                ),
                                details={"device": dev, "view_share_pct": v_share_val, "boxes": b_names},
                            )
                        )

                if bucket_name == "cross_device_known" and not b_df.empty:
                    v_share_val = v_share_det or 0.0
                    c_share_val = c_share_det or 0.0
                    if v_share_val > limits.cross_device_view_warn or c_share_val > limits.cross_device_click_warn:
                        issues.append(
                            QualityIssue(
                                gate=8,
                                severity="WARN",
                                code="CROSS_DEVICE_HIGH",
                                message=(
                                    f"[{dev.upper()}] Nhóm cross_device_known cao: {v_share_val:.2f}% view, "
                                    f"{c_share_val:.2f}% click."
                                ),
                                details={"device": dev, "view_share_pct": v_share_val, "click_share_pct": c_share_val},
                            )
                        )

                if bucket_name == "non_detail_other" and not b_df.empty and c_share_site > limits.other_site_click_warn:
                    issues.append(
                        QualityIssue(
                            gate=7,
                            severity="WARN",
                            code="OTHER_SITE_CLICK_HIGH",
                            message=(
                                f"[{dev.upper()}] Nhóm Other_Site (non_detail_other) chiếm {c_share_site:.2f}% "
                                f"tổng click toàn site (> {limits.other_site_click_warn}%). Boxes: {b_names}."
                            ),
                            details={"device": dev, "click_share_site_pct": c_share_site, "boxes": b_names},
                        )
                    )

        # ------------------------------------------------------------------
        # Gate #6: Incomplete Last Day vs Same-Weekday W1
        # ------------------------------------------------------------------
        for dev in ("pc", "mob"):
            pv_w1 = float(web_kpi_df.loc[(web_kpi_df["Type"] == dev) & (web_kpi_df["date_dt"] == period.w1_end), "Pageview"].sum())
            pv_w2 = float(web_kpi_df.loc[(web_kpi_df["Type"] == dev) & (web_kpi_df["date_dt"] == period.w2_end), "Pageview"].sum())
            det_w1 = float(
                box_df.loc[(box_df["Type"] == dev) & detail_mask_all & (box_df["date_dt"] == period.w1_end), "Total View"].sum()
            )
            det_w2 = float(
                box_df.loc[(box_df["Type"] == dev) & detail_mask_all & (box_df["date_dt"] == period.w2_end), "Total View"].sum()
            )

            pv_ratio = (pv_w2 / pv_w1) if pv_w1 > 0 else 1.0
            det_ratio = (det_w2 / det_w1) if det_w1 > 0 else 1.0
            if pv_ratio < limits.last_day_drop_warn or det_ratio < limits.last_day_drop_warn:
                issues.append(
                    QualityIssue(
                        gate=6,
                        severity="FAIL" if verify_strict else "WARN",
                        code="INCOMPLETE_LAST_DAY",
                        message=(
                            f"[{dev.upper()}] Ngày cuối {period.w2_end} có dấu hiệu nạp dở dang so với cùng-thứ "
                            f"tuần trước ({period.w1_end}): Web PV={pv_ratio:.1%}, Detail View={det_ratio:.1%} "
                            f"(ngưỡng {limits.last_day_drop_warn:.0%})."
                        ),
                        details={
                            "device": dev,
                            "w1_end": period.w1_end.isoformat(),
                            "w2_end": period.w2_end.isoformat(),
                            "web_pv_ratio": round(pv_ratio, 4),
                            "detail_view_ratio": round(det_ratio, 4),
                        },
                    )
                )

        # Enrich canonical internal columns for downstream engine (Day 2)
        for df_target in (web_kpi_df, web_others_df, box_df):
            df_target["week_index"] = np.where(df_target["date_dt"] <= period.w1_end, 1, 2)
        box_df["user_box_days_view"] = box_df["Total User View"].astype(float)
        box_df["user_box_days_click"] = box_df["Total User Click"].astype(float)

        passed = not any(i.severity == "FAIL" for i in issues)
        report = DataQualityReport(
            site_id=site_id,
            passed=passed,
            verify_strict=verify_strict,
            raw_web_rows=raw_web_rows,
            raw_box_rows=raw_box_rows,
            filtered_web_rows=int(len(web_kpi_df)),
            filtered_box_rows=int(len(box_df)),
            web_others_rows=int(len(web_others_df)),
            unique_box_names=int(box_df["Box Name"].nunique()),
            date_coverage=coverage,
            selected_period=period,
            source_files=source_files,
            issues=issues,
            nan_click_stats=nan_click_stats,
            bucket_summaries=bucket_summaries,
            isolated_rows=isolated_rows,
        )

        if not passed:
            raise DataQualityError(report)

        return LoadedDataset(
            site_id=site_id,
            web_df=web_kpi_df.reset_index(drop=True),
            web_others_df=web_others_df.reset_index(drop=True),
            box_df=box_df.reset_index(drop=True),
            period=period,
            quality_report=report,
        )


def _infer_box_prefixes(box_names: list[str]) -> dict[str, str]:
    """Infer anchored detail/home/category prefix regexes from observed Box Name strings."""
    detail_rx = re.compile(r"^([A-Za-z0-9-]+_(?:detail|article|post|news|story)_)", re.IGNORECASE)
    home_rx = re.compile(r"^([A-Za-z0-9-]+_(?:home|homepage)_)", re.IGNORECASE)
    cate_rx = re.compile(r"^([A-Za-z0-9-]+_(?:cate|category|cat|section)_)", re.IGNORECASE)
    generic_rx = re.compile(r"^([A-Za-z0-9-]+_[A-Za-z0-9-]+_)")

    def _pick_top(rx: re.Pattern[str]) -> Optional[str]:
        counts: dict[str, int] = {}
        for name in box_names:
            m = rx.match(name)
            if m:
                pref = m.group(1)
                counts[pref] = counts.get(pref, 0) + 1
        if not counts:
            return None
        return max(counts.items(), key=lambda item: (item[1], item[0]))[0]

    detail_pref = _pick_top(detail_rx) or _pick_top(generic_rx)
    home_pref = _pick_top(home_rx)
    cate_pref = _pick_top(cate_rx)

    return {
        "detail_pattern": f"^{detail_pref}.*$" if detail_pref else "^__unmatched_detail__$",
        "home_pattern": f"^{home_pref}.*$" if home_pref else "^__unmatched_home__$",
        "category_pattern": f"^{cate_pref}.*$" if cate_pref else "^__unmatched_cate__$",
    }


def _read_and_normalize_raw_tables(
    paths: list[Path],
    table_kind: Literal["web", "box"],
    *,
    sort_by_mtime: bool,
) -> pd.DataFrame:
    table_label = "Website" if table_kind == "web" else "Box Rec"
    required = _WEB_REQUIRED_COLS if table_kind == "web" else _BOX_REQUIRED_COLS
    key_cols = (
        ["date_dt", "Domain", "Type"]
        if table_kind == "web"
        else ["date_dt", "Domain", "Box Name", "Type"]
    )
    ordered_paths = (
        sorted(paths, key=lambda p: (p.stat().st_mtime, p.name)) if sort_by_mtime else list(paths)
    )
    frames: list[pd.DataFrame] = []
    for path in ordered_paths:
        raw_df = LocalDataProvider._read_single_file(path)
        issues: list[QualityIssue] = []
        df = LocalDataProvider._normalize_and_check_schema(raw_df, required, table_label, issues)
        if any(i.severity == "FAIL" for i in issues):
            raise ValueError("; ".join(i.message for i in issues if i.severity == "FAIL"))
        df = df.copy()
        for str_col in [c for c in ("Domain", "Type", "Box Name") if c in df.columns]:
            df[str_col] = df[str_col].astype(str).str.strip()
        df["date_dt"] = [LocalDataProvider._parse_single_date(v) for v in df["Date"].tolist()]
        frames.append(df)

    if not frames:
        return pd.DataFrame()
    if len(frames) == 1:
        return frames[0].reset_index(drop=True)
    combined = pd.concat(frames, ignore_index=True)
    dup_across = combined.duplicated(subset=key_cols, keep="last")
    return combined.loc[~dup_across].reset_index(drop=True)


def inspect_raw_export_files(
    *,
    data_dir: Optional[Union[Path, str]] = None,
    web_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
    box_files: Optional[Union[Path, str, Sequence[Union[Path, str]]]] = None,
) -> dict[str, Any]:
    """Inspect raw Website / Box Rec export files without requiring an existing SiteConfig."""
    if data_dir is not None and (web_files is not None or box_files is not None):
        raise ValueError("Chỉ truyền data_dir HOẶC (web_files / box_files), không truyền cả hai.")
    if data_dir is None and web_files is None and box_files is None:
        raise ValueError("Phải truyền data_dir hoặc ít nhất một trong web_files / box_files.")

    if data_dir is not None:
        web_paths, box_paths = LocalDataProvider._discover_in_dir(Path(data_dir))
        sort_by_mtime = True
    else:
        web_paths = LocalDataProvider._normalize_paths(web_files) if web_files is not None else []
        box_paths = LocalDataProvider._normalize_paths(box_files) if box_files is not None else []
        sort_by_mtime = False

    web_df = (
        _read_and_normalize_raw_tables(web_paths, "web", sort_by_mtime=sort_by_mtime)
        if web_paths
        else pd.DataFrame()
    )
    box_df = (
        _read_and_normalize_raw_tables(box_paths, "box", sort_by_mtime=sort_by_mtime)
        if box_paths
        else pd.DataFrame()
    )

    web_domains = sorted(web_df["Domain"].dropna().astype(str).unique().tolist()) if not web_df.empty else []
    box_domains = sorted(box_df["Domain"].dropna().astype(str).unique().tolist()) if not box_df.empty else []
    web_types = sorted(web_df["Type"].dropna().astype(str).unique().tolist()) if not web_df.empty else []
    box_types = sorted(box_df["Type"].dropna().astype(str).unique().tolist()) if not box_df.empty else []

    web_dates = set(web_df["date_dt"].tolist()) if not web_df.empty else set()
    box_dates = set(box_df["date_dt"].tolist()) if not box_df.empty else set()
    if web_dates and box_dates:
        common_dates = sorted(web_dates & box_dates)
    else:
        common_dates = sorted(web_dates or box_dates)

    date_min = common_dates[0].isoformat() if common_dates else None
    date_max = common_dates[-1].isoformat() if common_dates else None

    boxes_summary: list[dict[str, Any]] = []
    unique_box_names_list: list[str] = []
    if not box_df.empty:
        work = box_df.copy()
        work["_view_num"] = pd.to_numeric(work["Total View"], errors="coerce").fillna(0.0)
        work["_click_num"] = pd.to_numeric(work["Total Click"], errors="coerce").fillna(0.0)
        for box_name, grp in work.groupby("Box Name", sort=False):
            bn = str(box_name)
            unique_box_names_list.append(bn)
            tot_v = float(grp["_view_num"].sum())
            tot_c = float(grp["_click_num"].sum())
            ctr_pct = round(tot_c / tot_v * 100.0, 4) if tot_v > 0.0 else None
            boxes_summary.append(
                {
                    "box_name": bn,
                    "devices": sorted(grp["Type"].dropna().astype(str).unique().tolist()),
                    "days_present": int(grp["date_dt"].nunique()),
                    "total_view": tot_v,
                    "total_click": tot_c,
                    "ctr_pct": ctr_pct,
                }
            )
        boxes_summary.sort(key=lambda item: (-item["total_click"], -item["total_view"], item["box_name"]))

    inferred_prefixes = _infer_box_prefixes(unique_box_names_list)
    return {
        "web_domains": web_domains,
        "box_domains": box_domains,
        "web_types": web_types,
        "box_types": box_types,
        "date_min": date_min,
        "date_max": date_max,
        "common_days_count": int(len(common_dates)),
        "unique_box_names": int(len(boxes_summary)),
        "inferred_prefixes": inferred_prefixes,
        "boxes_summary": boxes_summary,
    }
