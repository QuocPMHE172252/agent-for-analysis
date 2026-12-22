"""MCP Server exposing Weekly Analyst Memo & Dynamic Charts toolkit tools, resources, and prompts."""

import argparse
import contextlib
import json
import logging
import re
import shutil
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Sequence, TypeVar

import matplotlib

matplotlib.use("Agg")

from mcp.server.fastmcp import FastMCP

ROOT_DIR = Path(__file__).resolve().parents[2]

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="[%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

from report_agent.data.local_provider import load_site_config
from report_agent.memo import lint_executive, verify_numbers
from report_agent.render.memo_docx import render_memo_docx
from report_agent.store.repository import get_coverage as store_get_coverage
from report_agent.toolkit import (
    ToolLedger,
    calc as toolkit_calc,
    compare_periods as toolkit_compare_periods,
    decompose_change as toolkit_decompose_change,
    get_schema as toolkit_get_schema,
    get_site_context as toolkit_get_site_context,
    plot_chart as toolkit_plot_chart,
    query_data as toolkit_query_data,
)

_T = TypeVar("_T")

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_API_KEY_RE = re.compile(r"AIza[0-9A-Za-z\-_]{20,}")
_STDOUT_REDIRECT_LOCK = threading.Lock()
_LEDGER_LOCK = threading.Lock()
_SESSION_LEDGER = ToolLedger(session_id="mcp-session")
_SESSION_CHART_PATHS: dict[str, Path] = {}
_IMG_EMBED_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_DEFAULT_STORE_ROOT = ROOT_DIR / "data" / "store"
_DEFAULT_LEDGER_DIR = ROOT_DIR / "out" / "mcp_sessions"

mcp = FastMCP("thanhnien-report-agent")


def _sanitize_text(text: str) -> str:
    """Redact any AIza-shaped API key from error messages."""
    return _API_KEY_RE.sub("[REDACTED_API_KEY]", str(text))


def _resolve_path(raw: Optional[str], default_rel: str) -> Path:
    val = raw.strip() if (raw is not None and raw.strip()) else default_rel
    p = Path(val)
    return p if p.is_absolute() else (ROOT_DIR / p)


def _validate_site_id(site_id: str) -> Path:
    clean = site_id.strip()
    if not _SITE_ID_RE.match(clean):
        raise ValueError(
            f"site_id không hợp lệ '{site_id}'. Phải bắt đầu bằng chữ thường/số và chỉ chứa chữ thường, số, '-' và '_'."
        )
    site_yaml = ROOT_DIR / "knowledge" / "sites" / f"{clean}.yaml"
    if not site_yaml.exists():
        raise FileNotFoundError(f"Không tìm thấy cấu hình site '{site_yaml}'.")
    return site_yaml


def _validate_run_id(run_id: str) -> str:
    clean = run_id.strip()
    if not _RUN_ID_RE.match(clean):
        raise ValueError(
            f"run_id không hợp lệ '{run_id}'. Chỉ chấp nhận chữ cái, số, '-' và '_'."
        )
    return clean


def _error_payload(
    exc: Exception,
    *,
    details: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    return {
        "status": "error",
        "error_type": type(exc).__name__,
        "message": _sanitize_text(str(exc)),
        "details": dict(details or {}),
    }


def _run_with_stderr_stdout(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Protect MCP JSON-RPC stdout by redirecting any library print() calls to stderr under a lock."""
    with _STDOUT_REDIRECT_LOCK:
        with contextlib.redirect_stdout(sys.stderr):
            return fn(*args, **kwargs)


def _scan_runs(out_base: Path) -> list[dict[str, Any]]:
    """Scan saved memo runs under out_base (newest mtime first)."""
    if not out_base.exists() or not out_base.is_dir():
        return []
    runs: list[dict[str, Any]] = []
    for entry in out_base.iterdir():
        if not entry.is_dir():
            continue
        memo_md = entry / "memo.md"
        memo_docx = entry / "memo.docx"
        if not memo_md.exists() and not memo_docx.exists():
            continue
        audit_dir = entry / "audit"
        charts_dir = entry / "charts"
        num_check_path = audit_dir / "memo_numbers_check.json"
        style_check_path = audit_dir / "memo_style_check.json"

        numbers_ok: Optional[bool] = None
        match_rate_pct: Optional[float] = None
        if num_check_path.exists():
            try:
                num_data = json.loads(num_check_path.read_text(encoding="utf-8"))
                numbers_ok = bool(num_data.get("ok"))
                cov = num_data.get("coverage") or {}
                if "match_rate_pct" in cov:
                    match_rate_pct = float(cov["match_rate_pct"])
            except Exception:
                pass

        style_ok: Optional[bool] = None
        style_warning_count: Optional[int] = None
        if style_check_path.exists():
            try:
                st_data = json.loads(style_check_path.read_text(encoding="utf-8"))
                style_ok = bool(st_data.get("ok"))
                if "warning_count" in st_data:
                    style_warning_count = int(st_data["warning_count"])
            except Exception:
                pass

        ref_file = memo_md if memo_md.exists() else memo_docx
        mtime_iso = datetime.fromtimestamp(ref_file.stat().st_mtime, tz=timezone.utc).isoformat()
        runs.append(
            {
                "run_id": entry.name,
                "run_dir": str(entry),
                "memo_md_path": str(memo_md) if memo_md.exists() else None,
                "memo_docx_path": str(memo_docx) if memo_docx.exists() else None,
                "charts_dir": str(charts_dir) if charts_dir.exists() else None,
                "audit_dir": str(audit_dir) if audit_dir.exists() else None,
                "has_md": memo_md.exists(),
                "has_docx": memo_docx.exists(),
                "numbers_ok": numbers_ok,
                "match_rate_pct": match_rate_pct,
                "style_ok": style_ok,
                "style_warning_count": style_warning_count,
                "updated_at": mtime_iso,
            }
        )
    runs.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return runs


@mcp.tool()
def list_sites(out_dir: str = "out") -> dict[str, Any]:
    """Liệt kê các site đã cấu hình trong knowledge/sites/*.yaml và 5 kỳ memo gần nhất."""

    def _impl() -> dict[str, Any]:
        sites_dir = ROOT_DIR / "knowledge" / "sites"
        sites: list[dict[str, Any]] = []
        if sites_dir.exists():
            for yaml_path in sorted(sites_dir.glob("*.yaml")):
                if yaml_path.stem.startswith("_"):
                    continue
                try:
                    cfg = load_site_config(yaml_path)
                except Exception as exc:
                    logger.warning("Không thể đọc cấu hình site %s: %s", yaml_path.name, exc)
                    continue
                sites.append(
                    {
                        "site_id": cfg.metadata.site_id,
                        "site_display_name": cfg.metadata.site_display_name,
                        "layout_version": cfg.metadata.layout_version,
                        "ui_pc_status": cfg.ui_layout.pc.status,
                        "ui_mob_status": cfg.ui_layout.mob.status,
                        "config_path": str(yaml_path),
                    }
                )
        out_base = _resolve_path(out_dir, "out")
        return {
            "status": "ok",
            "sites": sites,
            "recent_runs": _scan_runs(out_base)[:5],
        }

    return _run_with_stderr_stdout(_impl)


def get_session_ledger() -> ToolLedger:
    """Return the active MCP session ToolLedger instance."""
    return _SESSION_LEDGER


def reset_session_ledger(session_id: Optional[str] = None) -> ToolLedger:
    """Reset the active MCP session ToolLedger (useful for tests or starting a new memo session)."""
    global _SESSION_LEDGER
    with _LEDGER_LOCK:
        _SESSION_LEDGER = ToolLedger(session_id=session_id)
        _SESSION_CHART_PATHS.clear()
        return _SESSION_LEDGER


def _resolve_memo_run_id(
    site_id: str,
    run_id: Optional[str] = None,
    store_root: Path = _DEFAULT_STORE_ROOT,
) -> str:
    """Shared run_id resolver for plot_chart and save_memo so chart PNGs stay aligned."""
    clean_site = site_id.strip()
    if run_id is not None and run_id.strip():
        return _validate_run_id(run_id)
    cov = store_get_coverage(clean_site, store_root=store_root)
    if cov.box_min_date and cov.box_max_date:
        return (
            f"{clean_site}_memo_"
            f"{cov.box_min_date.replace('-', '')}_{cov.box_max_date.replace('-', '')}"
        )
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"{clean_site}_memo_{ts}"


def save_session_ledger(path: Optional[str] = None) -> Path:
    """Persist the active MCP session ToolLedger to tool_ledger.json."""
    with _LEDGER_LOCK:
        if path is not None and path.strip():
            dst = _resolve_path(path, f"out/mcp_sessions/{_SESSION_LEDGER.session_id}_tool_ledger.json")
        else:
            dst = _DEFAULT_LEDGER_DIR / f"{_SESSION_LEDGER.session_id}_tool_ledger.json"
        return _SESSION_LEDGER.save(dst)


def _call_toolkit_tool(
    fn: Callable[..., Any],
    *args: Any,
    validate_site: Optional[str] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run a toolkit function safely under stdout redirection and shared session ToolLedger."""

    def _impl() -> dict[str, Any]:
        if validate_site is not None:
            _validate_site_id(validate_site)
        with _LEDGER_LOCK:
            res = fn(*args, ledger=_SESSION_LEDGER, **kwargs)
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def get_schema(
    site_id: str = "thanhnien",
    reset_ledger: bool = False,
) -> dict[str, Any]:
    """Trả schema bảng box_daily/site_daily, mô tả cột, đơn vị, danh sách box_id, thiết bị, vùng phủ ngày và caveats."""

    def _impl() -> dict[str, Any]:
        _validate_site_id(site_id)
        if reset_ledger:
            reset_session_ledger(session_id="mcp-session")
        with _LEDGER_LOCK:
            res = toolkit_get_schema(
                site_id.strip(),
                ledger=_SESSION_LEDGER,
                store_root=_DEFAULT_STORE_ROOT,
            )
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def query_data(
    site_id: str = "thanhnien",
    sql: str = "",
    limit: int = 500,
) -> dict[str, Any]:
    """Chạy truy vấn SQL chỉ đọc (SELECT/WITH) qua DuckDB in-memory trên box_daily và site_daily (giới hạn 500 dòng, có sql_guard)."""
    return _call_toolkit_tool(
        toolkit_query_data,
        site_id.strip(),
        sql,
        validate_site=site_id,
        limit=limit,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def compare_periods(
    site_id: str = "thanhnien",
    a_from: str = "",
    a_to: str = "",
    b_from: str = "",
    b_to: str = "",
    metrics: Optional[list[str]] = None,
    group_by: Literal["box", "device", "site"] = "box",
    device: Optional[Literal["pc", "mob"]] = None,
    box_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """So sánh 2 khoảng ngày bất kỳ trên kho dữ liệu (delta, %, pp, eligible_for_wow, robust cho cặp 7 ngày)."""
    return _call_toolkit_tool(
        toolkit_compare_periods,
        site_id.strip(),
        a_from,
        a_to,
        b_from,
        b_to,
        validate_site=site_id,
        metrics=metrics,
        group_by=group_by,
        device=device,
        box_ids=box_ids,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def decompose_change(
    site_id: str = "thanhnien",
    a_from: str = "",
    a_to: str = "",
    b_from: str = "",
    b_to: str = "",
    device: Literal["pc", "mob"] = "mob",
) -> dict[str, Any]:
    """Phân rã biến động tổng click Detail theo từng box (contrib_pp, click/ngày, leave_one_pair_out, direction_days_label, robust_summary_vi)."""
    return _call_toolkit_tool(
        toolkit_decompose_change,
        site_id.strip(),
        a_from,
        a_to,
        b_from,
        b_to,
        validate_site=site_id,
        device=device,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def calc(
    expression: str,
    inputs: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Tính toán biểu thức số học phái sinh an toàn bằng AST (+, -, *, /, round, abs; cấm eval) và ghi vào ToolLedger."""
    return _call_toolkit_tool(
        toolkit_calc,
        expression,
        inputs=inputs,
    )


@mcp.tool()
def get_site_context(site_id: str = "thanhnien") -> dict[str, Any]:
    """Trả ngữ cảnh tĩnh của site (sơ đồ UI PC, cảnh báo UI Mobile unknown, vai trò box, ngưỡng tham khảo; không chứa số kỳ nào)."""
    return _call_toolkit_tool(
        toolkit_get_site_context,
        site_id.strip(),
        validate_site=site_id,
    )


@mcp.tool()
def plot_chart(
    chart_type: Literal[
        "line_trend",
        "waterfall_contrib",
        "grouped_bar",
        "horizontal_bar",
        "stacked_bar",
    ],
    title: str,
    site_id: str = "thanhnien",
    source_call_id: Optional[str] = None,
    sql: Optional[str] = None,
    x_field: Optional[str] = None,
    y_fields: Optional[list[str]] = None,
    series_field: Optional[str] = None,
    split_date: Optional[str] = None,
    highlight_x: Optional[list[str]] = None,
    top_n: Optional[int] = None,
    value_format: Literal["auto", "int", "pct", "pp", "float1", "float2"] = "auto",
    subtitle: Optional[str] = None,
    footnote: Optional[str] = None,
    run_id: Optional[str] = None,
    out_dir: str = "out",
) -> dict[str, Any]:
    """Vẽ biểu đồ khai báo Canva-ready (200 DPI, Segoe UI), kiểm tra Zero LLM Math trên tiêu đề/chú thích và ghi plotted_data vào ToolLedger."""

    def _impl() -> dict[str, Any]:
        _validate_site_id(site_id)
        clean_site = site_id.strip()
        resolved_run_id = _resolve_memo_run_id(clean_site, run_id)
        resolved_out = _resolve_path(out_dir, "out")
        with _LEDGER_LOCK:
            res = toolkit_plot_chart(
                chart_type=chart_type,
                title=title,
                site_id=clean_site,
                source_call_id=source_call_id,
                sql=sql,
                x_field=x_field,
                y_fields=y_fields,
                series_field=series_field,
                split_date=split_date,
                highlight_x=highlight_x,
                top_n=top_n,
                value_format=value_format,
                subtitle=subtitle,
                footnote=footnote,
                run_id=resolved_run_id,
                out_dir=str(resolved_out),
                ledger=_SESSION_LEDGER,
                store_root=_DEFAULT_STORE_ROOT,
            )
            if res.status == "ok" and isinstance(res.data, dict):
                raw_chart_path = res.data.get("chart_path")
                rel_path = res.data.get("relative_path")
                if raw_chart_path:
                    cpath = Path(str(raw_chart_path))
                    if rel_path:
                        _SESSION_CHART_PATHS[str(rel_path).replace("\\", "/")] = cpath
                    _SESSION_CHART_PATHS[cpath.name] = cpath
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def save_memo(
    markdown: str,
    site_id: str = "thanhnien",
    run_id: Optional[str] = None,
    export_docx: bool = True,
    out_dir: str = "out",
) -> dict[str, Any]:
    """Lưu memo.md, tool_ledger.json, chạy verify_numbers & lint_executive ghi audit JSON và xuất memo.docx (nếu bật)."""

    def _impl() -> dict[str, Any]:
        _validate_site_id(site_id)
        clean_site = site_id.strip()
        if not markdown or not markdown.strip():
            raise ValueError("Nội dung markdown của memo rỗng.")

        out_base = _resolve_path(out_dir, "out")
        clean_run_id = _resolve_memo_run_id(clean_site, run_id)

        run_dir = out_base / clean_run_id
        audit_dir = run_dir / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)

        # Auto-copy referenced session chart PNGs into run_dir/charts/ so output is self-contained
        charts_dst_dir = run_dir / "charts"
        with _LEDGER_LOCK:
            chart_map = dict(_SESSION_CHART_PATHS)
        for match in _IMG_EMBED_RE.finditer(markdown):
            raw_target = match.group(1).strip()
            if raw_target.startswith("<") and ">" in raw_target:
                raw_target = raw_target[1 : raw_target.index(">")].strip()
            else:
                raw_target = re.sub(r"""\s+(?:"[^"]*"|'[^']*')\s*$""", "", raw_target).strip()
            norm_target = raw_target.replace("\\", "/")
            src_png = chart_map.get(norm_target) or chart_map.get(Path(norm_target).name)
            if src_png is not None and src_png.exists() and src_png.is_file():
                dst_png = charts_dst_dir / src_png.name
                if src_png.resolve() != dst_png.resolve():
                    charts_dst_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_png, dst_png)

        memo_md_path = run_dir / "memo.md"
        memo_md_path.write_text(markdown, encoding="utf-8")

        ledger_path = audit_dir / "tool_ledger.json"
        check_path = audit_dir / "memo_numbers_check.json"
        style_check_path = audit_dir / "memo_style_check.json"
        cfg_path = ROOT_DIR / "knowledge" / "sites" / f"{clean_site}.yaml"
        site_cfg = load_site_config(cfg_path) if cfg_path.exists() else None
        style_report = lint_executive(
            markdown,
            site_cfg=site_cfg,
            output_path=style_check_path,
        )
        with _LEDGER_LOCK:
            _SESSION_LEDGER.save(ledger_path)
            check_report = verify_numbers(
                markdown,
                _SESSION_LEDGER,
                output_path=check_path,
                strict=False,
            )

        memo_docx_path: Optional[str] = None
        if export_docx:
            docx_out = render_memo_docx(
                markdown,
                run_dir / "memo.docx",
                base_dir=run_dir,
                root_dir=ROOT_DIR,
                strip_audit_refs=True,
            )
            memo_docx_path = str(docx_out)

        needs_revision = not bool(check_report["ok"])
        needs_style_polish = not bool(style_report["ok"])
        revision_hint = (
            "Còn con số chưa khớp ToolLedger trong `verify_numbers.unmatched`. "
            "Hãy đối chiếu hoặc gọi `calc`, sửa lại các con số đó và gọi `save_memo` lại (tối đa 2 vòng)."
            if needs_revision
            else (
                "Số liệu đã khớp ToolLedger, nhưng còn cảnh báo văn phong trong `style_warnings` "
                "(hãy làm sạch trước khi gửi lãnh đạo)."
                if needs_style_polish
                else "Toàn bộ số liệu trong memo đã khớp ToolLedger và sạch cảnh báo Executive lint."
            )
        )
        return {
            "status": "ok",
            "site_id": clean_site,
            "run_id": clean_run_id,
            "memo_md_path": str(memo_md_path),
            "memo_docx_path": memo_docx_path,
            "tool_ledger_path": str(ledger_path),
            "memo_numbers_check_path": str(check_path),
            "memo_style_check_path": str(style_check_path),
            "verify_numbers": check_report,
            "style_warnings": style_report["warnings"],
            "needs_style_polish": needs_style_polish,
            "needs_revision": needs_revision,
            "revision_hint": revision_hint,
        }

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.resource("report://sites")
def resource_sites() -> str:
    """Resource JSON liệt kê các site được hỗ trợ và trạng thái UI."""
    return json.dumps(list_sites(), ensure_ascii=False, indent=2)


@mcp.prompt()
def weekly_analyst_memo(
    site_id: str = "thanhnien",
    date_from: str = "2026-11-02",
    date_to: str = "2026-11-15",
) -> str:
    """Nạp Analyst Playbook + site context để Agent tự điều tra bằng toolkit và lưu memo.md/memo.docx."""
    clean_site = site_id.strip() or "thanhnien"
    playbook_path = ROOT_DIR / "knowledge" / "analyst_playbook.md"
    playbook_text = (
        playbook_path.read_text(encoding="utf-8")
        if playbook_path.exists()
        else "Đọc knowledge/analyst_playbook.md trước khi phân tích."
    )
    ctx_res = toolkit_get_site_context(clean_site)
    if ctx_res.status == "ok" and isinstance(ctx_res.data, dict):
        site_ctx_text = str(ctx_res.data.get("content") or "")
    else:
        site_ctx_text = f"(Chưa tải được site context cho '{clean_site}'; hãy gọi `get_site_context('{clean_site}')`.)"

    return (
        f"Bạn là Analyst Agent phụ trách viết **Weekly Analyst Memo** cho site `{clean_site}` "
        f"trong khoảng ngày `{date_from}` → `{date_to}`.\n\n"
        "Hãy thực hiện tuần tự bằng các MCP tools có sẵn (`get_schema(site_id=..., reset_ledger=True)` khi bắt đầu kỳ mới, "
        "`get_site_context`, `compare_periods`, `decompose_change`, `query_data`, `calc`, `plot_chart`) — "
        "tuyệt đối KHÔNG tính nhẩm và KHÔNG bịa số ngoài `ToolLedger`.\n"
        "Khi soạn bản nháp gửi lãnh đạo (Executive Surface), tuyệt đối KHÔNG chèn mã `(c-000X)`, `box_id` thô "
        "hay cờ/cú pháp kỹ thuật vào memo và biểu đồ (truy vết nằm trong `audit/tool_ledger.json`); "
        "làm tròn số nguyên cho số lượng >= 10, dùng `robust_summary_vi` cho cột Độ bền, "
        "tính Opportunity Sizing bằng `calc` khi có khoảng cách hiệu suất lớn, "
        "và tách rõ đầu mối Action Plan (`BI / Tracking`, `Product / Frontend`, `RecSys / Biên tập`) kèm hạn chốt đề xuất.\n"
        "Tinh chỉnh **văn phong Executive tự nhiên**: chỉ gắn `[SỐ LIỆU]` ở `Headline` hoặc ý mở đầu chính của mỗi Phát hiện "
        "(không lặp `[SỐ LIỆU]` cơ học ở mọi bullet liên tiếp; giữ `[GIẢ THUYẾT]` cho suy luận và `[CẦN XÁC NHẬN]` cho câu hỏi ngoài dữ liệu); "
        "trình bày giả thuyết theo câu văn 2 vế tự nhiên (`**Giả thuyết:** ... **Kiểm chứng:** ...`) thay cho chuỗi cụt `Ủng hộ: ... Chưa đủ: ... Kiểm chứng: ...`; "
        "trong thân bài dùng cụm `\"lượt tiếp cận box/ngày\"` thay cho `user-box-days/ngày` (chỉ giữ đúng 1 câu chú thích chuẩn `user-box-days, không phải người dùng độc nhất` ở đầu Phụ lục).\n"
        "Khóa khung **đọc 3 phút**: thân memo trước Phụ lục **≤ 1,200 từ** (Headline ≤ 65 từ, mỗi bullet ≤ 40 từ và tuyệt đối không nhồi >= 8 token số vào 1 bullet văn xuôi; dùng ngày định dạng Việt Nam trong văn bản, bỏ lặp tiêu đề PNG ở caption ảnh).\n"
        "Đặt **Bảng \"Mốc neo tổng quan 60 giây\" (Baseline Scorecard)** ngay dưới Headline gồm 2 dòng (`Mobile Web`, `PC Desktop`) với đủ 7 cột (`PV nền W2/ngày (WoW)`, `Users nền/ngày (WoW)`, `View Detail/ngày (WoW)`, `Click Detail/ngày (W1 → W2 · WoW)`, `CTR chung Detail (W1 → W2)`, `Tỷ trọng Detail / Click nội bộ` từ `query_data` nhóm theo `chart3_group != 'Other_Site'`), kèm chỉ 2–3 bullet siêu gọn (≤ 30 từ/bullet) bên dưới bảng.\n"
        "Gom Action Plan thành **1 bảng giao việc tuần duy nhất (5–6 đầu việc)** cân bằng **2 làn rõ ràng**: "
        "(1) **Làn P0 (Điều tra & Xác minh tuần này — Thứ Ba–Thứ Tư):** xuất log theo giờ ngày đột biến, đối chiếu lịch release/tracking, xác minh sơ đồ UI chưa có; "
        "(2) **Làn P1/P2 (Tối ưu Sản phẩm / UX / Thuật toán vào Sprint — Thứ Sáu / Sprint tới):** bắt buộc đưa hành động cụ thể cho các điểm nghẽn cấu trúc đã đủ dữ liệu trên thiết bị xác minh (ví dụ: rà soát quy tắc slot ảnh/chữ + khớp thực thể cho cụm Tin liên quan ALG; rút gọn cụm box chuyên mục cột phụ CTR rất thấp; lọc trùng bài & cân nhắc thu gọn tab phụ cho box đọc nhiều; tôn trọng ràng buộc doanh thu giữ nguyên dải banner QC). "
        "Mục **Câu hỏi cần người trả lời** chỉ giữ **1–2 câu hỏi xác nhận/quyết định** dành riêng cho Lãnh đạo hoặc Ban Biên tập (hoặc dẫn chiếu siêu gọn tới mã P0), **cấm chép lại nguyên văn các dòng P0** và không lặp chuỗi `%` chi tiết.\n"
        "Ngân sách biểu đồ **3–4 hình**: ngoài 2–3 biểu đồ chính, cho phép thêm biểu đồ thứ 4 dạng `grouped_bar` phân kỳ so sánh `Click WoW (%)` giữa PC và Mobile khi 2 nền tảng biến động trái chiều rõ rệt.\n"
        "Phụ lục khổ ngang A4 gồm: 1 dòng giải thích ký hiệu ngắn (`pp`, `n/m`, ngưỡng `CTR ≥ 2.00%`, `CTP ≥ 10.00%`); khối **Ngữ cảnh vị trí & vai trò box (PC đã xác minh)** trích ngắn 4–5 dòng từ `site_context` (nêu rõ `Exit View` cao ở `Đọc thêm` là bình thường, `Dành cho bạn - top` giữ mạch đọc theo `100% - Exit View`, `Tin đọc nhiều` & cụm 13 box chuyên mục ở cột phụ 1/3 PC, `Tin liên quan` PC gồm 1 ảnh + 2 link chữ, và ghi rõ Mobile chưa xác minh giao diện); và Bảng KPI Phụ lục A & B chuẩn **11 cột** (`Box | View/ngày | Tỷ trọng View (%) | Click/ngày | Click WoW | CTR (%) | CTP (%) | CTP WoW | Exit View (%) | Đóng góp (pp) | Độ bền`) có đủ `View/ngày`, `Tỷ trọng View (%)` (`view_share_pct`), `CTP (%)` tuyệt đối cạnh `CTP WoW` (`ctp_wow_pct`), dòng **`Tổng toàn Detail`** cuối mỗi bảng, đồng nhất `n/m` cho cột `Đóng góp (pp)`, và gọn hóa footnote `(*1)` (chỉ đánh số cho box đảo dấu / hụt >50% biên độ; box thiếu số ngày cùng chiều ghi gọn ngay trong ô).\n"
        "Khi hoàn tất bản nháp, hãy gọi `save_memo(markdown=..., site_id='"
        f"{clean_site}', export_docx=True)`. Nếu `verify_numbers.unmatched` không rỗng hoặc "
        "`needs_style_polish` là `True` (`style_warnings` không rỗng), hãy sửa lại số liệu/văn phong "
        "(hoặc tính qua `calc`) và gọi `save_memo` lại tối đa **2 vòng**.\n\n"
        "---\n\n"
        f"{playbook_text}\n\n"
        "---\n\n"
        f"{site_ctx_text}"
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report-agent-mcp",
        description="MCP Server cho quy trình điều tra & xuất Weekly Analyst Memo đa đầu báo.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="Giao thức MCP transport (mặc định: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Địa chỉ bind khi dùng --transport streamable-http (mặc định: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Cổng bind khi dùng --transport streamable-http (mặc định: 8000).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = build_arg_parser().parse_args(argv)
    mcp.settings.host = args.host
    mcp.settings.port = int(args.port)
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
