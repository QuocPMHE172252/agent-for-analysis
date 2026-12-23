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
    r"|\bmissing_dates\b"
    r"|\bsingle_day_spike\b"
    r"|\brobust_fail\b"
    r"|\bplatform_divergence\b"
    r"|\bstructural_gap\b"
    r"|\balg_self_critique\b"
    r"|\bneeds_human_review\b"
    r"|\bneeds_revision\b)",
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
_HEADLINE_HEADING_RE = re.compile(r"^headline\b", re.IGNORECASE)
_FINDING_HEADING_RE = re.compile(r"\bphát\s+hiện\b", re.IGNORECASE)
_ACTION_HEADING_RE = re.compile(r"(?:bảng\s+giao\s+việc|action\s+plan)", re.IGNORECASE)
_APPENDIX_HEADING_RE = re.compile(r"\bphụ\s+lục\b", re.IGNORECASE)
_ACTION_PRIORITY_COL_RE = re.compile(r"(?:ưu\s+tiên|\bpriority\b|mức\s+độ)", re.IGNORECASE)
_ACTION_OWNER_COL_RE = re.compile(r"(?:đầu\s+mối|bộ\s+phận|\bowner\b|phụ\s+trách)", re.IGNORECASE)
_USER_BOX_DAYS_RE = re.compile(r"\buser-box-days\b", re.IGNORECASE)
_QUESTION_HEADING_RE = re.compile(r"câu\s+hỏi", re.IGNORECASE)
_PCT_TOKEN_RE = re.compile(r"[+-]?\d+(?:[.,]\d+)?%")

_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_MD_INLINE_STRIP_RE = re.compile(r"[*_`~]+")
_CTP_WOW_COL_RE = re.compile(r"(?:\bctp\b.*\bwow\b|\bwow\b.*\bctp\b)", re.IGNORECASE)
_CTP_WORD_RE = re.compile(r"\bctp\b", re.IGNORECASE)
_CTP_DELTA_WORD_RE = re.compile(
    r"(?:\bwow\b|\bdelta\b|biến\s+động|chênh\s+lệch|\bpp\b)",
    re.IGNORECASE,
)

_PROSE_BULLET_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_BULLET_NON_METRIC_MASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Tool call IDs like c-0001
    re.compile(r"\bc-\d{3,}\b", re.IGNORECASE),
    # Identifier ranges like boxcate1–13
    re.compile(r"\b[A-Za-z_]+\d+\s*[–-]\s*\d+\b"),
    # ISO dates like 2026-11-02
    re.compile(r"\b20\d{2}-\d{2}-\d{2}\b"),
    # Vietnamese date ranges like 02-08/11, 02–15/11/2026, and dates/day-ratios like 12/11, 6/7
    re.compile(r"\b\d{1,2}\s*[–-]\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"),
    re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"),
    # Standalone calendar years 2020..2035
    re.compile(r"\b20(?:2\d|3[0-5])\b"),
    # Footnote markers like (*1) and task refs like #1, #1–#3
    re.compile(r"\(\*\d+\)"),
    re.compile(r"#\d+(?:\s*[–-]\s*#?\d+)?"),
    # Vietnamese structural labels: Tầng 3, Mục 2, Bước 4, Phần 1, Slide 9, Tuần 1, Thứ 5, Hình 3, Bảng 2, Phát hiện 1
    re.compile(
        r"\b(?:tầng|mục|bước|phần|slide|tuần|thứ|hình|bảng|phát\s+hiện)\s+\d+(?:[–-]\d+)?\b",
        re.IGNORECASE,
    ),
)
_BULLET_NUMBER_TOKEN_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s(\[|:=*`–—→,;]))"
    r"([+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+[.,]\d+|\d+)(?:%|pp|x|s)?)"
    r"(?![A-Za-z0-9_])"
)
_DENSE_BULLET_THRESHOLD = 8


def _parse_table_cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [_MD_INLINE_STRIP_RE.sub("", cell).strip() for cell in s.split("|")]


def _extract_bullet_number_tokens(bullet_body: str) -> list[str]:
    cleaned = bullet_body
    for rx in _BULLET_NON_METRIC_MASK_PATTERNS:
        cleaned = rx.sub(lambda m: " " * len(m.group(0)), cleaned)
    return [m.group(1) for m in _BULLET_NUMBER_TOKEN_RE.finditer(cleaned)]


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
    require_executive_structure: bool = False,
) -> dict[str, Any]:
    """Scan boss-facing memo Markdown for technical jargon, raw IDs, and readability issues.

    Rules:
      1. raw_call_id
      2. raw_box_id
      3. code_syntax_jargon
      4. heavy_decimals_on_counts
      5. ambiguous_robust_label
      6. repeated_pct_in_questions
      7. missing_ctp_abs_column
      8. dense_numbers_in_bullet
      9. missing_executive_sections (only when `require_executive_structure=True`)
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

    # Track Executive structural completeness for Rule 9
    has_headline_heading = False
    has_finding_heading = False
    has_action_heading = False
    has_action_table = False
    in_action_section = False
    action_level = 0
    action_heading_line = 1
    action_heading_text = ""
    has_question_heading = False
    has_appendix_heading = False
    has_user_box_days_in_appendix = False
    in_appendix_section = False
    appendix_level = 0
    appendix_heading_line = 1
    appendix_heading_text = ""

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

    lines = markdown.splitlines()
    in_table = False
    for idx, raw_line in enumerate(lines):
        line_no = idx + 1
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            in_table = False
            continue
        if in_code_fence:
            continue

        # Track Markdown table blocks & check Rule 7 on table header lines
        is_table_header = (
            "|" in stripped
            and idx + 1 < len(lines)
            and bool(_TABLE_SEP_RE.match(lines[idx + 1].strip()))
        )
        if is_table_header:
            in_table = True
            header_cells = _parse_table_cells(stripped)
            if in_action_section:
                has_priority_col = any(_ACTION_PRIORITY_COL_RE.search(c) for c in header_cells)
                has_owner_col = any(_ACTION_OWNER_COL_RE.search(c) for c in header_cells)
                if has_priority_col and has_owner_col:
                    has_action_table = True
            ctp_wow_cols = [c for c in header_cells if _CTP_WOW_COL_RE.search(c)]
            if ctp_wow_cols:
                has_ctp_abs = any(
                    _CTP_WORD_RE.search(c) and not _CTP_DELTA_WORD_RE.search(c)
                    for c in header_cells
                )
                if not has_ctp_abs:
                    warnings.append(
                        {
                            "rule": "missing_ctp_abs_column",
                            "line": line_no,
                            "match": ctp_wow_cols[0],
                            "message": (
                                f"Bảng có cột '{ctp_wow_cols[0]}' nhưng thiếu cột 'CTP (%)' tuyệt đối. "
                                "Hãy bổ sung cột 'CTP (%)' cạnh 'CTP WoW' để lãnh đạo nắm quy mô nền."
                            ),
                            "context": stripped[:160],
                        }
                    )
        elif in_table and ("|" not in stripped or not stripped):
            in_table = False

        # Track section boundaries on headings
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            heading_text = h_match.group(2).strip()
            clean_heading = _MD_INLINE_STRIP_RE.sub("", heading_text).strip()
            if in_question_section and level <= question_level:
                _flush_question_section()
            if in_action_section and level <= action_level:
                in_action_section = False
                action_level = 0
            if in_appendix_section and level <= appendix_level:
                in_appendix_section = False
                appendix_level = 0

            if level == 2 and _HEADLINE_HEADING_RE.match(clean_heading):
                has_headline_heading = True
            if level in (2, 3) and _FINDING_HEADING_RE.search(clean_heading):
                has_finding_heading = True
            if level in (2, 3) and _ACTION_HEADING_RE.search(clean_heading):
                if not has_action_heading:
                    has_action_heading = True
                    action_heading_line = line_no
                    action_heading_text = stripped
                in_action_section = True
                action_level = level
            if level in (2, 3) and _QUESTION_HEADING_RE.search(clean_heading):
                has_question_heading = True
            if level <= 2 and _APPENDIX_HEADING_RE.search(clean_heading):
                if not has_appendix_heading:
                    has_appendix_heading = True
                    appendix_heading_line = line_no
                    appendix_heading_text = stripped
                in_appendix_section = True
                appendix_level = level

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
        if in_appendix_section and not h_match and _USER_BOX_DAYS_RE.search(masked):
            has_user_box_days_in_appendix = True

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

        # 8. dense_numbers_in_bullet (prose bullets outside Markdown tables)
        if not in_table and not stripped.startswith("|") and not h_match:
            b_match = _PROSE_BULLET_RE.match(masked)
            if b_match:
                bullet_body = masked[b_match.end() :]
                num_tokens = _extract_bullet_number_tokens(bullet_body)
                if len(num_tokens) >= _DENSE_BULLET_THRESHOLD:
                    sample = ", ".join(num_tokens[:6])
                    warnings.append(
                        {
                            "rule": "dense_numbers_in_bullet",
                            "line": line_no,
                            "match": f"{len(num_tokens)} token số ({sample})",
                            "message": (
                                f"Một bullet văn xuôi chứa {len(num_tokens)} token số (>= {_DENSE_BULLET_THRESHOLD}). "
                                "Hãy chuyển sang bảng mini/Scorecard hoặc tách thành 2 bullet ngắn để dễ quét trong 3 phút."
                            ),
                            "context": ctx,
                        }
                    )

    _flush_question_section()

    # 9. missing_executive_sections (opt-in structural Hard Gate for full Executive Memos)
    if require_executive_structure:
        if not has_headline_heading:
            warnings.append(
                {
                    "rule": "missing_executive_sections",
                    "line": 1,
                    "match": "## Headline",
                    "message": (
                        "Thiếu mục '## Headline' (heading cấp 2 bắt buộc để render Callout Box #F4F7FA trong memo.docx)."
                    ),
                    "context": "",
                }
            )
        if not has_finding_heading:
            warnings.append(
                {
                    "rule": "missing_executive_sections",
                    "line": 1,
                    "match": "### Phát hiện",
                    "message": (
                        "Thiếu tiêu đề Phát hiện (cần ít nhất 1 heading '## Phát hiện' hoặc '### Phát hiện ...')."
                    ),
                    "context": "",
                }
            )
        if not has_action_heading:
            warnings.append(
                {
                    "rule": "missing_executive_sections",
                    "line": 1,
                    "match": "## Bảng giao việc tuần",
                    "message": (
                        "Thiếu mục '## Bảng giao việc tuần' (hoặc '## Action Plan') kèm bảng Markdown có cột 'Ưu tiên' và 'Bộ phận đầu mối'."
                    ),
                    "context": "",
                }
            )
        elif not has_action_table:
            warnings.append(
                {
                    "rule": "missing_executive_sections",
                    "line": action_heading_line,
                    "match": "Bảng giao việc (thiếu bảng Ưu tiên / Đầu mối)",
                    "message": (
                        "Mục Bảng giao việc thiếu bảng Markdown hợp lệ có đủ cột 'Ưu tiên' và 'Đầu mối' / 'Bộ phận đầu mối'."
                    ),
                    "context": action_heading_text[:160],
                }
            )
        if not has_question_heading:
            warnings.append(
                {
                    "rule": "missing_executive_sections",
                    "line": 1,
                    "match": "## Câu hỏi cần người trả lời",
                    "message": (
                        "Thiếu mục '## Câu hỏi cần người trả lời' (hoặc '## Câu hỏi')."
                    ),
                    "context": "",
                }
            )
        if not has_appendix_heading:
            warnings.append(
                {
                    "rule": "missing_executive_sections",
                    "line": 1,
                    "match": "## Phụ lục",
                    "message": (
                        "Thiếu mục '## Phụ lục' kèm dòng chú thích 'user-box-days' (giải thích đơn vị tiếp cận cấp box)."
                    ),
                    "context": "",
                }
            )
        elif not has_user_box_days_in_appendix:
            warnings.append(
                {
                    "rule": "missing_executive_sections",
                    "line": appendix_heading_line,
                    "match": "user-box-days",
                    "message": (
                        "Mục '## Phụ lục' thiếu dòng chú thích bắt buộc 'user-box-days' "
                        "(vd: 'User View/Click cấp box là user-box-days, không phải người dùng độc nhất.')."
                    ),
                    "context": appendix_heading_text[:160],
                }
            )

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
