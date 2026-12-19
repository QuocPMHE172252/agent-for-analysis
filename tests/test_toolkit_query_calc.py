"""Unit tests for Pivot A Phase 2-Lite (1/2): envelope, ledger, sql_guard, query_data, get_schema, calc."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from report_agent.store import load_box_daily
from report_agent.toolkit import (
    CalcError,
    SqlGuardError,
    ToolLedger,
    calc,
    get_schema,
    query_data,
    safe_eval_expr,
    validate_sql,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_STORE_ROOT = ROOT / "data" / "store"


# ---------------------------------------------------------------------------
# 1. sql_guard tests (>= 15 malicious + valid queries)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM box_daily LIMIT 10",
        "SELECT device, SUM(clicks) AS c FROM box_daily GROUP BY device;",
        """
        WITH pc_btv AS (
            SELECT date, views, clicks
            FROM box_daily
            WHERE device = 'pc' AND box_id = 'related_btv'
        )
        SELECT ISODOW(date) AS dow, SUM(clicks) / SUM(views) * 100.0 AS ctr_pct
        FROM pc_btv
        GROUP BY dow
        ORDER BY dow
        """,
        "-- benign header comment\nSELECT date, pageviews FROM site_daily WHERE device = 'mob' /* inline ok */",
        "SELECT box_name_raw FROM box_daily WHERE box_name_raw = 'drop_table_test_read_csv'",
        "SELECT * FROM box_daily WHERE 1=1; -- trailing comment ok",
    ],
)
def test_sql_guard_allows_valid_queries(sql: str):
    cleaned = validate_sql(sql)
    assert isinstance(cleaned, str)
    assert len(cleaned) > 0
    assert ";" not in cleaned


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE box_daily",
        "DELETE FROM box_daily WHERE device = 'pc'",
        "UPDATE box_daily SET clicks = 0",
        "INSERT INTO box_daily VALUES ('x')",
        "CREATE TABLE evil AS SELECT 1",
        "ALTER TABLE box_daily ADD COLUMN x INT",
        "COPY box_daily TO 'C:/temp/leak.csv'",
        "ATTACH 'C:/temp/evil.db' AS evil",
        "INSTALL httpfs",
        "LOAD httpfs",
        "PRAGMA table_info('box_daily')",
        "EXPORT DATABASE 'C:/temp/out'",
        "CALL pragma_version()",
        "SELECT * FROM read_csv('C:/Windows/win.ini')",
        "SELECT * FROM read_parquet('C:/data/secret.parquet')",
        "SELECT * FROM read_json('C:/data/secret.json')",
        "SELECT * FROM glob('C:/*')",
        "SELECT * FROM 'C:/secret.csv'",
        "SELECT 1; DROP TABLE box_daily",
        "SELECT 1; SELECT 2",
        "/* bypass */ DROP TABLE box_daily",
        "SELECT * FROM read_csv/*comment*/('C:/a.csv')",
        "DR/**/OP TABLE box_daily",
        "SELECT 1; /* hide */ DELETE FROM box_daily",
        "SELECT * FROM box_daily; -- comment\nDROP TABLE box_daily",
        "SELECT * FROM duckdb_settings()",
        "SELECT getenv('GEMINI_API_KEY')",
        "SELECT 1;;",
        "   ",
        "SELECT 1 /* unclosed comment",
    ],
)
def test_sql_guard_blocks_malicious_queries(sql: str):
    with pytest.raises(SqlGuardError):
        validate_sql(sql)


# ---------------------------------------------------------------------------
# 2. query_data real ad-hoc SQL + ToolLedger persistence
# ---------------------------------------------------------------------------


def test_query_data_adhoc_ctr_by_weekday_related_btv_pc_and_ledger(tmp_path: Path):
    ledger = ToolLedger(session_id="test-adhoc-ctr")

    sql = """
    SELECT
        ISODOW(date) AS isodow,
        SUM(views) AS views,
        SUM(clicks) AS clicks,
        SUM(clicks) / SUM(views) * 100.0 AS ctr_pct
    FROM box_daily
    WHERE device = 'pc' AND box_id = 'related_btv'
    GROUP BY isodow
    ORDER BY isodow
    """
    res = query_data("thanhnien", sql, ledger=ledger, store_root=GOLDEN_STORE_ROOT)
    assert res.status == "ok"
    assert res.call_id == "c-0001"
    assert res.row_count == 7
    assert res.truncated is False
    assert any("user-box-days" in c for c in res.caveats)
    assert any("Total View" in c for c in res.caveats)
    assert any("Total Click" in c for c in res.caveats)
    assert any("50 click/ngày" in c for c in res.caveats)

    # Cross-check against pandas directly on golden box_daily.csv
    box_df = load_box_daily("thanhnien", devices=["pc"], box_ids=["related_btv"], store_root=GOLDEN_STORE_ROOT)
    box_df["isodow"] = box_df["date"].map(lambda d: date.fromisoformat(str(d)).isoweekday())
    ref = box_df.groupby("isodow", as_index=False)[["views", "clicks"]].sum().sort_values("isodow")
    ref["ctr_pct"] = ref["clicks"] / ref["views"] * 100.0

    rows = res.data["rows"]
    assert len(rows) == 7
    for got, (_, exp) in zip(rows, ref.iterrows()):
        assert got["isodow"] == int(exp["isodow"])
        assert got["views"] == pytest.approx(float(exp["views"]), abs=1e-9)
        assert got["clicks"] == pytest.approx(float(exp["clicks"]), abs=1e-9)
        assert got["ctr_pct"] == pytest.approx(float(exp["ctr_pct"]), abs=1e-9)

        # Every number must appear in ToolLedger (raw + formatted variants)
        assert ledger.contains_value(float(got["views"]))
        assert ledger.contains_value(float(got["clicks"]))
        assert ledger.contains_value(float(got["ctr_pct"]))
        assert ledger.contains_token(f"{got['ctr_pct']:.2f}%")
        assert ledger.contains_token(f"{got['ctr_pct']:.2f}".replace(".", ",") + "%")

    # Save & reload tool_ledger.json cleanly (strict JSON, no NaN)
    ledger_path = tmp_path / "tool_ledger.json"
    ledger.save(ledger_path)
    raw_json = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert raw_json["session_id"] == "test-adhoc-ctr"
    assert raw_json["entry_count"] == 1
    assert raw_json["number_count"] > 0

    reloaded = ToolLedger.load(ledger_path)
    assert reloaded.session_id == "test-adhoc-ctr"
    assert len(reloaded.entries) == 1
    assert reloaded.contains_value(float(rows[0]["ctr_pct"]))


def test_query_data_limit_truncation_errors_and_timeout():
    ledger = ToolLedger()

    # Limit & truncation
    r_lim = query_data(
        "thanhnien",
        "SELECT date, device, box_id, views FROM box_daily",
        limit=5,
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r_lim.status == "ok"
    assert r_lim.row_count == 5
    assert r_lim.truncated is True

    # Malicious SQL handled cleanly as status="error"
    r_guard = query_data(
        "thanhnien",
        "SELECT * FROM read_csv('C:/Windows/win.ini')",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r_guard.status == "error"
    assert r_guard.error is not None
    assert "sql_guard" in r_guard.error

    # DuckDB syntax/binder error returned clearly for LLM self-repair
    r_bad = query_data(
        "thanhnien",
        "SELECT non_existent_col FROM box_daily",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r_bad.status == "error"
    assert r_bad.error is not None
    assert "DuckDB" in r_bad.error

    # Timeout guard interrupts heavy cross-join query
    r_timeout = query_data(
        "thanhnien",
        "SELECT COUNT(*) AS cnt FROM range(50000) a CROSS JOIN range(50000) b",
        timeout_sec=0.05,
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r_timeout.status == "error"
    assert r_timeout.error is not None
    assert "timeout" in r_timeout.error.lower()


def test_get_schema_returns_tables_boxes_coverage_and_caveats():
    ledger = ToolLedger()
    res = get_schema("thanhnien", ledger=ledger, store_root=GOLDEN_STORE_ROOT)
    assert res.status == "ok"
    assert res.tool == "get_schema"
    assert res.call_id == "c-0001"

    data = res.data
    assert data["site_id"] == "thanhnien"
    assert "box_daily" in data["tables"]
    assert "site_daily" in data["tables"]
    assert "unmapped" in data["box_ids"]
    assert "related_btv" in data["box_ids"]
    assert "foryou1" in data["box_ids"]
    assert len(data["registered_boxes"]) == 9
    assert data["devices"] == ["mob", "others", "pc"]
    assert data["coverage"]["box_min_date"] == "2026-11-02"
    assert data["coverage"]["box_max_date"] == "2026-11-15"
    assert data["coverage"]["box_days"] == 14
    assert "traffic_baseline" in data["metric_formulas"]
    assert any("user-box-days" in c for c in res.caveats)
    assert any("Total View" in c for c in res.caveats)
    assert any("Total Click" in c for c in res.caveats)
    assert any("50 click/ngày" in c for c in res.caveats)


# ---------------------------------------------------------------------------
# 3. Safe AST calc tests
# ---------------------------------------------------------------------------


def test_calc_valid_expressions_and_ledger_recording():
    ledger = ToolLedger()

    r1 = calc("round((27099.57 - 28705.71) / 7, 2)", inputs=["c-0001"], ledger=ledger)
    assert r1.status == "ok"
    assert r1.call_id == "c-0001"
    assert r1.data["result"] == pytest.approx(-229.45, abs=1e-9)
    assert r1.data["inputs"] == ["c-0001"]
    assert ledger.contains_value(-229.45)
    assert ledger.contains_token("-229.45")
    assert ledger.contains_token("229,45")
    assert ledger.contains_token("229.45%")

    r2 = calc("abs(-12.5) * (2 + 3) / 5", ledger=ledger)
    assert r2.status == "ok"
    assert r2.data["result"] == pytest.approx(12.5, abs=1e-9)
    assert ledger.contains_value(12.5)

    r3 = calc("-(10 - 3) + round(1.236, 2)", ledger=ledger)
    assert r3.status == "ok"
    assert r3.data["result"] == pytest.approx(-5.76, abs=1e-9)


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('dir')",
        "(1).__class__.__bases__",
        "eval('1+1')",
        "exec('x=1')",
        "open('C:/Windows/win.ini')",
        "pow(2, 10)",
        "2 ** 10",
        "10 % 3",
        "10 // 3",
        "len([1, 2])",
        "unknown_var + 1",
        "'hello'",
        "True + 1",
        "1 / 0",
        "round(1.234, 2.5)",
        "round(1.234, ndigits=2)",
    ],
)
def test_calc_rejects_unsafe_expressions(expr: str):
    with pytest.raises(CalcError):
        safe_eval_expr(expr)

    res = calc(expr)
    assert res.status == "error"
    assert res.error is not None
