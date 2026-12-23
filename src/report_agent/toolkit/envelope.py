"""Standard ToolResult envelope, metric caveats, and ToolLedger for traceable numbers."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union
from uuid import uuid4

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field

from report_agent.formatting import round_half_even

DEFAULT_METRIC_DICT_PATH = Path(__file__).resolve().parents[3] / "knowledge" / "metric_dictionary.yaml"

_CACHEABLE_TOOLS: frozenset[str] = frozenset({"query_data", "compare_periods", "decompose_change"})
_MAX_RESULT_CACHE_ENTRIES: int = 50

DEFAULT_METRIC_CAVEATS: tuple[str, ...] = (
    "User View / User Click cấp box (user_views, user_clicks) là user-box-days (cộng dồn qua box và ngày), KHÔNG phải số người dùng độc nhất (unique users).",
    "Exit View (%) tính theo trọng số Total View: sum(exit_view_rate * views) / sum(views) * 100.",
    "Click Depth tính theo trọng số Total Click trên ngày có click (n/m nếu tổng click < 30).",
    "Box có trung bình < 50 click/ngày (hoặc < 350 click/tuần W1) không đủ ngưỡng tính WoW (trả n/m).",
    "User Click Any Rec (nếu đọc dữ liệu thô) lặp lại theo (ngày, thiết bị) — tuyệt đối không sum() theo box.",
)


def load_metric_dictionary(path: Optional[Union[Path, str]] = None) -> dict[str, Any]:
    """Load knowledge/metric_dictionary.yaml safely."""
    dict_path = Path(path) if path is not None else DEFAULT_METRIC_DICT_PATH
    if not dict_path.exists():
        return {}
    raw = yaml.safe_load(dict_path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


def get_standard_caveats(extra: Optional[Sequence[str]] = None) -> list[str]:
    """Return canonical metric caveats plus any unique extra caveats."""
    out = list(DEFAULT_METRIC_CAVEATS)
    if extra:
        for item in extra:
            if item and item not in out:
                out.append(item)
    return out


def sanitize_json_value(value: Any) -> Any:
    """Recursively coerce Python/NumPy/Pandas objects to strict JSON-safe primitives."""
    if value is None:
        return None
    if isinstance(value, BaseModel):
        return sanitize_json_value(value.model_dump(mode="python"))
    if isinstance(value, dict):
        return {str(k): sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_json_value(v) for v in value]
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bool) or isinstance(value, np.bool_):
        return bool(value)
    if value is pd.NA:
        return None
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, Decimal):
        fval = float(value)
        return None if (math.isnan(fval) or math.isinf(fval)) else (0.0 if fval == 0.0 else fval)
    if isinstance(value, (float, np.floating)):
        fval = float(value)
        return None if (math.isnan(fval) or math.isinf(fval)) else (0.0 if fval == 0.0 else fval)
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def _add_unique(bucket: list[str], seen: set[str], token: str) -> None:
    if token not in seen:
        seen.add(token)
        bucket.append(token)


def build_number_variants(value: float) -> list[str]:
    """Generate canonical display string variants for a numeric value."""
    if math.isnan(value) or math.isinf(value):
        return []
    val = 0.0 if value == 0.0 else float(value)
    abs_val = abs(val)
    variants: list[str] = []
    seen: set[str] = set()

    # Exact float / int representations
    if val.is_integer():
        ival = int(val)
        _add_unique(variants, seen, str(ival))
        _add_unique(variants, seen, f"{ival:,}")
        _add_unique(variants, seen, f"{ival}%")
        if ival > 0:
            _add_unique(variants, seen, f"+{ival}")
            _add_unique(variants, seen, f"+{ival}%")
            _add_unique(variants, seen, f"+{ival}pp")
        elif ival < 0:
            _add_unique(variants, seen, f"{ival}pp")
        a_ival = abs(ival)
        _add_unique(variants, seen, str(a_ival))
        _add_unique(variants, seen, f"{a_ival:,}")
        _add_unique(variants, seen, f"{a_ival}%")
        _add_unique(variants, seen, f"{a_ival}pp")
    else:
        _add_unique(variants, seen, repr(val))
        if val < 0:
            _add_unique(variants, seen, repr(abs_val))

    # Rounded display variants: 0, 1, 2 decimals (both '.' and VN ',')
    for decimals in (0, 1, 2):
        r_signed = float(round_half_even(val, decimals))
        r_signed = 0.0 if r_signed == 0.0 else r_signed
        r_abs = abs(r_signed)

        if decimals == 0:
            i_signed = int(r_signed)
            i_abs = int(r_abs)
            s_signed = str(i_signed)
            s_abs = str(i_abs)
            _add_unique(variants, seen, s_signed)
            _add_unique(variants, seen, f"{i_signed:,}")
            _add_unique(variants, seen, s_abs)
            _add_unique(variants, seen, f"{i_abs:,}")
            _add_unique(variants, seen, f"{s_signed}%")
            _add_unique(variants, seen, f"{s_abs}%")
            _add_unique(variants, seen, f"{s_signed}pp")
            _add_unique(variants, seen, f"{s_abs}pp")
            _add_unique(variants, seen, f"{s_abs}x")
            if i_signed > 0:
                _add_unique(variants, seen, f"+{s_signed}")
                _add_unique(variants, seen, f"+{i_signed:,}")
                _add_unique(variants, seen, f"+{s_signed}%")
                _add_unique(variants, seen, f"+{s_signed}pp")
        else:
            s_signed = f"{r_signed:.{decimals}f}"
            s_abs = f"{r_abs:.{decimals}f}"
            s_signed_vn = s_signed.replace(".", ",")
            s_abs_vn = s_abs.replace(".", ",")

            _add_unique(variants, seen, s_signed)
            _add_unique(variants, seen, s_signed_vn)
            _add_unique(variants, seen, s_abs)
            _add_unique(variants, seen, s_abs_vn)

            _add_unique(variants, seen, f"{s_signed}%")
            _add_unique(variants, seen, f"{s_signed_vn}%")
            _add_unique(variants, seen, f"{s_abs}%")
            _add_unique(variants, seen, f"{s_abs_vn}%")

            _add_unique(variants, seen, f"{s_signed}pp")
            _add_unique(variants, seen, f"{s_signed_vn}pp")
            _add_unique(variants, seen, f"{s_abs}pp")
            _add_unique(variants, seen, f"{s_abs_vn}pp")

            _add_unique(variants, seen, f"{s_abs}x")
            if decimals == 1:
                _add_unique(variants, seen, f"{s_abs}s")

            if r_signed > 0.0:
                _add_unique(variants, seen, f"+{s_signed}%")
                _add_unique(variants, seen, f"+{s_signed_vn}%")
                _add_unique(variants, seen, f"+{s_signed}pp")
                _add_unique(variants, seen, f"+{s_signed_vn}pp")

    return variants


class ToolResult(BaseModel):
    """Standard envelope returned by every toolkit function."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "error"]
    call_id: str
    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    data: Any = None
    error: Optional[str] = None
    definitions: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False


class LedgerNumber(BaseModel):
    """Single numeric value captured from a tool result with display variants."""

    model_config = ConfigDict(extra="forbid")

    call_id: str
    path: str
    raw: float
    formatted_variants: list[str] = Field(default_factory=list)


class LedgerEntry(BaseModel):
    """Audit record for a single tool invocation stored in ToolLedger."""

    model_config = ConfigDict(extra="forbid")

    call_id: str
    tool: str
    status: Literal["ok", "error"]
    params: dict[str, Any] = Field(default_factory=dict)
    row_count: int = 0
    truncated: bool = False
    recorded_at: str
    origin: Optional[str] = None
    numbers: list[LedgerNumber] = Field(default_factory=list)


def extract_numbers(data: Any, call_id: str, prefix: str = "") -> list[LedgerNumber]:
    """Recursively collect every finite numeric value from sanitized tool data."""
    found: list[LedgerNumber] = []

    def _walk(node: Any, path: str) -> None:
        if node is None or isinstance(node, (bool, np.bool_)):
            return
        if isinstance(node, dict):
            for k, v in node.items():
                child_path = f"{path}.{k}" if path else str(k)
                _walk(v, child_path)
            return
        if isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                child_path = f"{path}[{idx}]" if path else f"[{idx}]"
                _walk(item, child_path)
            return
        if isinstance(node, (int, float, np.integer, np.floating)):
            fval = float(node)
            if math.isnan(fval) or math.isinf(fval):
                return
            fval = 0.0 if fval == 0.0 else fval
            found.append(
                LedgerNumber(
                    call_id=call_id,
                    path=path or "value",
                    raw=fval,
                    formatted_variants=build_number_variants(fval),
                )
            )

    _walk(data, prefix)
    return found


class ToolLedger:
    """Session-scoped ledger tracking all numbers emitted by toolkit calls."""

    def __init__(self, session_id: Optional[str] = None) -> None:
        self.session_id: str = session_id or f"session-{uuid4().hex[:8]}"
        self.entries: list[LedgerEntry] = []
        self._counter: int = 0
        self._result_cache: dict[str, tuple[str, Any]] = {}

    def next_call_id(self) -> str:
        """Allocate the next sequential call_id (e.g., 'c-0001')."""
        self._counter += 1
        return f"c-{self._counter:04d}"

    def record(self, result: ToolResult) -> LedgerEntry:
        """Record a ToolResult and extract all numbers when status == 'ok'."""
        numbers = extract_numbers(result.data, result.call_id) if result.status == "ok" else []
        origin: Optional[str] = None
        if isinstance(result.data, dict):
            raw_origin = result.data.get("origin")
            if isinstance(raw_origin, str) and raw_origin.strip():
                origin = raw_origin.strip()
        entry = LedgerEntry(
            call_id=result.call_id,
            tool=result.tool,
            status=result.status,
            params=sanitize_json_value(result.params),
            row_count=result.row_count,
            truncated=result.truncated,
            recorded_at=datetime.now(timezone.utc).isoformat(),
            origin=origin,
            numbers=numbers,
        )
        self.entries.append(entry)
        if result.status == "ok" and result.tool in _CACHEABLE_TOOLS:
            self._result_cache[result.call_id] = (result.tool, sanitize_json_value(result.data))
            while len(self._result_cache) > _MAX_RESULT_CACHE_ENTRIES:
                oldest_key = next(iter(self._result_cache))
                self._result_cache.pop(oldest_key, None)
        return entry

    def get_entry(self, call_id: str) -> Optional[LedgerEntry]:
        for entry in self.entries:
            if entry.call_id == call_id:
                return entry
        return None

    def get_data(self, call_id: str) -> Optional[Any]:
        """Return in-memory cached data payload for a cacheable tool call, if still retained."""
        hit = self._result_cache.get(call_id)
        return hit[1] if hit is not None else None

    def valid_entries(self, *, exclude_constant_only_calc: bool = False) -> list[LedgerEntry]:
        """Return recorded entries, optionally excluding constant-only calc entries."""
        if not exclude_constant_only_calc:
            return list(self.entries)
        return [
            entry
            for entry in self.entries
            if not (entry.tool == "calc" and entry.origin == "constant_only")
        ]

    def all_numbers(self, *, exclude_constant_only_calc: bool = False) -> list[LedgerNumber]:
        out: list[LedgerNumber] = []
        for entry in self.valid_entries(exclude_constant_only_calc=exclude_constant_only_calc):
            out.extend(entry.numbers)
        return out

    def all_raw_values(self, *, exclude_constant_only_calc: bool = False) -> list[float]:
        return [
            num.raw
            for num in self.all_numbers(exclude_constant_only_calc=exclude_constant_only_calc)
        ]

    def contains_value(
        self,
        value: float,
        tol: float = 1e-6,
        *,
        exclude_constant_only_calc: bool = False,
    ) -> bool:
        return any(
            abs(num.raw - value) <= tol
            for num in self.all_numbers(exclude_constant_only_calc=exclude_constant_only_calc)
        )

    def contains_token(
        self,
        token: str,
        *,
        exclude_constant_only_calc: bool = False,
    ) -> bool:
        target = token.strip()
        return any(
            target in num.formatted_variants
            for num in self.all_numbers(exclude_constant_only_calc=exclude_constant_only_calc)
        )

    def to_dict(self) -> dict[str, Any]:
        return sanitize_json_value(
            {
                "session_id": self.session_id,
                "entry_count": len(self.entries),
                "number_count": sum(len(e.numbers) for e in self.entries),
                "entries": [e.model_dump(mode="python") for e in self.entries],
            }
        )

    def save(self, path: Union[Path, str]) -> Path:
        """Persist ledger to a strict UTF-8 JSON file (e.g., tool_ledger.json)."""
        dst = Path(path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        dst.write_text(payload, encoding="utf-8")
        return dst

    @classmethod
    def load(cls, path: Union[Path, str]) -> "ToolLedger":
        """Restore a ToolLedger previously saved to JSON."""
        src = Path(path)
        raw = json.loads(src.read_text(encoding="utf-8"))
        ledger = cls(session_id=str(raw.get("session_id", f"session-{uuid4().hex[:8]}")))
        max_num = 0
        for item in raw.get("entries", []):
            entry = LedgerEntry.model_validate(item)
            ledger.entries.append(entry)
            if entry.call_id.startswith("c-") and entry.call_id[2:].isdigit():
                max_num = max(max_num, int(entry.call_id[2:]))
        ledger._counter = max(max_num, len(ledger.entries))
        return ledger
