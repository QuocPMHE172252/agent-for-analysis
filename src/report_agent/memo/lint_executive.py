"""Executive-surface linter for boss-facing Weekly Analyst Memos."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional, Union

from report_agent.schemas import SiteConfig

_MASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Markdown image paths (keep alt text scannable) and URLs
    re.compile(r"\]\([^)]+\)"),
    re.compile(r"https?://\S+"),
)

_RAW_CALL_ID_RE = re.compile(r"\bc-\d{3,}\b", re.IGNORECASE)

_CODE_SYNTAX_RE = re.compile(
    r"(?:=\s*(?:true|false)\b"
    r"|=="
    r"|=\s*\[\s*\]"
    r"|\binsufficient_history\b"
    r"|\bui_layout\.[A-Za-z0-9_.]*"
    r"|\bis_caution_volume\b"
    r"|\beligible_for_wow\b"
    r"|\bcontrib_pp\b"
    r"|\bleave_one_pair_out(?:_wow_pct)?\b"
    r"|\bdays_up(?:_label)?\b"
    r"|\bretention_proxy\b"
    r"|\bexposure_matched\b"
    r"|\b(?:box|site)_missing_dates\b"
    r"|\bis_partial_day\b"
    r"|\bmissing_dates\b)",
    re.IGNORECASE,
)

_HEAVY_DECIMAL_RE = re.compile(
    r"(?<![A-Za-z0-9_.,])([+-]?(?:\d{1,3}(?:,\d{3})+|\d{4,})\.\d+)(?!\s*(?:%|pp\b|x\b|s\b))(?![A-Za-z0-9_])"
)

_AMBIG_ROBUST_LOW_RE = re.compile(
    r"(?<!không\s)(?<!chưa\s)\bbền\s*\(\s*[0-4]\s*/\s*7(?:\s*ngày)?\s*\)",
    re.IGNORECASE,
)
_AMBIG_ROBUST_HIGH_UNEXPLAINED_RE = re.compile(
    r"\b(?:không|chưa)\s+bền\s*\(\s*(?:(?:tăng|giảm)\s+)?[5-7]\s*/\s*7(?:\s*ngày)?\s*\)",
    re.IGNORECASE,
)
_ROBUST_EXPLANATION_RE = re.compile(
    r"(?:—|–|\bnhưng\b|\bdo\b|\bvì\b|\bbỏ\b|\bloại\b|\bhụt\b|\bđảo\b|50%|\bchi\s+phối\b)",
    re.IGNORECASE,
)

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
_QUESTION_HEADING_RE = re.compile(r"câu\s+hỏi", re.IGNORECASE)
_PCT_TOKEN_RE = re.compile(r"[+-]?\d+(?:[.,]\d+)?%")


def _mask_links_and_paths(line: str) -> str:
    masked = line
    for rx in _MASK_PATTERNS:
        masked = rx.sub(lambda m: " " * len(m.group(0)), masked)
    return masked


def _build_box_id_specs(site_cfg: Optional[SiteConfig]) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    if site_cfg is not None:
        for box in site_cfg.registry.boxes:
            entries.append((box.box_id, box.short_name or box.display_name, box.display_name))
    entries.append(("cross_device_known", "Cross-device (đã biết)", "Cross-device (đã biết)"))
    entries.sort(key=lambda item: len(item[0]), reverse=True)
    return entries


def lint_executive(
    markdown: str,
    *,
    site_cfg: Optional[SiteConfig] = None,
    output_path: Optional[Union[Path, str]] = None,
) -> dict[str, Any]:
    """Scan boss-facing memo Markdown for technical jargon, raw IDs, and readability issues.

    Rules:
      1. raw_call_id
      2. raw_box_id
      3. code_syntax_jargon
      4. heavy_decimals_on_counts
      5. ambiguous_robust_label
      6. repeated_pct_in_questions
    """
    warnings: list[dict[str, Any]] = []
    box_specs = _build_box_id_specs(site_cfg)
    box_patterns: list[tuple[str, str, str, re.Pattern[str]]] = [
        (
            bid,
            label,
            disp,
            re.compile(rf"(?<![A-Za-z0-9_]){re.escape(bid)}(?![A-Za-z0-9_])", re.IGNORECASE),
        )
        for bid, label, disp in box_specs
    ]

    in_code_fence = False
    in_question_section = False
    question_level = 0
    question_line = 0
    question_heading = ""
    question_pct_tokens: list[str] = []

    def _flush_question_section() -> None:
        nonlocal in_question_section, question_level, question_line, question_heading, question_pct_tokens
        if in_question_section and len(question_pct_tokens) >= 3:
            sample = ", ".join(question_pct_tokens[:6])
            warnings.append(
                {
                    "rule": "repeated_pct_in_questions",
                    "line": question_line,
                    "match": f"{len(question_pct_tokens)} token % ({sample})",
                    "message": (
                        "Mục Câu hỏi chứa >= 3 con số '%' — tránh lặp lại số chi tiết từ Mục 1; "
                        "nên dẫn chiếu ngắn gọn (vd: xem Phát hiện X)."
                    ),
                    "context": question_heading[:160],
                }
            )
        in_question_section = False
        question_level = 0
        question_line = 0
        question_heading = ""
        question_pct_tokens = []

    for line_no, raw_line in enumerate(markdown.splitlines(), start=1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            continue
        if in_code_fence:
            continue

        # Track question section boundaries on headings
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            heading_text = h_match.group(2).strip()
            if in_question_section and level <= question_level:
                _flush_question_section()
            if not in_question_section and _QUESTION_HEADING_RE.search(heading_text):
                in_question_section = True
                question_level = level
                question_line = line_no
                question_heading = stripped
                question_pct_tokens = []

        masked = _mask_links_and_paths(raw_line)
        ctx = stripped[:160]

        if in_question_section and not h_match:
            question_pct_tokens.extend(_PCT_TOKEN_RE.findall(masked))

        # 1. raw_call_id
        for m in _RAW_CALL_ID_RE.finditer(masked):
            warnings.append(
                {
                    "rule": "raw_call_id",
                    "line": line_no,
                    "match": m.group(0),
                    "message": (
                        f"Phát hiện mã tham chiếu kỹ thuật '{m.group(0)}'. "
                        "Hãy bỏ khỏi memo gửi lãnh đạo (truy vết đã lưu trong audit/tool_ledger.json)."
                    ),
                    "context": ctx,
                }
            )

        # 2. raw_box_id
        for bid, label, disp, rx in box_patterns:
            for m in rx.finditer(masked):
                tok = m.group(0)
                if tok != tok.lower():
                    win_start = max(0, m.start() - len(disp) - 4)
                    win_end = min(len(masked), m.end() + len(disp) + 4)
                    if disp.lower() in masked[win_start:win_end].lower():
                        continue
                warnings.append(
                    {
                        "rule": "raw_box_id",
                        "line": line_no,
                        "match": tok,
                        "message": (
                            f"Phát hiện box_id thô '{tok}'. "
                            f"Hãy thay bằng tên tiếng Việt '{label}' (hoặc '{disp}')."
                        ),
                        "context": ctx,
                    }
                )

        # 3. code_syntax_jargon
        for m in _CODE_SYNTAX_RE.finditer(masked):
            warnings.append(
                {
                    "rule": "code_syntax_jargon",
                    "line": line_no,
                    "match": m.group(0),
                    "message": (
                        f"Phát hiện cú pháp/cờ kỹ thuật '{m.group(0)}'. "
                        "Hãy diễn đạt bằng tiếng Việt tự nhiên cho lãnh đạo."
                    ),
                    "context": ctx,
                }
            )

        # 4. heavy_decimals_on_counts
        for m in _HEAVY_DECIMAL_RE.finditer(masked):
            warnings.append(
                {
                    "rule": "heavy_decimals_on_counts",
                    "line": line_no,
                    "match": m.group(1),
                    "message": (
                        f"Số lượng lớn '{m.group(1)}' còn phần thập phân. "
                        "Hãy làm tròn về số nguyên gọn (vd: 43,501 hoặc -1,606)."
                    ),
                    "context": ctx,
                }
            )

        # 5. ambiguous_robust_label
        for m in _AMBIG_ROBUST_LOW_RE.finditer(masked):
            warnings.append(
                {
                    "rule": "ambiguous_robust_label",
                    "line": line_no,
                    "match": m.group(0),
                    "message": (
                        f"Nhãn độ bền '{m.group(0)}' dễ hiểu nhầm ngược chiều. "
                        "Hãy ghi rõ chiều ngày (vd: 'Bền (giảm 7/7 ngày)')."
                    ),
                    "context": ctx,
                }
            )

        for m in _AMBIG_ROBUST_HIGH_UNEXPLAINED_RE.finditer(masked):
            after = masked[m.end() :]
            cell_rest = after.split("|", 1)[0]
            if not _ROBUST_EXPLANATION_RE.search(cell_rest):
                warnings.append(
                    {
                        "rule": "ambiguous_robust_label",
                        "line": line_no,
                        "match": m.group(0),
                        "message": (
                            f"Nhãn '{m.group(0)}' thiếu lý do trượt độ bền. "
                            "Hãy dùng robust_summary_vi (vd: nêu bỏ ngày chi phối đảo dấu / hụt >50% biên độ)."
                        ),
                        "context": ctx,
                    }
                )

    _flush_question_section()

    summary_by_rule: dict[str, int] = {}
    for item in warnings:
        rule = str(item["rule"])
        summary_by_rule[rule] = summary_by_rule.get(rule, 0) + 1

    report: dict[str, Any] = {
        "ok": len(warnings) == 0,
        "warning_count": len(warnings),
        "warnings": warnings,
        "summary_by_rule": summary_by_rule,
    }

    if output_path is not None:
        dst = Path(output_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )

    return report
