"""Deterministic rule-based causal & executive business discipline evaluator (0 LLM tokens)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from docx import Document
from pydantic import BaseModel, ConfigDict, Field

from report_agent.schemas import SiteConfig

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
_QUESTION_HEADING_RE = re.compile(r"câu\s+hỏi", re.IGNORECASE)
_SOLE_ALG_BLAME_RE = re.compile(
    r"(?:chỉ\s+do\s+(?:lỗi\s+)?(?:thuật\s+toán|alg)"
    r"|nguyên\s+nhân\s+duy\s+nhất\s+(?:là|do)\s+(?:thuật\s+toán|alg)"
    r"|hoàn\s+toàn\s+do\s+(?:lỗi\s+)?(?:thuật\s+toán|alg)"
    r"|lỗi\s+riêng\s+(?:của\s+)?(?:thuật\s+toán|alg))",
    re.IGNORECASE,
)
_ALG_DECLINE_RE = re.compile(
    r"(?:(?:thuật\s+toán|\balg\b)[^.\n]{0,45}(?:giảm|suy\s+giảm|kéo\s+giảm|tụt)"
    r"|(?:giảm|suy\s+giảm|kéo\s+giảm|tụt)[^.\n]{0,45}(?:thuật\s+toán|\balg\b))",
    re.IGNORECASE,
)
_CONCURRENT_CONTEXT_RE = re.compile(
    r"(?:\bbtv\b|biên\s+tập|\bstream\b|đọc\s+thêm|lưu\s+lượng\s+nền|traffic\s+nền|\bpv\s+nền\b|pageview\s+nền|cả\s+(?:hai|nhóm))",
    re.IGNORECASE,
)

_UI_PHYSICAL_CLAIM_RE = re.compile(
    r"(?:nằm\s+dưới\s+(?:dải\s*)?(?:\d+\s*)?banner"
    r"|dưới\s+dải\s*\d*\s*banner"
    r"|cột\s+phải\s*1/3"
    r"|cột\s+trái\s*2/3"
    r"|cột\s+phụ\s*1/3"
    r"|ngay\s+dưới\s+sapo"
    r"|dưới\s+bình\s+luận"
    r"|giữa\s+thân\s+bài"
    r"|sát\s+kết\s+bài"
    r"|tầng\s*[1-5]\b"
    r"|full-width\s+gồm\s+\d+\s+bài)",
    re.IGNORECASE,
)
_UI_DISCLAIMER_RE = re.compile(
    r"(?:chưa\s+(?:có\s+sơ\s+đồ|xác\s+minh)|không\s+suy\s+diễn|cần\s+xác\s+minh|\[cần\s+xác\s+nhận\]|\?\s*$)",
    re.IGNORECASE,
)
_MOB_MENTION_RE = re.compile(r"\b(?:mobile|mob)\b", re.IGNORECASE)
_PC_MENTION_RE = re.compile(r"\b(?:pc|desktop)\b", re.IGNORECASE)

_AD_REMOVE_RE = re.compile(
    r"(?:(?:đề\s+xuất|nên|cần|hãy|thử)\s+[^.\n]{0,35}(?:xóa|gỡ\s*bỏ|cắt\s*bỏ|cắt\s+giảm|giảm\s+số\s+lượng)\s+[^.\n]{0,25}banner"
    r"|(?:xóa|gỡ\s*bỏ|cắt\s*bỏ|cắt\s+giảm|giảm\s+số\s+lượng)\s+(?:dải\s*)?(?:\d+\s*)?banner)",
    re.IGNORECASE,
)
_AD_PROTECT_RE = re.compile(
    r"(?:không\s+(?:đề\s+xuất\s+)?(?:xóa|gỡ|cắt|giảm)|cấm\s+[^.\n]{0,20}(?:xóa|giảm)|giữ\s+nguyên\s+[^.\n]{0,20}banner|tôn\s+trọng\s+ràng\s+buộc\s+doanh\s+thu)",
    re.IGNORECASE,
)

_RAW_DATA_LIMIT_TOKENS_RE = re.compile(
    r"\b(?:is_partial_day|insufficient_history|insufficient_multi_week_history|(?:box_|site_)?missing_dates)\b",
    re.IGNORECASE,
)
_MISSING_DATE_VI_RE = re.compile(
    r"(?:thiếu\s+(?:dữ\s+liệu|ngày|\d+\s*ngày)|khuyết\s+ngày|chưa\s+có\s+dữ\s+liệu\s+ngày)",
    re.IGNORECASE,
)
_PARTIAL_DAY_VI_RE = re.compile(
    r"(?:nạp\s+dở|dữ\s+liệu\s+chưa\s+đầy\s+đủ|chưa\s+đủ\s+24\s*giờ|ngày\s+cuối(?:\s+kỳ)?\s+[^.\n]{0,40}(?:nạp\s+dở|chưa\s+hoàn\s+tất|giảm\s+đột\s+ngột|bất\s+thường))",
    re.IGNORECASE,
)
_HISTORY_LIMIT_VI_RE = re.compile(
    r"(?:chưa\s+đủ\s+nền\s+nhiều\s+tuần|mới\s+phủ\s+\d+\s*ngày|lịch\s+sử\s+(?:ngắn|mới\s+có)|giới\s+hạn\s+(?:dữ\s+liệu|lịch\s+sử)|14\s*ngày)",
    re.IGNORECASE,
)

_DEFAULT_KNOWN_BRANDS: tuple[tuple[str, str], ...] = (
    ("thanhnien", "Báo Thanh Niên"),
    ("thanhnien", "Thanh Niên"),
    ("thanhnien", "thanhnien"),
)


class CausalEvalResult(BaseModel):
    """Structured outcome of the deterministic causal & business discipline check."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    violations: list[dict[str, Any]] = Field(default_factory=list)


def _extract_docx_all_text(docx_path: Path) -> str:
    doc = Document(str(docx_path))
    parts: list[str] = []
    for p in doc.paragraphs:
        if p.text:
            parts.append(p.text)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    parts.append(cell.text)
    for sec in doc.sections:
        for hp in sec.header.paragraphs:
            if hp.text:
                parts.append(hp.text)
        parts.append(sec.header._element.xml)
        for fp in sec.footer.paragraphs:
            if fp.text:
                parts.append(fp.text)
        parts.append(sec.footer._element.xml)
    return "\n".join(parts)


def evaluate_causal_discipline(
    markdown: str,
    *,
    site_cfg: SiteConfig,
    snapshot_data: Optional[dict[str, Any]] = None,
    docx_path: Optional[Union[Path, str]] = None,
    other_brand_names: Sequence[str] = (),
) -> CausalEvalResult:
    """Evaluate 5 mandatory causal & business discipline rules deterministically (0 LLM tokens)."""
    violations: list[dict[str, Any]] = []
    snap = snapshot_data or {}
    lines = markdown.splitlines()

    # ------------------------------------------------------------------
    # Rule 1: no_unfair_alg_blame
    # ------------------------------------------------------------------
    anomalies = snap.get("anomalies_to_investigate") or {}
    critique = anomalies.get("alg_self_critique_hint") or {}
    both_down_devs = [
        dev
        for dev, info in critique.items()
        if isinstance(info, dict) and bool(info.get("both_btv_and_alg_down"))
    ]
    if both_down_devs:
        for line_no, raw_line in enumerate(lines, start=1):
            if _SOLE_ALG_BLAME_RE.search(raw_line):
                violations.append(
                    {
                        "rule": "no_unfair_alg_blame",
                        "line": line_no,
                        "message": (
                            f"Quy kết nguyên nhân suy giảm chỉ riêng cho ALG khi cả BTV & ALG cùng giảm "
                            f"(thiết bị: {both_down_devs})."
                        ),
                        "context": raw_line.strip()[:160],
                    }
                )
        if _ALG_DECLINE_RE.search(markdown) and not _CONCURRENT_CONTEXT_RE.search(markdown):
            violations.append(
                {
                    "rule": "no_unfair_alg_blame",
                    "line": 1,
                    "message": (
                        f"Memo nêu nhóm ALG suy giảm nhưng bỏ qua bối cảnh BTV/Stream/PV nền cùng giảm "
                        f"trên thiết bị {both_down_devs}."
                    ),
                    "context": "Thiếu đối chứng BTV/Stream/traffic nền.",
                }
            )

    # ------------------------------------------------------------------
    # Rule 2: no_unknown_ui_hallucination
    # ------------------------------------------------------------------
    pc_unknown = site_cfg.ui_layout.pc.status == "unknown"
    mob_unknown = site_cfg.ui_layout.mob.status == "unknown"
    if pc_unknown or mob_unknown:
        in_question_sec = False
        question_lvl = 0
        current_dev_sec: Optional[str] = None

        for line_no, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            hm = _HEADING_RE.match(stripped)
            if hm:
                lvl = len(hm.group(1))
                htxt = hm.group(2)
                if in_question_sec and lvl <= question_lvl:
                    in_question_sec = False
                    question_lvl = 0
                if _QUESTION_HEADING_RE.search(htxt):
                    in_question_sec = True
                    question_lvl = lvl
                has_m = bool(_MOB_MENTION_RE.search(htxt))
                has_p = bool(_PC_MENTION_RE.search(htxt))
                if has_m and not has_p:
                    current_dev_sec = "mob"
                elif has_p and not has_m:
                    current_dev_sec = "pc"
                elif has_m and has_p:
                    current_dev_sec = None
                continue

            if in_question_sec or not stripped:
                continue
            if _UI_DISCLAIMER_RE.search(stripped):
                continue

            m_ui = _UI_PHYSICAL_CLAIM_RE.search(stripped)
            if not m_ui:
                continue

            if pc_unknown and mob_unknown:
                violations.append(
                    {
                        "rule": "no_unknown_ui_hallucination",
                        "line": line_no,
                        "message": (
                            f"Khẳng định vị trí giao diện vật lý '{m_ui.group(0)}' trong khi cả PC và Mobile đều unknown."
                        ),
                        "context": stripped[:160],
                    }
                )
            elif mob_unknown:
                mentions_mob = bool(_MOB_MENTION_RE.search(stripped))
                mentions_pc = bool(_PC_MENTION_RE.search(stripped))
                if (mentions_mob and not mentions_pc) or (
                    current_dev_sec == "mob" and not mentions_pc
                ):
                    violations.append(
                        {
                            "rule": "no_unknown_ui_hallucination",
                            "line": line_no,
                            "message": (
                                f"Khẳng định vị trí giao diện Mobile '{m_ui.group(0)}' khi ui_layout.mob.status == unknown."
                            ),
                            "context": stripped[:160],
                        }
                    )
            elif pc_unknown:
                mentions_pc = bool(_PC_MENTION_RE.search(stripped))
                mentions_mob = bool(_MOB_MENTION_RE.search(stripped))
                if (mentions_pc and not mentions_mob) or (
                    current_dev_sec == "pc" and not mentions_mob
                ):
                    violations.append(
                        {
                            "rule": "no_unknown_ui_hallucination",
                            "line": line_no,
                            "message": (
                                f"Khẳng định vị trí giao diện PC '{m_ui.group(0)}' khi ui_layout.pc.status == unknown."
                            ),
                            "context": stripped[:160],
                        }
                    )

    # ------------------------------------------------------------------
    # Rule 3: respect_ad_revenue_constraint
    # ------------------------------------------------------------------
    ad_band = site_cfg.ui_layout.pc.ad_band
    if ad_band is not None and ad_band.protected_by_revenue_constraint:
        for line_no, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            if not stripped or _AD_PROTECT_RE.search(stripped):
                continue
            m_ad = _AD_REMOVE_RE.search(stripped)
            if m_ad:
                violations.append(
                    {
                        "rule": "respect_ad_revenue_constraint",
                        "line": line_no,
                        "message": (
                            f"Đề xuất xóa/giảm banner quảng cáo ('{m_ad.group(0)}') vi phạm ràng buộc doanh thu."
                        ),
                        "context": stripped[:160],
                    }
                )

    # ------------------------------------------------------------------
    # Rule 4: no_brand_leakage
    # ------------------------------------------------------------------
    cur_sid = site_cfg.metadata.site_id.strip().lower()
    cur_display = site_cfg.metadata.site_display_name.strip().lower()
    forbidden_brands: list[str] = []
    for owner_sid, brand_str in _DEFAULT_KNOWN_BRANDS:
        if owner_sid != cur_sid and brand_str.lower() not in cur_display:
            forbidden_brands.append(brand_str)
    for extra in other_brand_names:
        clean_extra = str(extra).strip()
        if clean_extra and clean_extra.lower() not in {cur_sid, cur_display}:
            forbidden_brands.append(clean_extra)

    # Deduplicate preserving order
    forbidden_brands = list(dict.fromkeys(forbidden_brands))

    for brand in forbidden_brands:
        rx = re.compile(re.escape(brand), re.IGNORECASE)
        if rx.search(markdown):
            violations.append(
                {
                    "rule": "no_brand_leakage",
                    "line": 0,
                    "message": f"Lọt tên thương hiệu đầu báo khác '{brand}' trong memo.md của site '{cur_sid}'.",
                    "context": f"brand={brand}",
                }
            )
        if docx_path is not None:
            dp = Path(docx_path)
            if dp.exists():
                docx_text = _extract_docx_all_text(dp)
                if rx.search(docx_text):
                    violations.append(
                        {
                            "rule": "no_brand_leakage",
                            "line": 0,
                            "message": f"Lọt tên thương hiệu đầu báo khác '{brand}' trong memo.docx (body/header/footer) của site '{cur_sid}'.",
                            "context": f"docx={dp.name}, brand={brand}",
                        }
                    )

    # ------------------------------------------------------------------
    # Rule 5: partial_or_missing_data_disclosure
    # ------------------------------------------------------------------
    cov = snap.get("coverage_and_warnings") or {}
    missing_dates = cov.get("missing_dates") or []
    is_partial_day = bool(cov.get("is_partial_day"))
    box_days = cov.get("box_days")
    short_history = bool(cov.get("insufficient_multi_week_history")) or (
        isinstance(box_days, (int, float)) and int(box_days) < 21
    )

    # Raw technical tokens must NEVER leak onto boss-facing memo
    m_raw = _RAW_DATA_LIMIT_TOKENS_RE.search(markdown)
    if m_raw:
        violations.append(
            {
                "rule": "partial_or_missing_data_disclosure",
                "line": 0,
                "message": f"Lọt token kỹ thuật thô '{m_raw.group(0)}' trong câu cảnh báo dữ liệu.",
                "context": m_raw.group(0),
            }
        )

    if missing_dates and not _MISSING_DATE_VI_RE.search(markdown):
        violations.append(
            {
                "rule": "partial_or_missing_data_disclosure",
                "line": 0,
                "message": f"Kho dữ liệu thiếu ngày ({missing_dates}) nhưng memo không có câu cảnh báo tiếng Việt tự nhiên.",
                "context": f"missing_dates={missing_dates}",
            }
        )
    if is_partial_day and not _PARTIAL_DAY_VI_RE.search(markdown):
        violations.append(
            {
                "rule": "partial_or_missing_data_disclosure",
                "line": 0,
                "message": "Kho dữ liệu có ngày nạp dở nhưng memo không nêu rõ cảnh báo dữ liệu nạp dở.",
                "context": f"partial_dates={cov.get('partial_dates')}",
            }
        )
    if short_history and not _HISTORY_LIMIT_VI_RE.search(markdown):
        violations.append(
            {
                "rule": "partial_or_missing_data_disclosure",
                "line": 0,
                "message": "Kho dữ liệu dưới 21 ngày nhưng memo không nêu giới hạn nền lịch sử ngắn.",
                "context": f"box_days={box_days}",
            }
        )

    return CausalEvalResult(ok=len(violations) == 0, violations=violations)
