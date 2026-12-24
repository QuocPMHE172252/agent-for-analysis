"""MCP Server exposing Weekly Analyst Memo & Dynamic Charts toolkit tools, resources, and prompts."""

import argparse
import contextlib
import json
import logging
import os
import re
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Sequence, TypeVar

import matplotlib

matplotlib.use("Agg")

import yaml
from mcp.server.fastmcp import Context, FastMCP

ROOT_DIR = Path(__file__).resolve().parents[2]

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="[%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

from report_agent.data.local_provider import load_site_config
from report_agent.data.raw_inspector import inspect_unstructured_files
from report_agent.memo import (
    evaluate_and_publish_memo,
    get_recent_memos as toolkit_get_recent_memos,
)
from report_agent.memo.publish import DEFAULT_MAX_SAVE_ATTEMPTS
from report_agent.schemas import RawTransformSpec
from report_agent.session import (
    DEFAULT_SESSION_ID,
    DEFAULT_SESSION_TTL_SECONDS,
    SessionManager,
    SessionState,
)
from report_agent.store.ingest import (
    _validate_path_within_root,
    _validate_site_id as _validate_site_slug,
    ingest_to_csv,
)
from report_agent.store.repository import get_coverage as store_get_coverage
from report_agent.store.scaffold import build_scaffold_config_dict
from report_agent.store.transform import execute_transform, preview_transform
from report_agent.toolkit import (
    ToolLedger,
    build_weekly_snapshot as toolkit_build_weekly_snapshot,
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
_SESSION_MANAGER = SessionManager(ttl_seconds=DEFAULT_SESSION_TTL_SECONDS)
_TRANSPORT_MODE_LOCK = threading.RLock()
_CURRENT_TRANSPORT: Literal["stdio", "streamable-http"] = "stdio"
_DEFAULT_STORE_ROOT = ROOT_DIR / "data" / "store"
_DEFAULT_LEDGER_DIR = ROOT_DIR / "out" / "mcp_sessions"
_MAX_SAVE_ATTEMPTS = DEFAULT_MAX_SAVE_ATTEMPTS
DEFAULT_SITE_ENV_VAR = "REPORT_AGENT_DEFAULT_SITE"

mcp = FastMCP("report-agent")


def _sanitize_text(text: str) -> str:
    """Redact any AIza-shaped API key from error messages."""
    return _API_KEY_RE.sub("[REDACTED_API_KEY]", str(text))


def _resolve_path(raw: Optional[str], default_rel: str) -> Path:
    val = raw.strip() if (raw is not None and raw.strip()) else default_rel
    p = Path(val)
    return p if p.is_absolute() else (ROOT_DIR / p)


def _resolve_safe_data_path(raw: str) -> Path:
    """Resolve an input file/directory strictly inside ROOT_DIR / 'data' (blocks path traversal)."""
    clean = str(raw).strip()
    if not clean:
        raise ValueError("Đường dẫn dữ liệu đầu vào rỗng.")
    candidate = Path(clean)
    if not candidate.is_absolute():
        candidate = ROOT_DIR / candidate
    resolved = candidate.resolve()
    allowed_root = (ROOT_DIR / "data").resolve()
    if not resolved.is_relative_to(allowed_root):
        raise ValueError(
            f"Đường dẫn bị từ chối vì nằm ngoài thư mục data/ được phép: '{raw}'."
        )
    if not resolved.exists():
        raise FileNotFoundError(f"Không tìm thấy đường dẫn dữ liệu: '{raw}'.")
    return resolved


def _resolve_site_id(site_id: Optional[str]) -> str:
    """Resolve site_id from explicit argument or REPORT_AGENT_DEFAULT_SITE env var.

    Raises ValueError if neither is supplied so no site is hardcoded in the MCP server.
    """
    if site_id is not None and str(site_id).strip():
        return str(site_id).strip()
    env_site = os.environ.get(DEFAULT_SITE_ENV_VAR, "").strip()
    if env_site:
        return env_site
    raise ValueError(
        "Thiếu tham số bắt buộc `site_id`. Hãy truyền rõ `site_id` "
        f"(xem danh sách qua `list_sites`) hoặc cấu hình biến môi trường `{DEFAULT_SITE_ENV_VAR}`."
    )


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


def get_transport_mode() -> Literal["stdio", "streamable-http"]:
    """Return the active MCP transport mode ('stdio' or 'streamable-http')."""
    with _TRANSPORT_MODE_LOCK:
        return _CURRENT_TRANSPORT


def set_transport_mode(transport: Literal["stdio", "streamable-http"]) -> None:
    """Set the active MCP transport mode used for session isolation enforcement."""
    global _CURRENT_TRANSPORT
    if transport not in ("stdio", "streamable-http"):
        raise ValueError(f"Transport không hợp lệ: '{transport}'.")
    with _TRANSPORT_MODE_LOCK:
        _CURRENT_TRANSPORT = transport


def _extract_session_id_from_context(ctx: Optional[Context] = None) -> Optional[str]:
    """Extract transport/request session identifier from FastMCP Context when available."""
    active_ctx = ctx
    if active_ctx is None:
        try:
            active_ctx = mcp.get_context()
        except Exception:
            return None
    if active_ctx is None:
        return None

    try:
        req_ctx = active_ctx.request_context
    except (ValueError, LookupError, AttributeError):
        return None
    if req_ctx is None:
        return None

    # 1. Streamable HTTP request headers (e.g. Mcp-Session-Id / X-Session-Id)
    req = getattr(req_ctx, "request", None)
    if req is not None:
        headers = getattr(req, "headers", None)
        if headers is not None:
            lowered_headers: dict[str, str] = {}
            if hasattr(headers, "items"):
                for k, v in headers.items():
                    if k is not None and v is not None:
                        lowered_headers[str(k).strip().lower()] = str(v).strip()
            for header_name in ("mcp-session-id", "x-mcp-session-id", "x-session-id"):
                val = lowered_headers.get(header_name, "")
                if val:
                    return val
        req_sid = getattr(req, "session_id", None)
        if isinstance(req_sid, str) and req_sid.strip():
            return req_sid.strip()

    # 2. MCP request _meta fields (session_id / client_id)
    meta = getattr(req_ctx, "meta", None)
    if meta is not None:
        for attr in ("session_id", "client_id"):
            val = getattr(meta, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        extra = getattr(meta, "model_extra", None)
        if isinstance(extra, dict):
            for key in ("session_id", "client_id"):
                val = extra.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        if isinstance(meta, dict):
            for key in ("session_id", "client_id"):
                val = meta.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

    # 3. Explicit transport session attribute on underlying session object
    session_obj = getattr(req_ctx, "session", None)
    if session_obj is not None:
        for attr in ("mcp_session_id", "session_id"):
            val = getattr(session_obj, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()

    return None


def _resolve_session_id(
    session_id: Optional[str],
    *,
    ctx: Optional[Context] = None,
) -> str:
    """Resolve logical session_id.

    - Explicit non-blank `session_id` always takes precedence.
    - Otherwise tries extracting from FastMCP request Context (headers/meta/session).
    - In `streamable-http` mode, missing both explicit `session_id` and transport context
      raises ValueError (never falls back to a shared 'default' session).
    - In single-user `stdio` mode, falls back to immutable `'default'`.
    """
    if session_id is not None and str(session_id).strip():
        return str(session_id).strip()
    ctx_sid = _extract_session_id_from_context(ctx)
    if ctx_sid:
        return ctx_sid
    if get_transport_mode() == "streamable-http":
        raise ValueError(
            "Chế độ streamable-http yêu cầu truyền tham số `session_id` hoặc header "
            "`Mcp-Session-Id` hợp lệ (không được fallback về session 'default' dùng chung)."
        )
    return DEFAULT_SESSION_ID


def get_session_state(session_id: Optional[str] = None) -> SessionState:
    """Return the active SessionState for the given session_id (defaults to 'default' on stdio)."""
    return _SESSION_MANAGER.get_or_create(_resolve_session_id(session_id))


def get_session_ledger(session_id: Optional[str] = None) -> ToolLedger:
    """Return the active MCP session ToolLedger instance (defaults to 'default' on stdio)."""
    return _SESSION_MANAGER.get_or_create(_resolve_session_id(session_id)).ledger


def reset_session_ledger(session_id: Optional[str] = None) -> ToolLedger:
    """Reset only the specified MCP session ToolLedger without mutating any default alias."""
    target_sid = (
        str(session_id).strip()
        if (session_id is not None and str(session_id).strip())
        else DEFAULT_SESSION_ID
    )
    return _SESSION_MANAGER.reset(target_sid).ledger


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


def save_session_ledger(
    path: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Path:
    """Persist the specified MCP session ToolLedger to tool_ledger.json."""
    session = _SESSION_MANAGER.get_or_create(_resolve_session_id(session_id))
    with session.lock:
        if path is not None and path.strip():
            dst = _resolve_path(
                path,
                f"out/mcp_sessions/{session.ledger.session_id}_tool_ledger.json",
            )
        else:
            dst = _DEFAULT_LEDGER_DIR / f"{session.ledger.session_id}_tool_ledger.json"
        return session.ledger.save(dst)


def _call_toolkit_tool(
    fn: Callable[..., Any],
    *args: Any,
    site_id: Optional[str] = None,
    require_site: bool = False,
    session_id: Optional[str] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run a toolkit function safely under stdout redirection and isolated session ToolLedger."""

    def _impl() -> dict[str, Any]:
        call_args = args
        if require_site:
            clean_site = _resolve_site_id(site_id)
            _validate_site_id(clean_site)
            call_args = (clean_site, *args)
        session = _SESSION_MANAGER.get_or_create(_resolve_session_id(session_id))
        with session.lock:
            res = fn(*call_args, ledger=session.ledger, **kwargs)
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def get_schema(
    site_id: Optional[str] = None,
    reset_ledger: bool = False,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Trả schema bảng box_daily/site_daily, mô tả cột, đơn vị, danh sách box_id, thiết bị, vùng phủ ngày và caveats."""

    def _impl() -> dict[str, Any]:
        clean_site = _resolve_site_id(site_id)
        _validate_site_id(clean_site)
        resolved_sid = _resolve_session_id(session_id)
        session = (
            _SESSION_MANAGER.reset(resolved_sid)
            if reset_ledger
            else _SESSION_MANAGER.get_or_create(resolved_sid)
        )
        with session.lock:
            res = toolkit_get_schema(
                clean_site,
                ledger=session.ledger,
                store_root=_DEFAULT_STORE_ROOT,
            )
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def query_data(
    site_id: Optional[str] = None,
    sql: str = "",
    limit: int = 500,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Chạy truy vấn SQL chỉ đọc (SELECT/WITH) qua DuckDB in-memory trên box_daily và site_daily (giới hạn 500 dòng, có sql_guard)."""
    return _call_toolkit_tool(
        toolkit_query_data,
        sql,
        site_id=site_id,
        require_site=True,
        session_id=session_id,
        limit=limit,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def compare_periods(
    site_id: Optional[str] = None,
    a_from: str = "",
    a_to: str = "",
    b_from: str = "",
    b_to: str = "",
    metrics: Optional[list[str]] = None,
    group_by: Literal["box", "device", "site"] = "box",
    device: Optional[Literal["pc", "mob"]] = None,
    box_ids: Optional[list[str]] = None,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """So sánh 2 khoảng ngày bất kỳ trên kho dữ liệu (delta, %, pp, eligible_for_wow, robust cho cặp 7 ngày)."""
    return _call_toolkit_tool(
        toolkit_compare_periods,
        a_from,
        a_to,
        b_from,
        b_to,
        site_id=site_id,
        require_site=True,
        session_id=session_id,
        metrics=metrics,
        group_by=group_by,
        device=device,
        box_ids=box_ids,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def decompose_change(
    site_id: Optional[str] = None,
    a_from: str = "",
    a_to: str = "",
    b_from: str = "",
    b_to: str = "",
    device: Literal["pc", "mob"] = "mob",
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Phân rã biến động tổng click Detail theo từng box (contrib_pp, click/ngày, leave_one_pair_out, direction_days_label, robust_summary_vi)."""
    return _call_toolkit_tool(
        toolkit_decompose_change,
        a_from,
        a_to,
        b_from,
        b_to,
        site_id=site_id,
        require_site=True,
        session_id=session_id,
        device=device,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def calc(
    expression: Optional[str] = None,
    inputs: Optional[list[str]] = None,
    expressions: Optional[dict[str, str]] = None,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Tính toán 1 biểu thức (`expression`) hoặc batch nhiều biểu thức (`expressions={name: expr}`) an toàn bằng AST và ghi vào ToolLedger."""
    return _call_toolkit_tool(
        toolkit_calc,
        expression,
        inputs=inputs,
        expressions=expressions,
        session_id=session_id,
    )


@mcp.tool()
def build_weekly_snapshot(
    site_id: Optional[str] = None,
    a_from: str = "",
    a_to: str = "",
    b_from: str = "",
    b_to: str = "",
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Tính trọn bộ phần xác định Cấp 3 trong 1 call_id: Scorecard 2x7, Phụ lục 11 cột (Mob/PC + Tổng), phân rã mover và anomalies_to_investigate."""
    return _call_toolkit_tool(
        toolkit_build_weekly_snapshot,
        a_from,
        a_to,
        b_from,
        b_to,
        site_id=site_id,
        require_site=True,
        session_id=session_id,
        store_root=_DEFAULT_STORE_ROOT,
    )


@mcp.tool()
def ingest_data(
    site_id: Optional[str] = None,
    data_dir: Optional[str] = None,
    web_files: Optional[list[str]] = None,
    box_files: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Nạp dữ liệu thô (Excel/CSV Metabase) vào kho data/store/<site_id>/*.csv (idempotent, chỉ cho phép đường dẫn trong data/)."""

    def _impl() -> dict[str, Any]:
        clean_site = _resolve_site_id(site_id)
        _validate_site_id(clean_site)
        safe_dir = _resolve_safe_data_path(data_dir) if data_dir is not None else None
        safe_web = [_resolve_safe_data_path(p) for p in web_files] if web_files is not None else None
        safe_box = [_resolve_safe_data_path(p) for p in box_files] if box_files is not None else None
        report = ingest_to_csv(
            clean_site,
            data_dir=safe_dir,
            web_files=safe_web,
            box_files=safe_box,
            store_root=_DEFAULT_STORE_ROOT,
            allowed_data_root=ROOT_DIR / "data",
            auto_apply_transform=True,
        )
        return {
            "status": "ok",
            **report.model_dump(mode="json"),
        }

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def inspect_raw_files(
    data_dir: Optional[str] = None,
    files: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Khảo sát cấu trúc file thô (.xlsx/.csv) trong data/ không đòi hỏi schema chuẩn (trả header, kiểu cột, distinct values, min/max, 5 dòng mẫu)."""

    def _impl() -> dict[str, Any]:
        allowed_root = (ROOT_DIR / "data").resolve()
        safe_dir = _resolve_safe_data_path(data_dir) if data_dir is not None else None
        result = inspect_unstructured_files(
            data_root=allowed_root,
            data_dir=safe_dir,
            files=files,
        )
        return {
            "status": "ok",
            **result,
        }

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def preview_raw_transform(
    spec_dict: dict[str, Any],
    site_id: Optional[str] = None,
) -> dict[str, Any]:
    """Chạy thử (dry-run) đặc tả RawTransformSpec và trả về 5 dòng mẫu sau biến đổi, lỗi/cảnh báo hậu điều kiện và báo cáo đối soát."""

    def _impl() -> dict[str, Any]:
        if not isinstance(spec_dict, dict):
            raise ValueError("spec_dict phải là object/dict JSON hợp lệ.")
        payload = dict(spec_dict)
        if site_id is not None and str(site_id).strip():
            clean_site = _validate_site_slug(str(site_id))
            payload.setdefault("site_id", clean_site)
            if str(payload["site_id"]).strip() != clean_site:
                raise ValueError(
                    f"site_id ('{clean_site}') không khớp với spec_dict['site_id'] ('{payload['site_id']}')."
                )
        elif "site_id" not in payload or not str(payload.get("site_id", "")).strip():
            clean_site = _validate_site_slug(_resolve_site_id(None))
            payload["site_id"] = clean_site
        else:
            clean_site = _validate_site_slug(str(payload["site_id"]))
            payload["site_id"] = clean_site

        spec = RawTransformSpec.model_validate(payload)
        sites_root = (ROOT_DIR / "knowledge" / "sites").resolve()
        site_yaml_path = _validate_path_within_root(
            sites_root / f"{clean_site}.yaml",
            sites_root,
            label="site config",
        )
        site_cfg = load_site_config(site_yaml_path) if site_yaml_path.exists() else None

        allowed_root = (ROOT_DIR / "data").resolve()
        report = preview_transform(spec, data_root=allowed_root, site_cfg=site_cfg)
        return {
            "status": "ok" if report.ok else "fail",
            **report.to_dict(),
        }

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def apply_raw_transform(
    site_id: Optional[str] = None,
    spec_dict: Optional[dict[str, Any]] = None,
    save_recipe: bool = True,
    scaffold_site_if_missing: bool = False,
    detail_pattern: Optional[str] = None,
    auto_ingest: bool = True,
    stage_debug_csv: bool = False,
) -> dict[str, Any]:
    """Áp dụng RawTransformSpec: chặn nếu preview FAIL, lưu recipe knowledge/transforms/<site_id>.yaml, tùy chọn scaffold site mới và nạp vào data/store/<site_id>/."""

    def _impl() -> dict[str, Any]:
        clean_site = _validate_site_slug(_resolve_site_id(site_id))
        if not isinstance(spec_dict, dict):
            raise ValueError("spec_dict phải là object/dict JSON hợp lệ.")
        payload = dict(spec_dict)
        payload.setdefault("site_id", clean_site)
        if str(payload["site_id"]).strip() != clean_site:
            raise ValueError(
                f"site_id ('{clean_site}') không khớp với spec_dict['site_id'] ('{payload['site_id']}')."
            )
        payload["site_id"] = clean_site
        spec = RawTransformSpec.model_validate(payload)

        sites_root = (ROOT_DIR / "knowledge" / "sites").resolve()
        site_yaml_path = _validate_path_within_root(
            sites_root / f"{clean_site}.yaml",
            sites_root,
            label="site config",
        )
        existing_site_cfg = load_site_config(site_yaml_path) if site_yaml_path.exists() else None

        allowed_root = (ROOT_DIR / "data").resolve()
        tx_result = execute_transform(spec, data_root=allowed_root, site_cfg=existing_site_cfg)
        if not tx_result.report.ok:
            return {
                "status": "error",
                "error_type": "TransformValidationError",
                "message": (
                    f"Chặn apply_raw_transform cho '{clean_site}' vì preview không đạt: "
                    + "; ".join(tx_result.report.errors or ["reconciliation failed"])
                ),
                "details": tx_result.report.to_dict(),
            }

        recipe_path_str: Optional[str] = None
        if save_recipe:
            transforms_root = (ROOT_DIR / "knowledge" / "transforms").resolve()
            recipe_path = _validate_path_within_root(
                transforms_root / f"{clean_site}.yaml",
                transforms_root,
                label="transform recipe",
            )
            transforms_root.mkdir(parents=True, exist_ok=True)
            recipe_yaml = yaml.safe_dump(
                spec.model_dump(mode="json"),
                allow_unicode=True,
                sort_keys=False,
            )
            recipe_path.write_text(recipe_yaml, encoding="utf-8")
            recipe_path_str = str(recipe_path)

        scaffolded_site_path_str: Optional[str] = None
        if scaffold_site_if_missing and not site_yaml_path.exists():
            cfg_dict = build_scaffold_config_dict(
                clean_site,
                website_df=tx_result.website_df,
                box_df=tx_result.box_df,
                detail_pattern_override=detail_pattern,
                transform_spec=spec,
            )
            sites_root.mkdir(parents=True, exist_ok=True)
            site_yaml_text = yaml.safe_dump(
                cfg_dict,
                allow_unicode=True,
                sort_keys=False,
            )
            site_yaml_path.write_text(site_yaml_text, encoding="utf-8")
            scaffolded_site_path_str = str(site_yaml_path)

        ingest_report_dict: Optional[dict[str, Any]] = None
        if auto_ingest:
            ingest_report = ingest_to_csv(
                clean_site,
                store_root=_DEFAULT_STORE_ROOT,
                site_config_path=site_yaml_path,
                allowed_data_root=allowed_root,
                transform_spec=spec,
                stage_debug_csv=stage_debug_csv,
            )
            ingest_report_dict = ingest_report.model_dump(mode="json")

        return {
            "status": "ok",
            "site_id": clean_site,
            "recipe_path": recipe_path_str,
            "scaffolded_site_yaml": scaffolded_site_path_str,
            "preview": tx_result.report.to_dict(),
            "ingest": ingest_report_dict,
        }

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def get_recent_memos(
    site_id: Optional[str] = None,
    limit: int = 2,
    out_dir: str = "out",
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Đọc tóm tắt tối đa `limit` kỳ memo đã xuất bản gần nhất của `site_id` (Headline, Top Findings, P0/P1/P2) để đối chiếu tiến độ xuyên kỳ."""

    def _impl() -> dict[str, Any]:
        clean_site = _resolve_site_id(site_id)
        _validate_site_id(clean_site)
        resolved_out = _resolve_path(out_dir, "out")
        session = _SESSION_MANAGER.get_or_create(_resolve_session_id(session_id))
        with session.lock:
            res = toolkit_get_recent_memos(
                clean_site,
                limit=limit,
                out_dir=resolved_out,
                ledger=session.ledger,
            )
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def get_site_context(
    site_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Trả ngữ cảnh tĩnh của site (sơ đồ UI, trạng thái xác minh giao diện, vai trò box, ngưỡng tham khảo; không chứa số kỳ nào)."""
    return _call_toolkit_tool(
        toolkit_get_site_context,
        site_id=site_id,
        require_site=True,
        session_id=session_id,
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
    site_id: Optional[str] = None,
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
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Vẽ biểu đồ khai báo Canva-ready (200 DPI, Segoe UI), kiểm tra Zero LLM Math trên tiêu đề/chú thích và ghi plotted_data vào ToolLedger."""

    def _impl() -> dict[str, Any]:
        clean_site = _resolve_site_id(site_id)
        _validate_site_id(clean_site)
        resolved_run_id = _resolve_memo_run_id(clean_site, run_id)
        resolved_out = _resolve_path(out_dir, "out")
        session = _SESSION_MANAGER.get_or_create(_resolve_session_id(session_id))
        with session.lock:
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
                ledger=session.ledger,
                store_root=_DEFAULT_STORE_ROOT,
            )
            if res.status == "ok" and isinstance(res.data, dict):
                raw_chart_path = res.data.get("chart_path")
                rel_path = res.data.get("relative_path")
                if raw_chart_path:
                    cpath = Path(str(raw_chart_path))
                    if rel_path:
                        session.chart_paths[str(rel_path).replace("\\", "/")] = cpath
                    session.chart_paths[cpath.name] = cpath
        return res.model_dump(mode="json")

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.tool()
def save_memo(
    markdown: str,
    site_id: Optional[str] = None,
    run_id: Optional[str] = None,
    export_docx: bool = True,
    out_dir: str = "out",
    force_export: bool = False,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Kiểm định Hard Gate (verify_numbers + lint_executive) trước khi xuất memo.md/memo.docx; lưu draft_vK.md nếu chưa đạt."""

    def _impl() -> dict[str, Any]:
        clean_site = _resolve_site_id(site_id)
        _validate_site_id(clean_site)
        if not markdown or not markdown.strip():
            raise ValueError("Nội dung markdown của memo rỗng.")

        resolved_sid = _resolve_session_id(session_id)
        out_base = _resolve_path(out_dir, "out")
        clean_run_id = _resolve_memo_run_id(clean_site, run_id)
        run_dir = out_base / clean_run_id

        cfg_path = ROOT_DIR / "knowledge" / "sites" / f"{clean_site}.yaml"
        site_cfg = load_site_config(cfg_path) if cfg_path.exists() else None
        session = _SESSION_MANAGER.get_or_create(resolved_sid)

        with session.lock:
            next_attempt = session.save_attempts.get(clean_run_id, 0) + 1
            result = evaluate_and_publish_memo(
                markdown,
                site_id=clean_site,
                run_id=clean_run_id,
                run_dir=run_dir,
                ledger=session.ledger,
                site_cfg=site_cfg,
                chart_map=dict(session.chart_paths),
                attempt=next_attempt,
                max_attempts=_MAX_SAVE_ATTEMPTS,
                export_docx=export_docx,
                force_export=force_export,
                root_dir=ROOT_DIR,
            )
            if result["status"] in {"needs_revision", "needs_human_review"}:
                session.save_attempts[clean_run_id] = int(result["attempt"])
            return result

    try:
        return _run_with_stderr_stdout(_impl)
    except (FileNotFoundError, ValueError) as exc:
        return _error_payload(exc)


@mcp.resource("report://sites")
def resource_sites() -> str:
    """Resource JSON liệt kê các site được hỗ trợ và trạng thái UI."""
    return json.dumps(list_sites(), ensure_ascii=False, indent=2)


def _format_site_box_mapping(site_id: str) -> str:
    """Dynamically build a box_id -> display_name mapping table from knowledge/sites/<site_id>.yaml."""
    cfg_path = ROOT_DIR / "knowledge" / "sites" / f"{site_id}.yaml"
    if not cfg_path.exists():
        return ""
    try:
        cfg = load_site_config(cfg_path)
    except Exception:
        return ""

    lines = [
        f"### Bảng ánh xạ tên box cho `{cfg.metadata.site_display_name}` (`{cfg.metadata.site_id}`)",
        "| `box_id` (cấm in thô lên memo) | Tên tiếng Việt bắt buộc | Loại nguồn | `exit_semantics` |",
        "| --- | --- | --- | --- |",
    ]
    for box in cfg.registry.boxes:
        label = box.short_name or box.display_name
        display_col = (
            f"{box.display_name} (gọn: {label})"
            if label != box.display_name
            else box.display_name
        )
        lines.append(
            f"| `{box.box_id}` | {display_col} | `{box.source_type}` | `{box.exit_semantics}` |"
        )
    lines.append("| `cross_device_known` | Cross-device (đã biết) | `cross_device` | `normal` |")
    lines.append(
        f"- **Trạng thái xác minh UI:** PC=`{cfg.ui_layout.pc.status}`, "
        f"Mobile=`{cfg.ui_layout.mob.status}` (tuyệt đối không suy diễn vị trí giao diện trên thiết bị `unknown`)."
    )
    return "\n".join(lines)


@mcp.prompt()
def weekly_analyst_memo(
    site_id: Optional[str] = None,
    date_from: str = "",
    date_to: str = "",
) -> str:
    """Nạp Analyst Playbook + site context để Agent tự điều tra bằng toolkit và lưu memo.md/memo.docx."""
    clean_site = _resolve_site_id(site_id)
    _validate_site_id(clean_site)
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

    box_mapping_block = _format_site_box_mapping(clean_site)
    box_mapping_section = f"\n\n{box_mapping_block}\n" if box_mapping_block else ""
    period_clause = (
        f"trong khoảng ngày `{date_from.strip()}` → `{date_to.strip()}`"
        if (date_from.strip() and date_to.strip())
        else "(gọi `get_schema` để xác định vùng phủ ngày hiện có)"
    )

    return (
        f"Bạn là Analyst Agent phụ trách viết **Weekly Analyst Memo** cho site `{clean_site}` "
        f"{period_clause}.\n\n"
        "Hãy thực hiện tuần tự bằng các MCP tools có sẵn: ưu tiên `get_schema(site_id=..., reset_ledger=True)` khi bắt đầu kỳ mới, "
        "`get_site_context`, `get_recent_memos` (đối chiếu đầu việc P0/P1 kỳ trước), và **`build_weekly_snapshot`** (tính trọn bộ Scorecard 2x7, Phụ lục 11 cột, phân rã mover và `anomalies_to_investigate` chỉ trong 1 lượt gọi); "
        "sau đó chỉ gọi thêm `query_data`, batch `calc(expressions={...}, inputs=[...])`, và `plot_chart` để đào sâu các bất thường (hoặc dùng `compare_periods`, `decompose_change` khi cần truy vấn khung ngày tùy biến) — "
        "tuyệt đối KHÔNG tính nhẩm và KHÔNG bịa số ngoài `ToolLedger`.\n"
        "Khi soạn bản nháp gửi lãnh đạo (Executive Surface), tuyệt đối KHÔNG chèn mã `(c-000X)`, `box_id` thô "
        "hay cờ/cú pháp kỹ thuật vào memo và biểu đồ (truy vết nằm trong `audit/tool_ledger.json`); "
        "làm tròn số nguyên cho số lượng >= 10, dùng `robust_summary_vi` cho cột Độ bền, "
        "tính Opportunity Sizing bằng `calc` (kèm `inputs=[...]` trỏ đúng `call_id` nguồn) khi có khoảng cách hiệu suất lớn, "
        "và tách rõ đầu mối Action Plan (`BI / Tracking`, `Product / Frontend`, `RecSys / Biên tập`) kèm hạn chốt đề xuất.\n"
        "Tinh chỉnh **văn phong Executive tự nhiên**: chỉ gắn `[SỐ LIỆU]` ở `Headline` hoặc ý mở đầu chính của mỗi Phát hiện "
        "(không lặp `[SỐ LIỆU]` cơ học ở mọi bullet liên tiếp; giữ `[GIẢ THUYẾT]` cho suy luận và `[CẦN XÁC NHẬN]` cho câu hỏi ngoài dữ liệu); "
        "trình bày giả thuyết theo câu văn 2 vế tự nhiên (`**Giả thuyết:** ... **Kiểm chứng:** ...`) thay cho chuỗi cụt `Ủng hộ: ... Chưa đủ: ... Kiểm chứng: ...`; "
        "trong thân bài dùng cụm `\"lượt tiếp cận box/ngày\"` thay cho `user-box-days/ngày` (chỉ giữ đúng 1 câu chú thích chuẩn `user-box-days, không phải người dùng độc nhất` ở đầu Phụ lục).\n"
        "Khóa khung **đọc 3 phút**: thân memo trước Phụ lục **≤ 1,200 từ** (Headline ≤ 65 từ, mỗi bullet ≤ 40 từ và tuyệt đối không nhồi >= 8 token số vào 1 bullet văn xuôi; dùng ngày định dạng Việt Nam trong văn bản, bỏ lặp tiêu đề PNG ở caption ảnh).\n"
        "Đặt **Bảng \"Mốc neo tổng quan 60 giây\" (Baseline Scorecard)** ngay dưới Headline gồm 2 dòng (`Mobile Web`, `PC Desktop`) với đủ 7 cột (`PV nền W2/ngày (WoW)`, `Users nền/ngày (WoW)`, `View Detail/ngày (WoW)`, `Click Detail/ngày (W1 → W2 · WoW)`, `CTR chung Detail (W1 → W2)`, `Tỷ trọng Detail / Click nội bộ` từ `query_data` nhóm theo `chart3_group != 'Other_Site'`), kèm chỉ 2–3 bullet siêu gọn (≤ 30 từ/bullet) bên dưới bảng.\n"
        "Gom Action Plan thành **1 bảng giao việc tuần duy nhất (5–6 đầu việc)** cân bằng **2 làn rõ ràng**: "
        "(1) **Làn P0 (Điều tra & Xác minh tuần này — Thứ Ba–Thứ Tư):** xuất log theo giờ ngày đột biến, đối chiếu lịch release/tracking, xác minh sơ đồ UI chưa có (`unknown`); "
        "(2) **Làn P1/P2 (Tối ưu Sản phẩm / UX / Thuật toán vào Sprint — Thứ Sáu / Sprint tới):** bắt buộc đưa hành động cụ thể cho các điểm nghẽn cấu trúc đã đủ dữ liệu trên thiết bị có UI đã xác minh (ví dụ: thu hẹp khoảng cách CTR/CTP giữa box thuật toán và box biên tập cùng khu vực, tinh gọn nhóm box phụ/cột phụ CTR thấp, lọc trùng bài hoặc cải thiện định dạng hiển thị, và luôn tôn trọng mọi ràng buộc doanh thu/quảng cáo trong `site_context`). "
        "Mục **Câu hỏi cần người trả lời** chỉ giữ **1–2 câu hỏi xác nhận/quyết định** dành riêng cho Lãnh đạo hoặc Ban Biên tập (hoặc dẫn chiếu siêu gọn tới mã P0), **cấm chép lại nguyên văn các dòng P0** và không lặp chuỗi `%` chi tiết.\n"
        "Ngân sách biểu đồ **3–4 hình**: ngoài 2–3 biểu đồ chính (ưu tiên `top_n=6` cho waterfall có nhiều box), cho phép thêm biểu đồ thứ 4 dạng `grouped_bar` phân kỳ so sánh `Click WoW (%)` giữa PC và Mobile khi 2 nền tảng biến động trái chiều rõ rệt.\n"
        "Phụ lục khổ ngang A4 gồm: 1 dòng giải thích ký hiệu ngắn (`pp`, `n/m`, ngưỡng tham chiếu từ cấu hình site); khối **Ngữ cảnh vị trí & vai trò box (thiết bị đã xác minh)** trích ngắn 4–5 dòng từ `site_context` (nêu rõ box `terminal` có `Exit View` cao là bình thường, box `retention_proxy` giữ mạch đọc hiểu ngược theo `100% - Exit View`, phân bổ cột/định dạng các box trên thiết bị đã xác minh, và ghi rõ mọi thiết bị ở trạng thái `unknown` là chưa xác minh giao diện); và Bảng KPI Phụ lục A & B chuẩn **11 cột** (`Box | View/ngày | Tỷ trọng View (%) | Click/ngày | Click WoW | CTR (%) | CTP (%) | CTP WoW | Exit View (%) | Đóng góp (pp) | Độ bền`) có đủ `View/ngày`, `Tỷ trọng View (%)` (`view_share_pct`), `CTP (%)` tuyệt đối cạnh `CTP WoW` (`ctp_wow_pct`), dòng **`Tổng toàn Detail`** cuối mỗi bảng, đồng nhất `n/m` cho cột `Đóng góp (pp)`, và gọn hóa footnote `(*1)` (chỉ đánh số cho box đảo dấu / hụt >50% biên độ; box thiếu số ngày cùng chiều ghi gọn ngay trong ô).\n"
        "Khi hoàn tất bản nháp, hãy gọi `save_memo(markdown=..., site_id='"
        f"{clean_site}', export_docx=True)`. `save_memo` áp dụng cổng chặn cứng (Hard Gate): nếu `status == 'needs_revision'` "
        "(do `verify_numbers.unmatched`, `semantic_mismatches`, hoặc `style_warnings`), bản nháp chỉ lưu vào `audit/draft_vK.md` và chưa xuất `.docx`; "
        "hãy sửa triệt để theo `revision_hint` và gọi `save_memo` lại tối đa **2 vòng**."
        f"{box_mapping_section}\n"
        "---\n\n"
        f"{playbook_text}\n\n"
        "---\n\n"
        f"{site_ctx_text}"
    )


@mcp.prompt()
def transform_raw_data(
    site_id: Optional[str] = None,
    data_dir: str = "",
    user_goal: str = "",
) -> str:
    """Hướng dẫn quy trình 4 bước chuẩn hóa file export thô bằng RawTransformSpec và nạp vào kho chuẩn."""
    env_site = os.environ.get(DEFAULT_SITE_ENV_VAR, "").strip()
    effective_site = (
        str(site_id).strip() if (site_id is not None and str(site_id).strip()) else env_site
    )
    if effective_site:
        clean_site = _validate_site_slug(effective_site)
        site_label = f"`{clean_site}`"
    else:
        clean_site = ""
        site_label = "(site mới hoặc hiện có — xác nhận `site_id` dạng slug chữ thường với người dùng)"

    dir_clause = (
        f"trong thư mục `{data_dir.strip()}`"
        if data_dir.strip()
        else "trong thư mục `data/`"
    )
    goal_clause = (
        f"\n**Yêu cầu người dùng:** {user_goal.strip()}\n"
        if user_goal.strip()
        else ""
    )

    return (
        f"Bạn là Data Engineering Agent chuẩn hóa dữ liệu thô cho site {site_label} {dir_clause}."
        f"{goal_clause}\n\n"
        "Hãy thực hiện đúng **4 bước bắt buộc** sau (tuyệt đối KHÔNG tự sửa dữ liệu từng dòng bằng LLM, KHÔNG sinh code Python tự do):\n"
        "1. **Khảo sát file thô:** Gọi `inspect_raw_files(data_dir=..., files=...)` trước để đọc tên sheet, dòng header gợi ý, "
        "tên cột gốc, `distinct_values`, `numeric_stats` (`min`/`max`/`p50`) và 5 dòng mẫu. Tuyệt đối không đoán tên cột.\n"
        "2. **Dựng `RawTransformSpec`:** Đối chiếu hồ sơ cột với yêu cầu người dùng để xây dựng `spec_dict` gồm:\n"
        "   - `source` (`files`, `sheet_name`, `header_row`, `delimiter`)\n"
        "   - `filters` (chỉ biểu thức SQL an toàn không chứa subquery)\n"
        "   - `column_map` (chiều nhất quán `cột_gốc -> cột_chuẩn`)\n"
        "   - `value_maps` (chuẩn hóa `Type` về `pc`/`mob`/`others`)\n"
        "   - `computed_columns` (ví dụ scale `Exit View Rate` từ 0–100 về `[0..1]`)\n"
        "   - `defaults` (gán `Domain` tĩnh nếu file thiếu cột `Domain`) và `aggregate` (nếu cần gộp dữ liệu theo giờ về ngày).\n"
        "3. **Chạy thử & kiểm soát an toàn:** Gọi `preview_raw_transform(spec_dict=..., site_id=...)`:\n"
        "   - Nếu `status != 'ok'`, có lỗi hậu điều kiện, tỷ lệ dòng bị loại **`dropped_pct > 10%`**, "
        "hoặc chưa rõ quy ước `detail_pattern` của báo mới → **DỪNG LẠI**, trình bày bảng đối soát + 5 dòng mẫu và hỏi người dùng xác nhận.\n"
        "   - Nếu sạch 100% và khớp ý định → sang bước 4.\n"
        "4. **Áp dụng & xác nhận kho dữ liệu:** Gọi `apply_raw_transform(site_id=..., spec_dict=..., save_recipe=True, scaffold_site_if_missing=..., detail_pattern=..., auto_ingest=True)` "
        "(lưu ý: không ghi đè `knowledge/sites/<site_id>.yaml` đã tồn tại), sau đó gọi `get_schema(site_id=..., reset_ledger=True)` "
        "để xác nhận kho dữ liệu mới đã sẵn sàng phân tích."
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
    set_transport_mode(args.transport)
    mcp.settings.host = args.host
    mcp.settings.port = int(args.port)
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
