"""Verify every numeric token in a memo against the session ToolLedger."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional, Union

from report_agent.toolkit.envelope import ToolLedger


class MemoVerificationError(ValueError):
    """Raised in strict mode when one or more memo numbers are missing from ToolLedger."""

    def __init__(self, report: dict[str, Any]) -> None:
        self.report = report
        tokens = [item["token"] for item in report.get("unmatched", [])[:10]]
        super().__init__(
            f"Phát hiện {len(report.get('unmatched', []))} con số không khớp ToolLedger: {tokens}"
        )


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


def _matches_ledger(token: str, ledger: ToolLedger, raw_values: list[float]) -> bool:
    if ledger.contains_token(token):
        return True

    value, tol, is_unsigned, is_percent = _parse_numeric_token(token)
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


def verify_numbers(
    markdown: str,
    ledger: ToolLedger,
    *,
    output_path: Optional[Union[Path, str]] = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Check that every numeric claim in a Markdown memo matches a ToolLedger value.

    Returns:
        {
          "ok": bool,
          "strict": bool,
          "unmatched": [{"token": str, "context": str, "line": int}],
          "coverage": {...}
        }
    """
    raw_values = ledger.all_raw_values()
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
            # Skip bare single-digit markdown artifacts like lone '0' in empty headings? No, keep real numeric claims.
            # Skip trailing punctuation if somehow glued (regex already restricts to valid suffix).
            total_tokens += 1
            if _matches_ledger(token, ledger, raw_values):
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

    unmatched_count = len(unmatched)
    match_rate_pct = round((matched_tokens / total_tokens) * 100.0, 2) if total_tokens > 0 else 100.0
    report: dict[str, Any] = {
        "ok": unmatched_count == 0,
        "strict": bool(strict),
        "unmatched": unmatched,
        "coverage": {
            "total_tokens": total_tokens,
            "matched_tokens": matched_tokens,
            "unmatched_tokens": unmatched_count,
            "match_rate_pct": match_rate_pct,
            "ledger_entries": len(ledger.entries),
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
