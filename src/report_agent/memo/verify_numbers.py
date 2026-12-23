"""Verify every numeric token and KPI table row in a memo against the session ToolLedger."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional, Union

from report_agent.schemas import SiteConfig
from report_agent.toolkit.envelope import ToolLedger


class MemoVerificationError(ValueError):
    """Raised in strict mode when memo numbers fail verification against ToolLedger."""

    def __init__(self, report: dict[str, Any]) -> None:
        self.report = report
        unmatched = report.get("unmatched", [])
        semantic = report.get("semantic_mismatches", [])
        parts: list[str] = []
        if unmatched:
            tokens = [item["token"] for item in unmatched[:10]]
            parts.append(f"{len(unmatched)} con số không khớp ToolLedger: {tokens}")
        if semantic:
            parts.append(f"{len(semantic)} lỗi sai ngữ nghĩa bảng KPI")
        detail = "; ".join(parts) if parts else "lỗi xác minh số liệu"
        super().__init__(f"Phát hiện {detail}")


# Patterns masked out (replaced with spaces of equal length to preserve alignment)
_MASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Markdown image paths (keep alt text scannable) and URLs
    re.compile(r"\]\([^)]+\)"),
    re.compile(r"https?://\S+"),
    # Tool call IDs like c-0001, c-0012
    re.compile(r"\bc-\d{3,}\b", re.IGNORECASE),
    # ISO dates like 2026-11-02
    re.compile(r"\b20\d{2}-\d{2}-\d{2}\b"),
    # Vietnamese date ranges like 02-08/11, 02–08/11/2026, and dates 02/11, 15/11/2026
    re.compile(r"\b\d{1,2}\s*[–-]\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"),
    re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"),
    # Standalone calendar years 2020..2035
    re.compile(r"\b20(?:2\d|3[0-5])\b"),
    # Leading markdown heading numbering: "## 1.2 Headline" or "# 3. Phát hiện"
    re.compile(r"^#+\s*\d+(?:\.\d+)*\.?\s+"),
    # Leading ordered list markers: "1. ", "2) "
    re.compile(r"^\s*\d+[.)]\s+"),
    # Vietnamese structural labels: Tầng 3, Mục 2, Bước 4, Phần 1, Slide 9, Tuần 1, Thứ 5, Hình 3, Bảng 2
    re.compile(
        r"\b(?:tầng|mục|bước|phần|slide|tuần|thứ|hình|bảng)\s+\d+(?:[–-]\d+)?\b",
        re.IGNORECASE,
    ),
    # Standard editorial reading-time labels from Analyst Playbook headings ("60 giây", "3 phút")
    re.compile(r"\b(?:60\s*giây|3\s*phút)\b", re.IGNORECASE),
)

# Match numeric tokens with optional unit suffix, avoiding hyphenated words/box names.
# Leading +/- is captured only when at start of line or preceded by whitespace or delimiter.
_NUMERIC_TOKEN_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s(\[|:=*`]))"
    r"([+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+[.,]\d+|\d+)(?:%|pp|x|s)?)"
    r"(?![A-Za-z0-9_])"
)

_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


def _mask_non_metric_spans(line: str) -> str:
    masked = line
    for rx in _MASK_PATTERNS:
        masked = rx.sub(lambda m: " " * len(m.group(0)), masked)
    return masked


def _parse_numeric_token(token: str) -> tuple[float, float, bool, bool]:
    """Parse a numeric token into (value, half_ulp_tol, is_unsigned, is_percent)."""
    s = token.strip()
    is_unsigned = not (s.startswith("+") or s.startswith("-"))
    is_percent = False

    if s.endswith("pp"):
        num_str = s[:-2]
    elif s.endswith("%"):
        is_percent = True
        num_str = s[:-1]
    elif s.endswith("x") or s.endswith("s"):
        num_str = s[:-1]
    else:
        num_str = s

    decimals = 0
    if _THOUSANDS_RE.match(num_str):
        cleaned = num_str.replace(",", "")
        if "." in cleaned:
            decimals = len(cleaned.split(".", 1)[1])
    elif "," in num_str and "." not in num_str:
        # Vietnamese comma decimal (e.g. 4,74 or -1,53)
        cleaned = num_str.replace(",", ".")
        decimals = len(cleaned.split(".", 1)[1])
    else:
        cleaned = num_str
        if "." in cleaned:
            decimals = len(cleaned.split(".", 1)[1])

    val = float(cleaned)
    half_ulp_tol = 0.5 * (10.0 ** (-decimals)) + 1e-9
    return val, half_ulp_tol, is_unsigned, is_percent


def _build_threshold_variants(value: float) -> set[str]:
    """Build exact/formatted display variants for a static threshold without rounding < 1 to 0."""
    val = 0.0 if value == 0.0 else float(value)
    abs_val = abs(val)
    variants: set[str] = set()

    if val.is_integer():
        ival = int(val)
        a_ival = abs(ival)
        for s in (str(ival), f"{ival:,}", str(a_ival), f"{a_ival:,}"):
            variants.add(s)
            variants.add(f"{s}%")
            variants.add(f"{s}pp")
        if ival > 0:
            variants.add(f"+{ival}")
            variants.add(f"+{ival:,}")
            variants.add(f"+{ival}%")
            variants.add(f"+{ival}pp")

    for decimals in (1, 2):
        # For non-integer thresholds, skip 1-decimal if it loses precision (e.g., 0.25 -> 0.2)
        if not val.is_integer() and decimals == 1 and abs(round(val, 1) - val) > 1e-9:
            continue
        s_val = f"{val:.{decimals}f}"
        s_abs = f"{abs_val:.{decimals}f}"
        for base in (s_val, s_val.replace(".", ","), s_abs, s_abs.replace(".", ",")):
            variants.add(base)
            variants.add(f"{base}%")
            variants.add(f"{base}pp")
        if val > 0:
            for base in (s_val, s_val.replace(".", ",")):
                variants.add(f"+{base}%")
                variants.add(f"+{base}pp")

    return variants


def _extract_threshold_whitelist(site_cfg: Optional[SiteConfig]) -> set[str]:
    """Extract allowed static threshold tokens from site_cfg.thresholds."""
    if site_cfg is None:
        return set()
    th = site_cfg.thresholds
    values: list[float] = [
        float(th.ctr_good),
        float(th.ctp_good),
        float(th.near_threshold_margin_pct),
        float(th.min_clicks_for_depth),
        float(th.exposure_matched_max_diff_pct),
        float(th.baseline_flat_threshold_pct),
        float(th.growth_ratio_min_abs_pv_wow_pct),
        float(th.mover_min_abs_contrib_pp),
        float(th.waste_view_min_share_pct),
        float(th.waste_view_max_efficiency),
        float(th.material_wow_pct),
    ]
    for vol in th.min_volume_for_wow.values():
        values.append(float(vol.min_click_per_day))
        values.append(float(vol.min_click_w1))
        values.append(float(vol.caution_click_per_day))

    tokens: set[str] = set()
    for val in values:
        tokens.update(_build_threshold_variants(val))
    return tokens


def _matches_ledger_or_whitelist(
    token: str,
    valid_tokens: set[str],
    raw_values: list[float],
    threshold_whitelist: set[str],
) -> bool:
    clean = token.strip()
    if clean in threshold_whitelist or clean in valid_tokens:
        return True

    value, tol, is_unsigned, is_percent = _parse_numeric_token(clean)
    for raw in raw_values:
        if abs(value - raw) <= tol:
            return True
        if is_unsigned and abs(value - abs(raw)) <= tol:
            return True
        if is_percent and abs(raw) <= 1.0:
            scaled = raw * 100.0
            if abs(value - scaled) <= tol:
                return True
            if is_unsigned and abs(value - abs(scaled)) <= tol:
                return True
    return False


_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_HEADING_RE = re.compile(r"^\s*#{1,4}\s+(.+)$")
_BOLD_TITLE_RE = re.compile(r"^\s*\*\*([^*]+)\*\*\s*$")
_MD_STRIP_RE = re.compile(r"[*_`~]+")
_FOOTNOTE_MARKER_RE = re.compile(r"\(\*\d+\)")
_MOB_WORD_RE = re.compile(r"\b(?:mobile|mob)\b", re.IGNORECASE)
_PC_WORD_RE = re.compile(r"\b(?:pc|desktop)\b", re.IGNORECASE)
_TRAILING_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")
_TOTAL_ROW_RE = re.compile(
    r"^(?:tổng|total|toàn\s+bộ|nhóm\s+còn\s+lại|khác|cross-device)\b",
    re.IGNORECASE,
)


def _norm_label(text: str) -> str:
    cleaned = _FOOTNOTE_MARKER_RE.sub("", text)
    cleaned = _MD_STRIP_RE.sub("", cleaned)
    cleaned = cleaned.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _split_md_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [cell.strip() for cell in s.split("|")]


def _detect_device_hint(text: str) -> Optional[str]:
    """Return 'mob', 'pc', or None when text is neutral or mentions both devices."""
    has_mob = bool(_MOB_WORD_RE.search(text))
    has_pc = bool(_PC_WORD_RE.search(text))
    if has_mob and not has_pc:
        return "mob"
    if has_pc and not has_mob:
        return "pc"
    return None


def _classify_kpi_column(header_cell: str) -> Optional[str]:
    """Map a Markdown KPI table column header to a canonical metric key."""
    h = _norm_label(header_cell)
    if not h:
        return None
    if "tỷ trọng view" in h or "ty trong view" in h or "view share" in h:
        return "view_share_pct"
    if "exit view" in h or "exit_view" in h:
        return "exit_view_pct"
    if "user view" in h or "lượt tiếp cận" in h or "luot tiep can" in h:
        return "user_views_per_day"
    if ("view/ngày" in h or "view/ngay" in h) and "user" not in h and "exit" not in h:
        return "views_per_day"
    if ("click/ngày" in h or "click/ngay" in h) and "delta" not in h and "wow" not in h and "chênh" not in h:
        return "clicks_per_day"
    if ("click" in h and "wow" in h) or h in {"wow", "wow (%)", "click wow (%)"}:
        return "click_wow_pct"
    if "ctp" in h and ("wow" in h or "delta" in h):
        return "ctp_wow_pct"
    if "ctp" in h and "pp" not in h and "delta" not in h and "wow" not in h:
        return "ctp_pct"
    if "ctr" in h and "pp" not in h and "delta" not in h and "wow" not in h:
        return "ctr_pct"
    if "đóng góp" in h or "dong gop" in h or "contrib" in h:
        return "contrib_pp"
    if "depth" in h or "độ sâu" in h or "do sau" in h:
        return "click_depth"
    return None


def _add_expected_value(
    bucket: dict[tuple[str, str, str], list[float]],
    device: str,
    box_id: str,
    metric: str,
    raw_val: Any,
) -> None:
    if raw_val is None or isinstance(raw_val, bool):
        return
    if not isinstance(raw_val, (int, float)):
        return
    fval = float(raw_val)
    key = (device, box_id, metric)
    lst = bucket.setdefault(key, [])
    if not any(abs(existing - fval) <= 1e-9 for existing in lst):
        lst.append(fval)


def _register_box_alias(
    alias_map: dict[str, Optional[str]],
    raw_label: Optional[str],
    box_id: str,
) -> None:
    if not raw_label:
        return
    norm = _norm_label(raw_label)
    if not norm:
        return
    if norm not in alias_map:
        alias_map[norm] = box_id
    elif alias_map[norm] != box_id:
        alias_map[norm] = None  # ambiguous alias


def _ingest_box_row(
    expected: dict[tuple[str, str, str], list[float]],
    alias_map: dict[str, Optional[str]],
    dev: str,
    row: dict[str, Any],
) -> None:
    bid = str(row.get("box_id") or "").strip()
    if not bid or not dev:
        return
    _register_box_alias(alias_map, bid, bid)
    for label_key in ("display_name", "display_label"):
        dname = str(row.get(label_key) or "").strip()
        if dname:
            _register_box_alias(alias_map, dname, bid)
            stripped = _TRAILING_PAREN_RE.sub("", dname).strip()
            if stripped and stripped != dname:
                _register_box_alias(alias_map, stripped, bid)

    _add_expected_value(expected, dev, bid, "view_share_pct", row.get("view_share_pct"))
    _add_expected_value(expected, dev, bid, "click_wow_pct", row.get("click_wow_pct"))
    _add_expected_value(expected, dev, bid, "ctr_pct", row.get("ctr_pct"))
    _add_expected_value(expected, dev, bid, "ctr_pct", row.get("ctr_a_pct"))
    _add_expected_value(expected, dev, bid, "ctr_pct", row.get("ctr_b_pct"))
    _add_expected_value(expected, dev, bid, "ctp_pct", row.get("ctp_pct"))
    _add_expected_value(expected, dev, bid, "ctp_wow_pct", row.get("ctp_wow_pct"))
    _add_expected_value(expected, dev, bid, "contrib_pp", row.get("contrib_pp"))
    _add_expected_value(expected, dev, bid, "exit_view_pct", row.get("exit_view_pct"))
    _add_expected_value(expected, dev, bid, "views_per_day", row.get("views_per_day"))
    _add_expected_value(expected, dev, bid, "clicks_per_day", row.get("clicks_per_day"))
    _add_expected_value(expected, dev, bid, "clicks_per_day", row.get("click_per_day_a"))
    _add_expected_value(expected, dev, bid, "clicks_per_day", row.get("click_per_day_b"))
    cpd_a = row.get("click_per_day_a")
    cpd_b = row.get("click_per_day_b")
    if isinstance(cpd_a, (int, float)) and isinstance(cpd_b, (int, float)):
        _add_expected_value(expected, dev, bid, "clicks_per_day", (float(cpd_a) + float(cpd_b)) / 2.0)

    for sub_key in ("combined", "period_b", "period_a"):
        sub = row.get(sub_key)
        if not isinstance(sub, dict):
            continue
        _add_expected_value(expected, dev, bid, "views_per_day", sub.get("views_per_day"))
        _add_expected_value(expected, dev, bid, "user_views_per_day", sub.get("user_views_per_day"))
        _add_expected_value(expected, dev, bid, "clicks_per_day", sub.get("clicks_per_day"))
        _add_expected_value(expected, dev, bid, "ctr_pct", sub.get("ctr_pct"))
        _add_expected_value(expected, dev, bid, "ctp_pct", sub.get("ctp_pct"))
        _add_expected_value(expected, dev, bid, "exit_view_pct", sub.get("exit_view_pct"))
        _add_expected_value(expected, dev, bid, "click_depth", sub.get("click_depth"))

    delta_pct = row.get("delta_pct")
    if isinstance(delta_pct, dict):
        _add_expected_value(expected, dev, bid, "click_wow_pct", delta_pct.get("clicks_per_day"))
        _add_expected_value(expected, dev, bid, "ctp_wow_pct", delta_pct.get("ctp_pct"))


def _build_structured_box_index(
    ledger: ToolLedger,
    site_cfg: Optional[SiteConfig],
) -> tuple[dict[tuple[str, str, str], list[float]], dict[str, Optional[str]]]:
    """Collect structured (device, box_id, metric) -> expected values from cached ledger tool payloads."""
    expected: dict[tuple[str, str, str], list[float]] = {}
    alias_map: dict[str, Optional[str]] = {}

    if site_cfg is not None:
        for box in site_cfg.registry.boxes:
            _register_box_alias(alias_map, box.box_id, box.box_id)
            _register_box_alias(alias_map, box.display_name, box.box_id)
            if box.short_name:
                _register_box_alias(alias_map, box.short_name, box.box_id)
            stripped = _TRAILING_PAREN_RE.sub("", box.display_name).strip()
            if stripped and stripped != box.display_name:
                _register_box_alias(alias_map, stripped, box.box_id)

    for entry in ledger.entries:
        if entry.status != "ok":
            continue
        cached = ledger.get_data(entry.call_id)
        if not isinstance(cached, dict):
            continue

        if entry.tool == "compare_periods" and cached.get("group_by") == "box":
            for row in cached.get("rows") or []:
                if isinstance(row, dict):
                    dev = str(row.get("device") or "").strip().lower()
                    _ingest_box_row(expected, alias_map, dev, row)
        elif entry.tool == "decompose_change":
            dev = str(cached.get("device") or "").strip().lower()
            for mover in cached.get("movers") or []:
                if isinstance(mover, dict):
                    _ingest_box_row(expected, alias_map, dev, mover)
        elif entry.tool == "build_weekly_snapshot":
            app_tables = cached.get("appendix_tables")
            if isinstance(app_tables, dict):
                for dev_key in ("mob", "pc"):
                    dev_rows = app_tables.get(f"rows_{dev_key}") or (
                        app_tables.get(dev_key, {}).get("rows")
                        if isinstance(app_tables.get(dev_key), dict)
                        else None
                    )
                    if isinstance(dev_rows, list):
                        for row in dev_rows:
                            if isinstance(row, dict):
                                _ingest_box_row(expected, alias_map, dev_key, row)
            decomp = cached.get("decomposition")
            if isinstance(decomp, dict):
                for dev_key in ("mob", "pc"):
                    dev_dec = decomp.get(dev_key)
                    if isinstance(dev_dec, dict):
                        for mover_list_key in ("positive_movers", "negative_movers", "movers"):
                            for mover in dev_dec.get(mover_list_key) or []:
                                if isinstance(mover, dict):
                                    _ingest_box_row(expected, alias_map, dev_key, mover)

    return expected, alias_map


def _resolve_box_id(cell_text: str, alias_map: dict[str, Optional[str]]) -> Optional[str]:
    norm = _norm_label(cell_text)
    if not norm or _TOTAL_ROW_RE.match(norm):
        return None
    if norm in alias_map:
        return alias_map[norm]
    stripped = _TRAILING_PAREN_RE.sub("", norm).strip()
    if stripped and stripped in alias_map:
        return alias_map[stripped]
    return None


def _token_matches_expected(token: str, expected_values: list[float]) -> bool:
    value, tol, is_unsigned, is_percent = _parse_numeric_token(token)
    for exp in expected_values:
        if abs(value - exp) <= tol:
            return True
        if is_unsigned and abs(value - abs(exp)) <= tol:
            return True
        if is_percent and abs(exp) <= 1.0:
            scaled = exp * 100.0
            if abs(value - scaled) <= tol:
                return True
            if is_unsigned and abs(value - abs(scaled)) <= tol:
                return True
    return False


def verify_table_rows(
    markdown: str,
    ledger: ToolLedger,
    *,
    site_cfg: Optional[SiteConfig] = None,
) -> list[dict[str, Any]]:
    """Cross-check Markdown KPI Appendix table rows against structured ToolLedger box metrics.

    Catches cross-box or cross-device number swaps even when every individual number exists
    somewhere in ToolLedger.
    """
    expected, alias_map = _build_structured_box_index(ledger, site_cfg)
    if not expected:
        return []

    available_devices = sorted({dev for dev, _, _ in expected.keys()})
    mismatches: list[dict[str, Any]] = []

    lines = markdown.splitlines()
    n = len(lines)
    i = 0
    in_code_fence = False
    current_device: Optional[str] = None

    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            i += 1
            continue
        if in_code_fence:
            i += 1
            continue

        h_match = _HEADING_RE.match(stripped)
        if h_match:
            heading_text = h_match.group(1)
            has_mob = bool(_MOB_WORD_RE.search(heading_text))
            has_pc = bool(_PC_WORD_RE.search(heading_text))
            if has_mob and not has_pc:
                current_device = "mob"
            elif has_pc and not has_mob:
                current_device = "pc"
            elif has_mob and has_pc:
                current_device = None
            i += 1
            continue

        b_match = _BOLD_TITLE_RE.match(stripped)
        if b_match:
            hint = _detect_device_hint(b_match.group(1))
            if hint is not None:
                current_device = hint
            i += 1
            continue

        # Detect Markdown table
        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            header_cells = _split_md_table_row(stripped)
            i += 2
            body_lines: list[tuple[int, list[str]]] = []
            while i < n and lines[i].strip().startswith("|"):
                body_lines.append((i + 1, _split_md_table_row(lines[i])))
                i += 1

            # Identify Box column, optional Device column, and recognized metric columns
            box_col_idx: Optional[int] = None
            dev_col_idx: Optional[int] = None
            metric_cols: dict[int, str] = {}

            for col_idx, h_cell in enumerate(header_cells):
                nh = _norm_label(h_cell)
                if box_col_idx is None and "box" in nh and "user" not in nh and "tỷ trọng" not in nh and "ty trong" not in nh:
                    box_col_idx = col_idx
                    continue
                if dev_col_idx is None and any(k in nh for k in ("nền tảng", "nen tang", "thiết bị", "thiet bi", "device")):
                    dev_col_idx = col_idx
                    continue
                metric_key = _classify_kpi_column(h_cell)
                if metric_key is not None:
                    metric_cols[col_idx] = metric_key

            if box_col_idx is None or not metric_cols:
                continue

            for row_line_no, row_cells in body_lines:
                if box_col_idx >= len(row_cells):
                    continue
                raw_box_cell = row_cells[box_col_idx]
                box_id = _resolve_box_id(raw_box_cell, alias_map)
                if box_id is None:
                    continue

                row_device = current_device
                if dev_col_idx is not None and dev_col_idx < len(row_cells):
                    cell_dev_hint = _detect_device_hint(row_cells[dev_col_idx])
                    if cell_dev_hint is not None:
                        row_device = cell_dev_hint
                if row_device is None and len(available_devices) == 1:
                    row_device = available_devices[0]

                for col_idx, metric_key in metric_cols.items():
                    if col_idx >= len(row_cells):
                        continue
                    cell_clean = _FOOTNOTE_MARKER_RE.sub("", row_cells[col_idx])
                    cell_clean = _MD_STRIP_RE.sub("", cell_clean).strip()
                    if not cell_clean or cell_clean.lower() in {"n/m", "-", "—", "n/a"}:
                        continue
                    tokens = [m.group(1) for m in _NUMERIC_TOKEN_RE.finditer(cell_clean)]
                    if len(tokens) != 1:
                        continue
                    tok = tokens[0]

                    if row_device is not None:
                        exp_vals = expected.get((row_device, box_id, metric_key), [])
                        if not exp_vals:
                            continue
                        if not _token_matches_expected(tok, exp_vals):
                            mismatches.append(
                                {
                                    "line": row_line_no,
                                    "device": row_device,
                                    "box_id": box_id,
                                    "box_label": raw_box_cell,
                                    "column": header_cells[col_idx],
                                    "metric": metric_key,
                                    "found_token": tok,
                                    "expected_values": [round(v, 4) for v in exp_vals],
                                    "message": (
                                        f"Sai ngữ nghĩa bảng tại dòng {row_line_no} "
                                        f"({row_device} / {raw_box_cell} / cột '{header_cells[col_idx]}'): "
                                        f"ghi '{tok}' nhưng ToolLedger ghi nhận "
                                        f"{[round(v, 2) for v in exp_vals]}."
                                    ),
                                }
                            )
                    else:
                        # Ambiguous device section: check union across available devices
                        union_vals: list[float] = []
                        for dev_cand in available_devices:
                            union_vals.extend(expected.get((dev_cand, box_id, metric_key), []))
                        if not union_vals:
                            continue
                        if not _token_matches_expected(tok, union_vals):
                            mismatches.append(
                                {
                                    "line": row_line_no,
                                    "device": "unknown",
                                    "box_id": box_id,
                                    "box_label": raw_box_cell,
                                    "column": header_cells[col_idx],
                                    "metric": metric_key,
                                    "found_token": tok,
                                    "expected_values": [round(v, 4) for v in union_vals],
                                    "message": (
                                        f"Sai ngữ nghĩa bảng tại dòng {row_line_no} "
                                        f"({raw_box_cell} / cột '{header_cells[col_idx]}'): "
                                        f"ghi '{tok}' không khớp giá trị ToolLedger "
                                        f"{[round(v, 2) for v in union_vals]}."
                                    ),
                                }
                            )
            continue

        i += 1

    return mismatches


_SCORECARD_FIELDS: tuple[str, ...] = (
    "pv_w1_per_day",
    "pv_w2_per_day",
    "pv_wow_pct",
    "users_w1_per_day",
    "users_w2_per_day",
    "users_wow_pct",
    "detail_views_w1_per_day",
    "detail_views_w2_per_day",
    "detail_views_wow_pct",
    "detail_clicks_w1_per_day",
    "detail_clicks_w2_per_day",
    "detail_clicks_delta_per_day",
    "detail_clicks_wow_pct",
    "detail_ctr_w1_pct",
    "detail_ctr_w2_pct",
    "detail_ctr_delta_pp",
    "detail_internal_click_share_pct",
)
_SCORECARD_SEP_RE = re.compile(r"(?:->|[→·—]|\s[–-]\s)")


def _add_scorecard_expected(
    bucket: dict[tuple[str, str], list[float]],
    device: str,
    field: str,
    raw_val: Any,
) -> None:
    if raw_val is None or isinstance(raw_val, bool):
        return
    if not isinstance(raw_val, (int, float)):
        return
    fval = float(raw_val)
    key = (device, field)
    lst = bucket.setdefault(key, [])
    if not any(abs(existing - fval) <= 1e-9 for existing in lst):
        lst.append(fval)


def _build_structured_scorecard_index(
    ledger: ToolLedger,
) -> dict[tuple[str, str], list[float]]:
    """Collect structured (device, scorecard_field) -> expected values from build_weekly_snapshot payloads."""
    expected: dict[tuple[str, str], list[float]] = {}
    for entry in ledger.entries:
        if entry.status != "ok" or entry.tool != "build_weekly_snapshot":
            continue
        cached = ledger.get_data(entry.call_id)
        if not isinstance(cached, dict):
            continue
        sc = cached.get("baseline_scorecard")
        if not isinstance(sc, dict):
            continue
        rows = sc.get("rows")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            dev = str(row.get("device") or "").strip().lower()
            if dev not in {"mob", "pc"}:
                dev = _detect_device_hint(str(row.get("device_label") or "")) or ""
            if dev not in {"mob", "pc"}:
                continue
            for field in _SCORECARD_FIELDS:
                _add_scorecard_expected(expected, dev, field, row.get(field))
    return expected


def _classify_scorecard_column(header_cell: str) -> Optional[str]:
    """Map a Baseline Scorecard 2x7 column header to a canonical metric family."""
    h = _norm_label(header_cell)
    if not h:
        return None
    if re.search(r"\bpv\b", h) or "pageview" in h:
        return "pv"
    if ("user" in h or "người dùng" in h or "nguoi dung" in h) and "view" not in h and "box" not in h:
        return "users"
    if ("tỷ trọng" in h or "ty trong" in h or "share" in h) and (
        "detail" in h or "nội bộ" in h or "noi bo" in h or "click" in h
    ):
        return "detail_internal_click_share"
    if "view" in h and "detail" in h and "exit" not in h and "tỷ trọng" not in h and "ty trong" not in h:
        return "detail_views"
    if "click" in h and "detail" in h:
        return "detail_clicks"
    if "ctr" in h:
        return "detail_ctr"
    return None


def _extract_scorecard_cell_tokens(cell: str) -> list[str]:
    cleaned = _FOOTNOTE_MARKER_RE.sub("", cell)
    cleaned = _MD_STRIP_RE.sub("", cleaned)
    cleaned = _SCORECARD_SEP_RE.sub(" ", cleaned).strip()
    if not cleaned or cleaned.lower() in {"n/m", "-", "—", "n/a"}:
        return []
    return [m.group(1) for m in _NUMERIC_TOKEN_RE.finditer(cleaned)]


def _scorecard_token_checks(
    col_family: str,
    header_norm: str,
    tokens: list[str],
    device: str,
    expected: dict[tuple[str, str], list[float]],
) -> list[tuple[str, str, list[float]]]:
    """Build (token, metric_field, expected_values) checks for all numeric tokens in one Scorecard cell."""

    def _exp(*fields: str) -> list[float]:
        out: list[float] = []
        for f in fields:
            for v in expected.get((device, f), []):
                if not any(abs(existing - v) <= 1e-9 for existing in out):
                    out.append(v)
        return out

    pp_tokens = [t for t in tokens if t.endswith("pp")]
    pct_tokens = [t for t in tokens if t.endswith("%")]
    count_tokens = [t for t in tokens if not t.endswith("pp") and not t.endswith("%")]
    has_w1 = bool(re.search(r"\bw1\b", header_norm))
    has_w2 = bool(re.search(r"\bw2\b", header_norm))

    checks: list[tuple[str, str, list[float]]] = []

    if col_family in {"pv", "users", "detail_views"}:
        w1_f = f"{col_family}_w1_per_day"
        w2_f = f"{col_family}_w2_per_day"
        wow_f = f"{col_family}_wow_pct"
        if len(count_tokens) == 2:
            checks.append((count_tokens[0], w1_f, _exp(w1_f)))
            checks.append((count_tokens[1], w2_f, _exp(w2_f)))
        elif len(count_tokens) == 1:
            if has_w2 and not has_w1:
                checks.append((count_tokens[0], w2_f, _exp(w2_f)))
            elif has_w1 and not has_w2:
                checks.append((count_tokens[0], w1_f, _exp(w1_f)))
            else:
                checks.append((count_tokens[0], w2_f, _exp(w2_f, w1_f)))
        else:
            for tok in count_tokens:
                checks.append((tok, w2_f, _exp(w1_f, w2_f)))
        for tok in pct_tokens:
            checks.append((tok, wow_f, _exp(wow_f)))
        return checks

    if col_family == "detail_clicks":
        w1_f = "detail_clicks_w1_per_day"
        w2_f = "detail_clicks_w2_per_day"
        delta_f = "detail_clicks_delta_per_day"
        wow_f = "detail_clicks_wow_pct"
        if len(count_tokens) == 2:
            if count_tokens[1].startswith(("+", "-")):
                checks.append((count_tokens[0], w2_f, _exp(w2_f, w1_f)))
                checks.append((count_tokens[1], delta_f, _exp(delta_f)))
            else:
                checks.append((count_tokens[0], w1_f, _exp(w1_f)))
                checks.append((count_tokens[1], w2_f, _exp(w2_f)))
        elif len(count_tokens) == 1:
            tok = count_tokens[0]
            if tok.startswith(("+", "-")):
                checks.append((tok, delta_f, _exp(delta_f)))
            elif has_w2 and not has_w1:
                checks.append((tok, w2_f, _exp(w2_f)))
            elif has_w1 and not has_w2:
                checks.append((tok, w1_f, _exp(w1_f)))
            else:
                checks.append((tok, w2_f, _exp(w2_f, w1_f)))
        elif len(count_tokens) >= 3:
            checks.append((count_tokens[0], w1_f, _exp(w1_f)))
            checks.append((count_tokens[1], w2_f, _exp(w2_f)))
            for tok in count_tokens[2:]:
                checks.append((tok, delta_f, _exp(delta_f, w1_f, w2_f)))
        for tok in pct_tokens:
            checks.append((tok, wow_f, _exp(wow_f)))
        return checks

    if col_family == "detail_ctr":
        w1_f = "detail_ctr_w1_pct"
        w2_f = "detail_ctr_w2_pct"
        delta_f = "detail_ctr_delta_pp"
        if len(pct_tokens) == 2:
            checks.append((pct_tokens[0], w1_f, _exp(w1_f)))
            checks.append((pct_tokens[1], w2_f, _exp(w2_f)))
        elif len(pct_tokens) == 1:
            if has_w2 and not has_w1:
                checks.append((pct_tokens[0], w2_f, _exp(w2_f)))
            elif has_w1 and not has_w2:
                checks.append((pct_tokens[0], w1_f, _exp(w1_f)))
            else:
                checks.append((pct_tokens[0], w2_f, _exp(w1_f, w2_f)))
        else:
            for tok in pct_tokens:
                checks.append((tok, w2_f, _exp(w1_f, w2_f)))
        for tok in pp_tokens:
            checks.append((tok, delta_f, _exp(delta_f)))
        return checks

    if col_family == "detail_internal_click_share":
        share_f = "detail_internal_click_share_pct"
        for tok in pct_tokens:
            checks.append((tok, share_f, _exp(share_f)))
        return checks

    return checks


def verify_scorecard_rows(
    markdown: str,
    ledger: ToolLedger,
) -> list[dict[str, Any]]:
    """Cross-check Baseline Scorecard 2x7 (Mobile Web / PC Desktop) rows against build_weekly_snapshot.

    Catches Mobile <-> PC swaps on PV / Users / View Detail / Click Detail / CTR / Detail Share
    even when a cell contains 2-3 numeric tokens and every number exists somewhere in ToolLedger.
    """
    expected = _build_structured_scorecard_index(ledger)
    if not expected:
        return []

    mismatches: list[dict[str, Any]] = []
    lines = markdown.splitlines()
    n = len(lines)
    i = 0
    in_code_fence = False

    while i < n:
        stripped = lines[i].strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            i += 1
            continue
        if in_code_fence:
            i += 1
            continue

        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            header_cells = _split_md_table_row(stripped)
            i += 2
            body_lines: list[tuple[int, list[str]]] = []
            while i < n and lines[i].strip().startswith("|"):
                body_lines.append((i + 1, _split_md_table_row(lines[i])))
                i += 1

            box_col_idx: Optional[int] = None
            dev_col_idx: Optional[int] = None
            scorecard_cols: dict[int, tuple[str, str]] = {}

            for col_idx, h_cell in enumerate(header_cells):
                nh = _norm_label(h_cell)
                if box_col_idx is None and "box" in nh and "user" not in nh and "tỷ trọng" not in nh and "ty trong" not in nh:
                    box_col_idx = col_idx
                    continue
                if dev_col_idx is None and any(
                    k in nh for k in ("nền tảng", "nen tang", "thiết bị", "thiet bi", "device")
                ):
                    dev_col_idx = col_idx
                    continue
                col_family = _classify_scorecard_column(h_cell)
                if col_family is not None:
                    scorecard_cols[col_idx] = (col_family, nh)

            if box_col_idx is not None or dev_col_idx is None or not scorecard_cols:
                continue
            # Avoid false positives on a non-scorecard single-box table that only has | Nền tảng | CTR (%) |
            if len(scorecard_cols) == 1:
                only_family, only_nh = next(iter(scorecard_cols.values()))
                if only_family == "detail_ctr" and "detail" not in only_nh and "chung" not in only_nh:
                    continue

            for row_line_no, row_cells in body_lines:
                if dev_col_idx >= len(row_cells):
                    continue
                raw_dev_cell = row_cells[dev_col_idx]
                row_device = _detect_device_hint(raw_dev_cell)
                if row_device not in {"mob", "pc"}:
                    continue

                for col_idx, (col_family, header_norm) in scorecard_cols.items():
                    if col_idx >= len(row_cells):
                        continue
                    tokens = _extract_scorecard_cell_tokens(row_cells[col_idx])
                    if not tokens:
                        continue
                    for tok, metric_field, exp_vals in _scorecard_token_checks(
                        col_family, header_norm, tokens, row_device, expected
                    ):
                        if not exp_vals:
                            continue
                        if not _token_matches_expected(tok, exp_vals):
                            mismatches.append(
                                {
                                    "line": row_line_no,
                                    "table": "baseline_scorecard",
                                    "device": row_device,
                                    "row_label": raw_dev_cell,
                                    "column": header_cells[col_idx],
                                    "metric": metric_field,
                                    "found_token": tok,
                                    "expected_values": [round(v, 4) for v in exp_vals],
                                    "message": (
                                        f"Sai ngữ nghĩa bảng Scorecard tại dòng {row_line_no} "
                                        f"({row_device} / {raw_dev_cell} / cột '{header_cells[col_idx]}' / {metric_field}): "
                                        f"ghi '{tok}' nhưng ToolLedger ghi nhận "
                                        f"{[round(v, 2) for v in exp_vals]}."
                                    ),
                                }
                            )
            continue

        i += 1

    return mismatches


def verify_numbers(
    markdown: str,
    ledger: ToolLedger,
    *,
    site_cfg: Optional[SiteConfig] = None,
    output_path: Optional[Union[Path, str]] = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Check that every numeric claim and KPI table row in a Markdown memo matches ToolLedger.

    Excludes `calc` entries tagged with `origin == 'constant_only'` to prevent reward hacking,
    and automatically whitelists static thresholds from `site_cfg.thresholds` when provided.

    Returns:
        {
          "ok": bool,
          "strict": bool,
          "unmatched": [{"token": str, "context": str, "line": int}],
          "semantic_mismatches": [...],
          "coverage": {...}
        }
    """
    valid_entries = ledger.valid_entries(exclude_constant_only_calc=True)
    valid_numbers = ledger.all_numbers(exclude_constant_only_calc=True)
    raw_values = [num.raw for num in valid_numbers]
    valid_tokens: set[str] = {tok for num in valid_numbers for tok in num.formatted_variants}
    threshold_whitelist = _extract_threshold_whitelist(site_cfg)

    unmatched: list[dict[str, Any]] = []
    total_tokens = 0
    matched_tokens = 0

    in_code_fence = False
    for line_no, raw_line in enumerate(markdown.splitlines(), start=1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            continue
        if in_code_fence:
            continue

        # Ignore pure markdown table separator lines (| --- | ---: |)
        if stripped.startswith("|") and set(stripped) <= set("|-: "):
            continue

        masked = _mask_non_metric_spans(raw_line)
        for match in _NUMERIC_TOKEN_RE.finditer(masked):
            token = match.group(1)
            total_tokens += 1
            if _matches_ledger_or_whitelist(token, valid_tokens, raw_values, threshold_whitelist):
                matched_tokens += 1
            else:
                ctx = stripped[:160]
                unmatched.append(
                    {
                        "token": token,
                        "context": ctx,
                        "line": line_no,
                    }
                )

    semantic_mismatches = (
        verify_table_rows(markdown, ledger, site_cfg=site_cfg)
        + verify_scorecard_rows(markdown, ledger)
    )
    unmatched_count = len(unmatched)
    match_rate_pct = round((matched_tokens / total_tokens) * 100.0, 2) if total_tokens > 0 else 100.0
    report: dict[str, Any] = {
        "ok": unmatched_count == 0 and len(semantic_mismatches) == 0,
        "strict": bool(strict),
        "unmatched": unmatched,
        "semantic_mismatches": semantic_mismatches,
        "coverage": {
            "total_tokens": total_tokens,
            "matched_tokens": matched_tokens,
            "unmatched_tokens": unmatched_count,
            "semantic_mismatches_count": len(semantic_mismatches),
            "match_rate_pct": match_rate_pct,
            "ledger_entries": len(valid_entries),
            "ledger_numbers": len(raw_values),
        },
    }

    if output_path is not None:
        dst = Path(output_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )

    if strict and not report["ok"]:
        raise MemoVerificationError(report)

    return report
