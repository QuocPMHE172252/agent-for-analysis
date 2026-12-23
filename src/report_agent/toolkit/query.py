"""Read-only DuckDB query_data and get_schema tools backed by the CSV data store."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Optional, Union

import duckdb
import pandas as pd

from report_agent.data.local_provider import load_site_config
from report_agent.store.repository import get_coverage, load_box_daily, load_site_daily
from report_agent.store.schema import (
    BOX_DAILY_COLUMNS,
    SITE_DAILY_COLUMNS,
    coerce_site_daily_dtypes,
)
from report_agent.toolkit.envelope import (
    ToolLedger,
    ToolResult,
    get_standard_caveats,
    load_metric_dictionary,
    sanitize_json_value,
)
from report_agent.toolkit.sql_guard import SqlGuardError, validate_sql

MAX_QUERY_LIMIT = 500
DEFAULT_QUERY_TIMEOUT_SEC = 10.0

_DEFAULT_SITES_DIR = Path(__file__).resolve().parents[3] / "knowledge" / "sites"

_BOX_COLUMN_META: dict[str, tuple[str, str, str]] = {
    "site_id": ("VARCHAR", "id", "Mã site (vd: thanhnien)."),
    "date": ("DATE", "YYYY-MM-DD", "Ngày dữ liệu (kiểu DATE trong DuckDB; dùng được ISODOW/DAYOFWEEK/DATE_TRUNC)."),
    "device": ("VARCHAR", "enum", "Thiết bị: 'pc' hoặc 'mob'."),
    "box_id": ("VARCHAR", "id", "Mã box chuẩn trong registry; 'unmapped' nếu chưa map (không làm rơi dòng)."),
    "box_name_raw": ("VARCHAR", "name", "Tên box gốc từ export Metabase."),
    "display_name": ("VARCHAR", "label", "Tên hiển thị tiếng Việt của box (null nếu unmapped)."),
    "source_type": ("VARCHAR", "enum", "Nguồn box: alg, btv, stream, editorial_event, category_strip (null nếu unmapped)."),
    "group": ("VARCHAR", "enum", "Nhóm box: rec hoặc other_detail (null nếu unmapped)."),
    "tier": ("INTEGER", "1..5", "Tầng UI trên PC (null cho mob, unmapped, dongsukien)."),
    "table_bucket": ("VARCHAR", "bucket", "Phân hoạch 1-1 từ BoxRegistryClassifier."),
    "chart3_group": ("VARCHAR", "label", "Nhóm hiển thị Hình 3 (Box rec ở Detail, Box phụ ở Detail, Home, Category, Other_Site)."),
    "is_detail": ("BOOLEAN", "bool", "True nếu box_name_raw khớp tiền tố trang detail (vd: tn_detail_*)."),
    "views": ("DOUBLE", "count", "Total View của box trong ngày."),
    "user_views": ("DOUBLE", "user-box-days", "Total User View cấp (ngày, thiết bị, box) — user-box-days, KHÔNG phải unique user toàn kỳ."),
    "clicks": ("DOUBLE", "count", "Total Click của box trong ngày."),
    "user_clicks": ("DOUBLE", "user-box-days", "Total User Click cấp (ngày, thiết bị, box) — user-box-days, KHÔNG phải unique user toàn kỳ."),
    "unique_item_views": ("DOUBLE", "count", "Số item duy nhất được view trong box/ngày."),
    "unique_item_clicks": ("DOUBLE", "count", "Số item duy nhất được click trong box/ngày."),
    "sessions": ("DOUBLE", "count", "Total Session."),
    "exit_view_rate": ("DOUBLE", "ratio [0..1]", "Tỷ lệ rời trang theo view. Khi tổng hợp phải tính trọng số Total View: sum(exit_view_rate * views) / sum(views) * 100."),
    "click_depth_avg": ("DOUBLE", "articles", "Độ sâu click trung bình. Khi tổng hợp phải tính trọng số Total Click trên ngày có click (n/m nếu tổng click < 30)."),
    "is_partial_day": ("BOOLEAN", "bool", "True nếu ngày cuối có dấu hiệu nạp dở (< 50% cùng-thứ tuần trước)."),
    "source_file_sha": ("VARCHAR", "sha256", "SHA-256 của file nguồn."),
    "ingested_at": ("VARCHAR", "ISO-8601", "Thời điểm nạp vào kho CSV."),
}

_SITE_COLUMN_META: dict[str, tuple[str, str, str]] = {
    "site_id": ("VARCHAR", "id", "Mã site (vd: thanhnien)."),
    "date": ("DATE", "YYYY-MM-DD", "Ngày dữ liệu (kiểu DATE trong DuckDB)."),
    "device": ("VARCHAR", "enum", "Thiết bị: 'pc', 'mob', hoặc 'others' (lọc device IN ('pc','mob') cho KPI chuẩn)."),
    "pageviews": ("DOUBLE", "count", "Tổng lượt xem trang (Pageview) toàn site theo ngày/thiết bị."),
    "users": ("DOUBLE", "user-days", "Total User cấp ngày/thiết bị (user-days khi cộng nhiều ngày)."),
    "new_users": ("DOUBLE", "count", "Số user mới."),
    "continue_users": ("DOUBLE", "count", "Số user quay lại (có thể null)."),
    "sessions": ("DOUBLE", "count", "Tổng session toàn site (có thể null)."),
    "duration_sec": ("DOUBLE", "seconds", "Thời gian đọc trung bình (giây)."),
    "user_click": ("DOUBLE", "count", "User Click cấp toàn trang (null trên 'others')."),
    "is_partial_day": ("BOOLEAN", "bool", "True nếu ngày cuối có dấu hiệu nạp dở (< 50% cùng-thứ tuần trước)."),
    "source_file_sha": ("VARCHAR", "sha256", "SHA-256 của file nguồn."),
    "ingested_at": ("VARCHAR", "ISO-8601", "Thời điểm nạp vào kho CSV."),
}


def _finalize(result: ToolResult, ledger: Optional[ToolLedger]) -> ToolResult:
    if ledger is not None:
        ledger.record(result)
    return result


def query_data(
    site_id: str,
    sql: str,
    *,
    limit: int = MAX_QUERY_LIMIT,
    timeout_sec: float = DEFAULT_QUERY_TIMEOUT_SEC,
    ledger: Optional[ToolLedger] = None,
    store_root: Optional[Union[Path, str]] = None,
) -> ToolResult:
    """Execute a validated read-only SQL query over box_daily and site_daily in DuckDB in-memory."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    params = {"site_id": site_id, "sql": sql, "limit": limit}
    definitions = [
        "CTR (%) = SUM(clicks) / SUM(views) * 100 (ratio-of-sums).",
        "CTP (%) = SUM(user_clicks) / SUM(user_views) * 100 (user-box-days).",
        "Trong DuckDB, cột date có kiểu DATE (ISODOW(date): 1=Thứ 2 .. 7=Chủ nhật).",
    ]
    caveats: list[str] = []

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="query_data",
                params=params,
                error="Tham số limit phải là số nguyên >= 1.",
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    effective_limit = min(limit, MAX_QUERY_LIMIT)

    try:
        clean_sql = validate_sql(sql)
    except SqlGuardError as exc:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="query_data",
                params=params,
                error=f"SQL bị từ chối bởi sql_guard: {exc}",
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    try:
        box_df = load_box_daily(site_id, store_root=store_root)
    except FileNotFoundError as exc:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="query_data",
                params=params,
                error=str(exc),
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    try:
        site_df = load_site_daily(site_id, store_root=store_root)
    except FileNotFoundError:
        site_df = coerce_site_daily_dtypes(pd.DataFrame(columns=list(SITE_DAILY_COLUMNS)))

    con: Optional[duckdb.DuckDBPyConnection] = None
    timer: Optional[threading.Timer] = None
    try:
        con = duckdb.connect(database=":memory:")
        con.register("_box_daily_raw", box_df)
        con.register("_site_daily_raw", site_df)
        con.execute(
            "CREATE VIEW box_daily AS SELECT * REPLACE (CAST(date AS DATE) AS date) FROM _box_daily_raw"
        )
        con.execute(
            "CREATE VIEW site_daily AS SELECT * REPLACE (CAST(date AS DATE) AS date) FROM _site_daily_raw"
        )
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")

        timed_out = False

        def _interrupt() -> None:
            nonlocal timed_out
            timed_out = True
            if con is not None:
                try:
                    con.interrupt()
                except Exception:
                    pass

        if timeout_sec and timeout_sec > 0:
            timer = threading.Timer(float(timeout_sec), _interrupt)
            timer.daemon = True
            timer.start()

        wrapped_sql = f"SELECT * FROM ({clean_sql}) AS _user_query LIMIT {effective_limit + 1}"
        cursor = con.execute(wrapped_sql)
        col_names = [desc[0] for desc in (cursor.description or [])]
        raw_rows = cursor.fetchall()

        if timed_out:
            return _finalize(
                ToolResult(
                    status="error",
                    call_id=call_id,
                    tool="query_data",
                    params=params,
                    error=f"Truy vấn SQL vượt quá timeout {timeout_sec}s và đã bị ngắt.",
                    definitions=definitions,
                    caveats=caveats,
                ),
                ledger,
            )

        truncated = len(raw_rows) > effective_limit
        sliced_rows = raw_rows[:effective_limit]
        records = [
            {col: sanitize_json_value(val) for col, val in zip(col_names, row)}
            for row in sliced_rows
        ]
        if truncated:
            caveats.append(
                f"Kết quả truy vấn bị cắt ở giới hạn {effective_limit} dòng; hãy thêm bộ lọc hoặc GROUP BY nếu cần tổng hợp đầy đủ."
            )

        return _finalize(
            ToolResult(
                status="ok",
                call_id=call_id,
                tool="query_data",
                params={**params, "limit": effective_limit},
                data={
                    "columns": col_names,
                    "rows": records,
                },
                definitions=definitions,
                caveats=caveats,
                row_count=len(records),
                truncated=truncated,
            ),
            ledger,
        )
    except duckdb.InterruptException:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="query_data",
                params=params,
                error=f"Truy vấn SQL vượt quá timeout {timeout_sec}s và đã bị ngắt.",
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )
    except duckdb.Error as exc:
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="query_data",
                params=params,
                error=f"Lỗi thực thi SQL DuckDB: {exc}",
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )
    finally:
        if timer is not None:
            timer.cancel()
        if con is not None:
            con.close()


def get_schema(
    site_id: str,
    *,
    ledger: Optional[ToolLedger] = None,
    store_root: Optional[Union[Path, str]] = None,
    site_config_path: Optional[Union[Path, str]] = None,
) -> ToolResult:
    """Return store tables, columns, units, metric definitions, box_ids, devices, and coverage."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    params = {"site_id": site_id}
    metric_dict = load_metric_dictionary()
    coverage = get_coverage(site_id, store_root=store_root)

    box_ids: list[str] = []
    if coverage.has_box_daily:
        try:
            box_df = load_box_daily(site_id, store_root=store_root)
            box_ids = sorted(box_df["box_id"].dropna().astype(str).unique().tolist())
        except FileNotFoundError:
            box_ids = []

    registered_boxes: list[dict[str, Any]] = []
    cfg_path = (
        Path(site_config_path)
        if site_config_path is not None
        else (_DEFAULT_SITES_DIR / f"{site_id}.yaml")
    )
    if cfg_path.exists():
        cfg = load_site_config(cfg_path)
        for box in cfg.registry.boxes:
            registered_boxes.append(
                {
                    "box_id": box.box_id,
                    "display_name": box.display_name,
                    "source_type": box.source_type,
                    "group": box.group,
                }
            )

    def _build_cols(names: tuple[str, ...], meta: dict[str, tuple[str, str, str]]) -> list[dict[str, str]]:
        return [
            {
                "name": col,
                "sql_type": meta[col][0],
                "unit": meta[col][1],
                "description": meta[col][2],
            }
            for col in names
        ]

    conventions = metric_dict.get("conventions", {})
    definitions = [
        "rounding_mode: " + str(conventions.get("rounding_mode", "python_round_half_even")),
        "CTR (%) = SUM(clicks) / SUM(views) * 100",
        "CTP (%) = SUM(user_clicks) / SUM(user_views) * 100 (user-box-days)",
        "Exit View (%) = SUM(exit_view_rate * views) / SUM(views) * 100",
        "Click Depth = SUM(click_depth_avg * clicks WHERE clicks > 0) / SUM(clicks WHERE clicks > 0)",
    ]

    data = sanitize_json_value(
        {
            "site_id": site_id,
            "tables": {
                "box_daily": {
                    "grain": "(site_id, date, device, box_name_raw)",
                    "columns": _build_cols(BOX_DAILY_COLUMNS, _BOX_COLUMN_META),
                },
                "site_daily": {
                    "grain": "(site_id, date, device)",
                    "columns": _build_cols(SITE_DAILY_COLUMNS, _SITE_COLUMN_META),
                },
            },
            "box_ids": box_ids,
            "registered_boxes": registered_boxes,
            "devices": coverage.devices,
            "coverage": coverage.model_dump(mode="python"),
            "metric_formulas": metric_dict.get("formulas", {}),
        }
    )

    return _finalize(
        ToolResult(
            status="ok",
            call_id=call_id,
            tool="get_schema",
            params=params,
            data=data,
            definitions=definitions,
            caveats=get_standard_caveats(),
            row_count=len(BOX_DAILY_COLUMNS) + len(SITE_DAILY_COLUMNS),
            truncated=False,
        ),
        ledger,
    )
