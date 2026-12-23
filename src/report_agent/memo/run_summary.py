"""Cross-week memory helpers: extract/save audit/run_summary.json and query recent published memos."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Union

if TYPE_CHECKING:
    from report_agent.toolkit.envelope import ToolLedger, ToolResult

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_BULLET_OR_NUM_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)(.+)$")
_MD_STRIP_RE = re.compile(r"[*_`~]+")
_HEADLINE_RE = re.compile(r"headline", re.IGNORECASE)
_FINDING_HEADING_RE = re.compile(r"(?:phát\s+hiện|finding)\s*\d*", re.IGNORECASE)
_QUESTION_HEADING_RE = re.compile(r"câu\s+hỏi", re.IGNORECASE)


def _strip_md(text: str) -> str:
    return re.sub(r"\s+", " ", _MD_STRIP_RE.sub("", text)).strip()


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [_strip_md(c) for c in s.split("|")]


def extract_run_summary(
    markdown: str,
    *,
    site_id: str,
    run_id: str,
    published_at: Optional[str] = None,
) -> dict[str, Any]:
    """Extract structured cross-week memory (headline, top findings, P0/P1/P2 actions, open questions)."""
    lines = markdown.splitlines()
    n = len(lines)

    headline_parts: list[str] = []
    top_findings: list[str] = []
    action_items: list[dict[str, str]] = []
    open_questions: list[str] = []

    in_code_fence = False
    section_kind: Optional[str] = None
    section_level = 0

    i = 0
    while i < n:
        stripped = lines[i].strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            i += 1
            continue
        if in_code_fence:
            i += 1
            continue

        # Markdown table detection (capture Action Plan / Bảng giao việc tuần)
        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            headers = _split_table_row(stripped)
            h_norms = [h.lower() for h in headers]
            i += 2
            body_rows: list[list[str]] = []
            while i < n and lines[i].strip().startswith("|"):
                body_rows.append(_split_table_row(lines[i]))
                i += 1

            prio_idx = next(
                (idx for idx, h in enumerate(h_norms) if "ưu tiên" in h or "priority" in h or "mức độ" in h),
                None,
            )
            task_idx = next(
                (idx for idx, h in enumerate(h_norms) if "hạng mục" in h or "việc" in h or "hành động" in h or "task" in h),
                None,
            )
            owner_idx = next(
                (idx for idx, h in enumerate(h_norms) if "bộ phận" in h or "đầu mối" in h or "owner" in h),
                None,
            )
            deadline_idx = next(
                (idx for idx, h in enumerate(h_norms) if "hạn" in h or "deadline" in h),
                None,
            )
            done_idx = next(
                (idx for idx, h in enumerate(h_norms) if "tiêu chí" in h or "xong" in h or "kết quả" in h),
                None,
            )
            if prio_idx is not None and task_idx is not None:
                for row in body_rows:
                    prio = row[prio_idx] if prio_idx < len(row) else ""
                    task = row[task_idx] if task_idx < len(row) else ""
                    if not task:
                        continue
                    action_items.append(
                        {
                            "priority": prio or "P1",
                            "task": task,
                            "owner": row[owner_idx] if (owner_idx is not None and owner_idx < len(row)) else "",
                            "deadline": row[deadline_idx] if (deadline_idx is not None and deadline_idx < len(row)) else "",
                            "done_criteria": row[done_idx] if (done_idx is not None and done_idx < len(row)) else "",
                        }
                    )
            continue

        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            title = _strip_md(h_match.group(2))
            if section_kind is not None and level <= section_level:
                section_kind = None
                section_level = 0

            if _HEADLINE_RE.search(title):
                section_kind = "headline"
                section_level = level
            elif _QUESTION_HEADING_RE.search(title):
                section_kind = "questions"
                section_level = level
            elif level == 3 and _FINDING_HEADING_RE.search(title):
                if len(top_findings) < 5:
                    top_findings.append(title)
            i += 1
            continue

        if not stripped or stripped.startswith("![") or stripped.startswith("---"):
            i += 1
            continue

        if section_kind == "headline":
            bm = _BULLET_OR_NUM_RE.match(stripped)
            clean_txt = _strip_md(bm.group(1) if bm else stripped)
            if clean_txt:
                headline_parts.append(clean_txt)
        elif section_kind == "questions":
            bm = _BULLET_OR_NUM_RE.match(stripped)
            clean_txt = _strip_md(bm.group(1) if bm else stripped)
            if clean_txt:
                open_questions.append(clean_txt)

        i += 1

    headline = " ".join(headline_parts).strip()
    if not headline:
        for raw_line in lines:
            st = raw_line.strip()
            if st and not st.startswith("#") and not st.startswith("|") and not st.startswith("!["):
                headline = _strip_md(st)
                break

    return {
        "site_id": site_id.strip(),
        "run_id": run_id.strip(),
        "published_at": published_at or datetime.now(timezone.utc).isoformat(),
        "headline": headline,
        "top_findings": top_findings,
        "action_items": action_items,
        "open_questions": open_questions,
    }


def write_run_summary(
    markdown: str,
    output_path: Union[Path, str],
    *,
    site_id: str,
    run_id: str,
    published_at: Optional[str] = None,
) -> dict[str, Any]:
    """Extract and write out/<run_id>/audit/run_summary.json."""
    summary = extract_run_summary(
        markdown,
        site_id=site_id,
        run_id=run_id,
        published_at=published_at,
    )
    dst = Path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return summary


def get_recent_memos(
    site_id: str,
    *,
    limit: int = 2,
    out_dir: Union[Path, str] = "out",
    ledger: Optional["ToolLedger"] = None,
) -> "ToolResult":
    """Read up to `limit` most recent published memo summaries for `site_id` (cross-week memory)."""
    from report_agent.toolkit.envelope import ToolResult, sanitize_json_value

    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    clean_site = str(site_id).strip()
    effective_limit = max(1, min(int(limit), 10))
    params = {"site_id": clean_site, "limit": effective_limit, "out_dir": str(out_dir)}
    definitions = [
        "Đọc tối đa `limit` kỳ memo đã xuất bản gần nhất của đúng `site_id` (ưu tiên `audit/run_summary.json`, fallback trích tóm tắt từ `memo.md`)."
    ]

    out_base = Path(out_dir)
    records: list[tuple[str, dict[str, Any]]] = []
    if out_base.exists() and out_base.is_dir():
        for entry in out_base.iterdir():
            if not entry.is_dir():
                continue
            audit_dir = entry / "audit"
            summary_path = audit_dir / "run_summary.json"
            memo_md_path = entry / "memo.md"
            pub_path = audit_dir / "publication_status.json"

            summary_obj: Optional[dict[str, Any]] = None
            sort_key = ""

            if summary_path.exists():
                try:
                    loaded = json.loads(summary_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and str(loaded.get("site_id", "")).strip() == clean_site:
                        summary_obj = dict(loaded)
                        summary_obj.setdefault("run_id", entry.name)
                        summary_obj["source"] = "run_summary_json"
                        summary_obj["memo_md_path"] = str(memo_md_path) if memo_md_path.exists() else None
                        sort_key = str(summary_obj.get("published_at") or "")
                        if not sort_key:
                            sort_key = datetime.fromtimestamp(
                                summary_path.stat().st_mtime, tz=timezone.utc
                            ).isoformat()
                except Exception:
                    summary_obj = None
            elif memo_md_path.exists():
                belongs_to_site = False
                if pub_path.exists():
                    try:
                        pub_data = json.loads(pub_path.read_text(encoding="utf-8"))
                        if str(pub_data.get("site_id", "")).strip() == clean_site:
                            belongs_to_site = True
                    except Exception:
                        pass
                if not belongs_to_site and (
                    entry.name == clean_site or entry.name.startswith(f"{clean_site}_")
                ):
                    belongs_to_site = True

                if belongs_to_site:
                    mtime_iso = datetime.fromtimestamp(
                        memo_md_path.stat().st_mtime, tz=timezone.utc
                    ).isoformat()
                    md_text = memo_md_path.read_text(encoding="utf-8")
                    summary_obj = extract_run_summary(
                        md_text,
                        site_id=clean_site,
                        run_id=entry.name,
                        published_at=mtime_iso,
                    )
                    summary_obj["source"] = "memo_md_fallback"
                    summary_obj["memo_md_path"] = str(memo_md_path)
                    sort_key = mtime_iso

            if summary_obj is not None:
                records.append((sort_key, summary_obj))

    records.sort(key=lambda item: (item[0], str(item[1].get("run_id") or "")), reverse=True)
    selected = [item[1] for item in records[:effective_limit]]

    result = ToolResult(
        status="ok",
        call_id=call_id,
        tool="get_recent_memos",
        params=params,
        data=sanitize_json_value(
            {
                "site_id": clean_site,
                "count": len(selected),
                "memos": selected,
            }
        ),
        definitions=definitions,
        caveats=[],
        row_count=len(selected),
        truncated=False,
    )
    if ledger is not None:
        ledger.record(result)
    return result
