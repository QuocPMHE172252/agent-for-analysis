"""Deterministic DuckDB-backed raw data transform engine with AST-to-SQL compiler.

No ``eval`` / ``exec`` / ``df.eval`` is used. Expressions in ``filters`` and
``computed_columns`` are compiled by a dedicated AST-to-SQL compiler that
whitelists actual table columns, scalar literals, basic operators, and a small
set of safe scalar SQL functions while wrapping divisions with ``NULLIF(..., 0)``.
"""

from __future__ import annotations

import ast
import hashlib
import io
import math
import re
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union

import duckdb
import pandas as pd

from report_agent.data.local_provider import (
    _BOX_REQUIRED_COLS,
    _WEB_REQUIRED_COLS,
    LocalDataProvider,
)
from report_agent.data.raw_inspector import (
    _SUPPORTED_SUFFIXES,
    _apply_header_row,
    _detect_csv_delimiter,
    _detect_csv_encoding,
    _to_json_scalar,
)
from report_agent.store.ingest import _validate_path_within_root
from report_agent.store.transform_schemas import RawTransformSpec, TableTransformSpec

_ALLOWED_WEB_TYPES = {"pc", "mob", "others"}
_ALLOWED_BOX_TYPES = {"pc", "mob"}
_WEB_GRAIN_COLS = ["Date", "Domain", "Type"]
_BOX_GRAIN_COLS = ["Date", "Domain", "Box Name", "Type"]
_RECONCILE_COLS = ["Total View", "Total Click", "Pageview", "Total User"]
_MAX_SAMPLE_ROWS = 5

_SAFE_SCALAR_FUNCS = {"coalesce", "lower", "trim", "abs", "round"}
_FORBIDDEN_SQL_KEYWORDS = {
    "select",
    "from",
    "join",
    "union",
    "with",
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "attach",
    "detach",
    "copy",
    "export",
    "import",
    "pragma",
    "set",
    "call",
    "read_csv",
    "read_csv_auto",
    "read_parquet",
    "read_json",
    "glob",
    "exec",
    "execute",
    "eval",
    "subquery",
}

_GLOB_CHARS = set("*?[")


# ---------------------------------------------------------------------------
# Report dataclasses
# ---------------------------------------------------------------------------


@dataclass
class TableTransformResult:
    """Validation, reconciliation, and preview summary for one transformed table."""

    table_kind: Literal["website", "box_rec"]
    ok: bool
    rows_in: int = 0
    rows_after_filter: int = 0
    rows_out: int = 0
    columns: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dropped_unknown_type_rows: int = 0
    dropped_unknown_types: list[str] = field(default_factory=list)
    reconciliation: dict[str, Any] = field(default_factory=dict)
    sample_rows: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TransformPreviewReport:
    """Dry-run report returned by ``preview_transform``."""

    site_id: str
    ok: bool
    website: Optional[TableTransformResult] = None
    box_rec: Optional[TableTransformResult] = None
    source_shas: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TransformExecutionResult:
    """Full execution result containing transformed DataFrames and audit report."""

    report: TransformPreviewReport
    website_df: Optional[pd.DataFrame] = None
    box_df: Optional[pd.DataFrame] = None
    source_shas: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# SQL quoting & AST-to-SQL expression compiler
# ---------------------------------------------------------------------------


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quote_literal(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _strip_single_quoted_strings(expr: str) -> str:
    """Replace single-quoted string literals with spaces for safe keyword scanning."""
    out: list[str] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "'":
            out.append(" ")
            i += 1
            while i < n:
                if expr[i] == "'":
                    if i + 1 < n and expr[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _check_forbidden_sql(expr: str) -> None:
    """Reject comments, semicolons, backticks, and forbidden SQL keywords outside strings."""
    if ";" in expr:
        raise ValueError(f"Biểu thức chứa dấu ';' bị cấm: {expr!r}")
    if "--" in expr or "/*" in expr or "*/" in expr:
        raise ValueError(f"Biểu thức chứa SQL comment bị cấm: {expr!r}")
    if "`" in expr:
        raise ValueError(f"Biểu thức chứa backtick bị cấm: {expr!r}")

    unquoted = _strip_single_quoted_strings(expr)
    # Remove double-quoted column identifiers when scanning keywords
    unquoted_no_ident = re.sub(r'"(?:""|[^"])*"', " ", unquoted)
    for match in re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", unquoted_no_ident):
        word = match.group(0).lower()
        if word in _FORBIDDEN_SQL_KEYWORDS:
            raise ValueError(
                f"Từ khóa SQL bị cấm '{match.group(0)}' trong biểu thức: {expr!r}"
            )


def _normalize_expr_for_ast(
    expr: str,
    available_cols: Sequence[str],
) -> tuple[str, dict[str, str]]:
    """Rewrite simple SQL filter/arithmetic syntax into Python AST-parseable form.

    Returns ``(normalized_expr, placeholder_to_col_name)``.
    """
    col_set = set(available_cols)
    placeholder_map: dict[str, str] = {}
    reverse_map: dict[str, str] = {}

    def _register_col(col_name: str) -> str:
        if col_name not in col_set:
            raise ValueError(
                f"Cột '{col_name}' không tồn tại trong bảng. "
                f"Các cột hợp lệ: {list(available_cols)}"
            )
        if col_name in reverse_map:
            return reverse_map[col_name]
        token = f"__ra_col_{len(placeholder_map)}__"
        placeholder_map[token] = col_name
        reverse_map[col_name] = token
        return token

    # Pre-sort multi-word / special column names longest-first for bare matching
    sorted_cols = sorted(available_cols, key=len, reverse=True)

    # First pass: split into string literals, quoted identifiers, and code segments
    parts: list[tuple[str, str]] = []
    i = 0
    n = len(expr)
    buf: list[str] = []

    def _flush_buf() -> None:
        if buf:
            parts.append(("code", "".join(buf)))
            buf.clear()

    while i < n:
        ch = expr[i]
        if ch == "'":
            _flush_buf()
            j = i + 1
            lit_chars: list[str] = []
            while j < n:
                if expr[j] == "'":
                    if j + 1 < n and expr[j + 1] == "'":
                        lit_chars.append("'")
                        j += 2
                        continue
                    j += 1
                    break
                lit_chars.append(expr[j])
                j += 1
            else:
                raise ValueError(f"Chuỗi SQL chưa đóng dấu nháy đơn trong: {expr!r}")
            parts.append(("str", "".join(lit_chars)))
            i = j
        elif ch == '"':
            _flush_buf()
            j = i + 1
            ident_chars: list[str] = []
            while j < n:
                if expr[j] == '"':
                    if j + 1 < n and expr[j + 1] == '"':
                        ident_chars.append('"')
                        j += 2
                        continue
                    j += 1
                    break
                ident_chars.append(expr[j])
                j += 1
            else:
                raise ValueError(f"Định danh cột chưa đóng dấu ngoặc kép trong: {expr!r}")
            parts.append(("ident", "".join(ident_chars)))
            i = j
        else:
            buf.append(ch)
            i += 1
    _flush_buf()

    out_chunks: list[str] = []
    for kind, text in parts:
        if kind == "str":
            out_chunks.append(repr(text))
        elif kind == "ident":
            out_chunks.append(_register_col(text))
        else:
            seg = text
            # Replace bare column names that contain spaces or non-identifier chars
            for col in sorted_cols:
                if not col.isidentifier():
                    # Match when not bounded by alphanumeric/underscore characters
                    pattern = re.compile(
                        r"(?<![\w])" + re.escape(col) + r"(?![\w])"
                    )
                    seg = pattern.sub(lambda _m, c=col: _register_col(c), seg)

            # Rewrite SQL comparison & boolean operators
            seg = seg.replace("<>", "!=")
            # Rewrite single '=' to '==' without affecting '==', '!=', '<=', '>='
            seg = re.sub(r"(?<![=!<>])=(?![=])", "==", seg)
            # Case-insensitive boolean/membership keywords
            seg = re.sub(r"\bNOT\s+IN\b", "not in", seg, flags=re.IGNORECASE)
            seg = re.sub(r"\bAND\b", "and", seg, flags=re.IGNORECASE)
            seg = re.sub(r"\bOR\b", "or", seg, flags=re.IGNORECASE)
            seg = re.sub(r"\bNOT\b", "not", seg, flags=re.IGNORECASE)
            seg = re.sub(r"\bIN\b", "in", seg, flags=re.IGNORECASE)
            out_chunks.append(seg)

    return "".join(out_chunks), placeholder_map


def compile_expr_to_sql(expr: str, available_cols: Sequence[str]) -> str:
    """Compile a safe filter or computed-column expression to DuckDB SQL.

    Uses a dedicated AST walker with strict whitelisting of column names, scalar
    literals, arithmetic/comparison/boolean operators, and safe scalar functions.
    Wraps every division ``a / b`` as ``((a) / NULLIF((b), 0))``.
    """
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("Biểu thức rỗng.")

    _check_forbidden_sql(expr)
    normalized, placeholder_map = _normalize_expr_for_ast(expr, available_cols)

    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Cú pháp biểu thức không hợp lệ {expr!r}: {exc}") from exc

    col_set = set(available_cols)

    def _compile(node: ast.AST) -> str:
        if isinstance(node, ast.Expression):
            return _compile(node.body)

        if isinstance(node, ast.Constant):
            val = node.value
            if val is None:
                return "NULL"
            if isinstance(val, bool):
                return "TRUE" if val else "FALSE"
            if isinstance(val, (int, float)):
                if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
                    raise ValueError(f"Hằng số không hợp lệ (NaN/Inf): {expr!r}")
                return repr(val)
            if isinstance(val, str):
                return _quote_literal(val)
            raise ValueError(f"Kiểu hằng số không được hỗ trợ: {type(val).__name__}")

        if isinstance(node, ast.Name):
            if node.id in placeholder_map:
                return _quote_ident(placeholder_map[node.id])
            if node.id in col_set:
                return _quote_ident(node.id)
            raise ValueError(
                f"Định danh không hợp lệ hoặc cột không tồn tại: '{node.id}' "
                f"(các cột hiện có: {list(available_cols)})"
            )

        if isinstance(node, ast.UnaryOp):
            operand = _compile(node.operand)
            if isinstance(node.op, ast.UAdd):
                return f"(+TRY_CAST({operand} AS DOUBLE))"
            if isinstance(node.op, ast.USub):
                return f"(-TRY_CAST({operand} AS DOUBLE))"
            if isinstance(node.op, ast.Not):
                return f"(NOT ({operand}))"
            raise ValueError(f"Toán tử đơn ngôi không được hỗ trợ: {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            left = f"TRY_CAST(({_compile(node.left)}) AS DOUBLE)"
            right = f"TRY_CAST(({_compile(node.right)}) AS DOUBLE)"
            if isinstance(node.op, ast.Add):
                return f"({left} + {right})"
            if isinstance(node.op, ast.Sub):
                return f"({left} - {right})"
            if isinstance(node.op, ast.Mult):
                return f"({left} * {right})"
            if isinstance(node.op, ast.Div):
                return f"({left} / NULLIF({right}, 0))"
            raise ValueError(f"Toán tử hai ngôi không được hỗ trợ: {type(node.op).__name__}")

        if isinstance(node, ast.BoolOp):
            op_sql = " AND " if isinstance(node.op, ast.And) else " OR "
            compiled_vals = [f"({_compile(v)})" for v in node.values]
            return "(" + op_sql.join(compiled_vals) + ")"

        if isinstance(node, ast.Compare):
            if not node.ops or len(node.ops) != len(node.comparators):
                raise ValueError(f"Phép so sánh không hợp lệ: {expr!r}")
            clauses: list[str] = []
            left_sql = _compile(node.left)
            for op, comp in zip(node.ops, node.comparators):
                if isinstance(op, (ast.In, ast.NotIn)):
                    if not isinstance(comp, (ast.Tuple, ast.List)) or not comp.elts:
                        raise ValueError(
                            f"Toán tử IN/NOT IN chỉ chấp nhận danh sách giá trị tĩnh: {expr!r}"
                        )
                    items = ", ".join(_compile(elt) for elt in comp.elts)
                    kw = "IN" if isinstance(op, ast.In) else "NOT IN"
                    clauses.append(f"({left_sql} {kw} ({items}))")
                    left_sql = f"({items})"
                else:
                    right_sql = _compile(comp)
                    op_map = {
                        ast.Eq: "=",
                        ast.NotEq: "!=",
                        ast.Lt: "<",
                        ast.LtE: "<=",
                        ast.Gt: ">",
                        ast.GtE: ">=",
                    }
                    sql_op = op_map.get(type(op))
                    if sql_op is None:
                        raise ValueError(
                            f"Toán tử so sánh không được hỗ trợ: {type(op).__name__}"
                        )
                    clauses.append(f"(({left_sql}) {sql_op} ({right_sql}))")
                    left_sql = right_sql
            return clauses[0] if len(clauses) == 1 else "(" + " AND ".join(clauses) + ")"

        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise ValueError(f"Chỉ cho phép gọi hàm scalar đơn giản: {expr!r}")
            fn_name = node.func.id.lower()
            if fn_name not in _SAFE_SCALAR_FUNCS:
                raise ValueError(
                    f"Hàm '{node.func.id}' không nằm trong whitelist "
                    f"{sorted(_SAFE_SCALAR_FUNCS)}."
                )
            if node.keywords:
                raise ValueError(f"Không hỗ trợ keyword args trong hàm SQL: {expr!r}")
            args_sql = ", ".join(_compile(arg) for arg in node.args)
            return f"{fn_name.upper()}({args_sql})"

        raise ValueError(f"Cú pháp AST không được phép: {type(node).__name__} trong {expr!r}")

    return _compile(tree)


# ---------------------------------------------------------------------------
# File loading & SHA-256 hashing
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_source_files(allowed_root: Path, patterns: Sequence[str]) -> list[Path]:
    resolved: list[Path] = []
    seen: set[Path] = set()
    for raw_pat in patterns:
        pat = str(raw_pat).strip()
        if not pat:
            raise ValueError("Đường dẫn/glob trong source.files bị rỗng.")
        has_glob = any(ch in pat for ch in _GLOB_CHARS)
        if has_glob:
            # Disallow absolute globs or parent traversal before expanding
            if Path(pat).is_absolute() or ".." in Path(pat).parts:
                raise ValueError(
                    f"Glob pattern không hợp lệ hoặc nằm ngoài data_root: '{pat}'"
                )
            matches = sorted(p for p in allowed_root.glob(pat) if p.is_file())
            if not matches:
                raise FileNotFoundError(
                    f"Không tìm thấy file nào khớp pattern '{pat}' trong '{allowed_root}'."
                )
            for match in matches:
                checked = _validate_path_within_root(match, allowed_root, label="source file")
                if checked.suffix.lower() not in _SUPPORTED_SUFFIXES:
                    continue
                if checked not in seen:
                    seen.add(checked)
                    resolved.append(checked)
        else:
            candidate = Path(pat)
            if not candidate.is_absolute():
                candidate = allowed_root / candidate
            checked = _validate_path_within_root(candidate, allowed_root, label="source file")
            if not checked.is_file():
                raise FileNotFoundError(f"Không tìm thấy file nguồn: '{pat}'.")
            if checked.suffix.lower() not in _SUPPORTED_SUFFIXES:
                raise ValueError(
                    f"Định dạng file chưa hỗ trợ '{checked.name}' "
                    f"(chỉ nhận {sorted(_SUPPORTED_SUFFIXES)})."
                )
            if checked not in seen:
                seen.add(checked)
                resolved.append(checked)
    return resolved


def _read_single_source_file(
    path: Path,
    *,
    sheet_name: Optional[Union[str, int]],
    header_row: int,
    skip_footer: int,
    delimiter: Optional[str],
) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        LocalDataProvider._check_xlsx_1904(path)
        sheet_arg: Union[str, int] = 0 if sheet_name is None else sheet_name
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            raw_df = pd.read_excel(
                path,
                sheet_name=sheet_arg,
                header=None,
                engine="openpyxl",
            )
    elif suffix == ".csv":
        _, text = _detect_csv_encoding(path)
        sep = delimiter if delimiter is not None else _detect_csv_delimiter(text)
        raw_df = pd.read_csv(
            io.StringIO(text),
            sep=sep,
            header=None,
            dtype=None,
            keep_default_na=True,
        )
    else:
        raise ValueError(f"Định dạng không hỗ trợ: {path.suffix}")

    df = _apply_header_row(raw_df, header_row)
    if skip_footer > 0 and not df.empty:
        df = df.iloc[: max(0, len(df) - skip_footer)].reset_index(drop=True)
    return df


# ---------------------------------------------------------------------------
# DuckDB execution & helpers
# ---------------------------------------------------------------------------


def _new_locked_duckdb() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    conn.execute("SET enable_external_access = false;")
    conn.execute("SET lock_configuration = true;")
    return conn


def _parse_date_series(series: pd.Series, date_format: Optional[str]) -> tuple[pd.Series, int]:
    """Parse dates to ISO YYYY-MM-DD strings. Returns ``(parsed_series, bad_count)``."""
    parsed_vals: list[Optional[str]] = []
    bad_count = 0

    for val in series.tolist():
        if val is None or (isinstance(val, float) and math.isnan(val)):
            parsed_vals.append(None)
            bad_count += 1
            continue
        if isinstance(val, str) and not val.strip():
            parsed_vals.append(None)
            bad_count += 1
            continue

        if date_format:
            try:
                dt = pd.to_datetime(str(val).strip(), format=date_format)
                parsed_vals.append(dt.date().isoformat())
            except Exception:
                try:
                    parsed_vals.append(LocalDataProvider._parse_single_date(val).isoformat())
                except Exception:
                    parsed_vals.append(None)
                    bad_count += 1
        else:
            try:
                parsed_vals.append(LocalDataProvider._parse_single_date(val).isoformat())
            except Exception:
                parsed_vals.append(None)
                bad_count += 1

    return pd.Series(parsed_vals, index=series.index, dtype="object"), bad_count


def _build_reconciliation(
    *,
    rows_in: int,
    rows_after_filter: int,
    rows_out: int,
    pre_totals: dict[str, Optional[float]],
    post_df: pd.DataFrame,
    overwritten_by_computed: set[str],
    errors: list[str],
) -> dict[str, Any]:
    dropped_rows = max(0, rows_in - rows_out)
    dropped_pct = round((dropped_rows / rows_in * 100.0), 2) if rows_in > 0 else 0.0

    metric_checks: dict[str, dict[str, Any]] = {}
    reconciliation_ok = True
    reasons: list[str] = []

    for col in _RECONCILE_COLS:
        if col not in pre_totals or pre_totals[col] is None:
            continue
        pre_val = float(pre_totals[col])
        if col not in post_df.columns:
            metric_checks[col] = {
                "pre_total": pre_val,
                "post_total": None,
                "diff": None,
                "ok": False,
                "note": "Cột bị mất sau transform",
            }
            reconciliation_ok = False
            reasons.append(f"Cột đối soát '{col}' bị mất sau transform.")
            continue

        post_series = pd.to_numeric(post_df[col], errors="coerce").dropna()
        post_val = float(post_series.sum()) if not post_series.empty else 0.0
        diff = post_val - pre_val
        tol = max(1e-4, abs(pre_val) * 1e-6)
        ok = abs(diff) <= tol
        note = "OK"
        if not ok:
            if col in overwritten_by_computed:
                note = "Đã ghi đè bằng computed_columns"
                ok = True
            else:
                note = f"Lệch {diff:+.6f}"
                reconciliation_ok = False
                reasons.append(f"Tổng '{col}' lệch trước/sau transform: {pre_val} -> {post_val}.")

        metric_checks[col] = {
            "pre_total": pre_val,
            "post_total": post_val,
            "diff": round(diff, 6),
            "ok": ok,
            "note": note,
        }

    if errors:
        reconciliation_ok = False

    return {
        "rows_in": rows_in,
        "rows_after_filter": rows_after_filter,
        "rows_out": rows_out,
        "dropped_rows": dropped_rows,
        "dropped_pct": dropped_pct,
        "metric_checks": metric_checks,
        "reconciliation_ok": reconciliation_ok,
        "reasons": reasons,
    }


def _transform_single_table(
    table_kind: Literal["website", "box_rec"],
    tspec: TableTransformSpec,
    allowed_root: Path,
    site_cfg: Optional[Any],
) -> tuple[Optional[pd.DataFrame], TableTransformResult, dict[str, str]]:
    result = TableTransformResult(table_kind=table_kind, ok=False)
    source_shas: dict[str, str] = {}

    # 1. Resolve & load raw files
    files = _resolve_source_files(allowed_root, tspec.source.files)
    if not files:
        result.errors.append(f"[{table_kind}] Không có file nguồn nào được tìm thấy.")
        return None, result, source_shas

    frames: list[pd.DataFrame] = []
    for path in files:
        rel = path.relative_to(allowed_root).as_posix()
        source_shas[rel] = _sha256_file(path)
        frames.append(
            _read_single_source_file(
                path,
                sheet_name=tspec.source.sheet_name,
                header_row=tspec.source.header_row,
                skip_footer=tspec.source.skip_footer,
                delimiter=tspec.source.delimiter,
            )
        )

    raw_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    result.rows_in = int(len(raw_df))

    if raw_df.empty:
        result.errors.append(f"[{table_kind}] Bảng dữ liệu thô rỗng.")
        result.reconciliation = _build_reconciliation(
            rows_in=0,
            rows_after_filter=0,
            rows_out=0,
            pre_totals={},
            post_df=pd.DataFrame(),
            overwritten_by_computed=set(),
            errors=result.errors,
        )
        return None, result, source_shas

    conn = _new_locked_duckdb()
    try:
        conn.register("stage_0", raw_df)
        current_table = "stage_0"
        current_cols = list(raw_df.columns)

        # 2. Filters
        if tspec.filters:
            where_parts = [
                f"({compile_expr_to_sql(flt, current_cols)})" for flt in tspec.filters
            ]
            where_sql = " AND ".join(where_parts)
            conn.execute(
                f"CREATE TABLE stage_filtered AS SELECT * FROM {current_table} WHERE {where_sql}"
            )
            current_table = "stage_filtered"

        after_filter_df = conn.execute(f"SELECT * FROM {current_table}").df()
        result.rows_after_filter = int(len(after_filter_df))

        # Capture pre-transform numeric totals (after filter) using column_map
        pre_totals: dict[str, Optional[float]] = {}
        reverse_col_map: dict[str, str] = {}
        for orig_col, std_col in tspec.column_map.items():
            reverse_col_map[std_col] = orig_col
        for std_col in _RECONCILE_COLS:
            src_col = reverse_col_map.get(std_col, std_col)
            if src_col in after_filter_df.columns:
                num_s = pd.to_numeric(after_filter_df[src_col], errors="coerce").dropna()
                pre_totals[std_col] = float(num_s.sum()) if not num_s.empty else 0.0

        # 3. Column map (orig_col -> std_col)
        if tspec.column_map:
            missing_src_cols = [c for c in tspec.column_map if c not in current_cols]
            if missing_src_cols:
                result.errors.append(
                    f"[{table_kind}] Các cột gốc trong column_map không tồn tại: {missing_src_cols}"
                )
            select_exprs: list[str] = []
            mapped_targets: set[str] = set()
            for col in current_cols:
                if col in tspec.column_map:
                    target = tspec.column_map[col]
                    if target in mapped_targets:
                        result.errors.append(
                            f"[{table_kind}] column_map bị trùng cột đích '{target}'."
                        )
                        continue
                    mapped_targets.add(target)
                    select_exprs.append(f"{_quote_ident(col)} AS {_quote_ident(target)}")
                else:
                    if col in tspec.column_map.values():
                        # Original column would collide with renamed target column; skip old copy
                        continue
                    select_exprs.append(_quote_ident(col))
            conn.execute(
                f"CREATE TABLE stage_mapped AS SELECT {', '.join(select_exprs)} FROM {current_table}"
            )
            current_table = "stage_mapped"
            current_cols = [
                r[0] for r in conn.execute(f"DESCRIBE {current_table}").fetchall()
            ]

        # 4. Value maps
        if tspec.value_maps:
            select_exprs = []
            for col in current_cols:
                if col in tspec.value_maps and tspec.value_maps[col]:
                    vmap = tspec.value_maps[col]
                    qcol = _quote_ident(col)
                    when_clauses: list[str] = []
                    for raw_val, mapped_val in vmap.items():
                        if tspec.case_insensitive:
                            when_clauses.append(
                                f"WHEN LOWER(TRIM(CAST({qcol} AS VARCHAR))) = "
                                f"{_quote_literal(str(raw_val).strip().lower())} "
                                f"THEN {_quote_literal(str(mapped_val))}"
                            )
                        else:
                            when_clauses.append(
                                f"WHEN CAST({qcol} AS VARCHAR) = {_quote_literal(str(raw_val))} "
                                f"THEN {_quote_literal(str(mapped_val))}"
                            )
                    case_sql = f"CASE {' '.join(when_clauses)} ELSE CAST({qcol} AS VARCHAR) END AS {qcol}"
                    select_exprs.append(case_sql)
                else:
                    select_exprs.append(_quote_ident(col))
            conn.execute(
                f"CREATE TABLE stage_vmap AS SELECT {', '.join(select_exprs)} FROM {current_table}"
            )
            current_table = "stage_vmap"

        # 5. Computed columns (sequentially, AST-to-SQL compiled)
        overwritten_by_computed: set[str] = set()
        for idx, rule in enumerate(tspec.computed_columns):
            compiled_sql = compile_expr_to_sql(rule.expr, current_cols)
            qtarget = _quote_ident(rule.target_col)
            if rule.target_col in current_cols:
                overwritten_by_computed.add(rule.target_col)
                select_exprs = [
                    f"({compiled_sql}) AS {qtarget}" if c == rule.target_col else _quote_ident(c)
                    for c in current_cols
                ]
            else:
                select_exprs = [_quote_ident(c) for c in current_cols] + [
                    f"({compiled_sql}) AS {qtarget}"
                ]
                current_cols.append(rule.target_col)
            next_table = f"stage_comp_{idx}"
            conn.execute(
                f"CREATE TABLE {next_table} AS SELECT {', '.join(select_exprs)} FROM {current_table}"
            )
            current_table = next_table

        # 6. Static defaults
        if tspec.defaults:
            select_exprs = []
            for col in current_cols:
                if col in tspec.defaults:
                    val = tspec.defaults[col]
                    lit = _default_val_to_sql(val)
                    qcol = _quote_ident(col)
                    select_exprs.append(f"COALESCE({qcol}, {lit}) AS {qcol}")
                else:
                    select_exprs.append(_quote_ident(col))
            for col, val in tspec.defaults.items():
                if col not in current_cols:
                    lit = _default_val_to_sql(val)
                    select_exprs.append(f"{lit} AS {_quote_ident(col)}")
                    current_cols.append(col)
            conn.execute(
                f"CREATE TABLE stage_defaults AS SELECT {', '.join(select_exprs)} FROM {current_table}"
            )
            current_table = "stage_defaults"

        out_df = conn.execute(f"SELECT * FROM {current_table}").df()

        # 7. Parse Date column
        if "Date" in out_df.columns and not out_df.empty:
            parsed_dates, bad_dates = _parse_date_series(out_df["Date"], tspec.date_format)
            out_df["Date"] = parsed_dates
            if bad_dates > 0:
                result.errors.append(
                    f"[{table_kind}] Có {bad_dates} dòng không parse được cột 'Date'."
                )

        # 8. Aggregate (if enabled)
        grain_cols = _WEB_GRAIN_COLS if table_kind == "website" else _BOX_GRAIN_COLS
        if tspec.aggregate and tspec.aggregate.enabled and not out_df.empty:
            missing_grain = [c for c in grain_cols if c not in out_df.columns]
            if missing_grain:
                result.errors.append(
                    f"[{table_kind}] Không thể aggregate do thiếu cột khóa: {missing_grain}"
                )
            else:
                conn.register("stage_pre_agg", out_df)
                agg_selects = [_quote_ident(c) for c in grain_cols]
                used_cols = set(grain_cols)

                for scol in tspec.aggregate.sum_cols:
                    if scol in out_df.columns and scol not in used_cols:
                        q = _quote_ident(scol)
                        agg_selects.append(f"SUM(TRY_CAST({q} AS DOUBLE)) AS {q}")
                        used_cols.add(scol)

                for wcol, weight_col in tspec.aggregate.weighted_avg_cols.items():
                    if wcol in out_df.columns and weight_col in out_df.columns and wcol not in used_cols:
                        qw = _quote_ident(wcol)
                        qwt = _quote_ident(weight_col)
                        agg_selects.append(
                            f"(SUM(TRY_CAST({qw} AS DOUBLE) * TRY_CAST({qwt} AS DOUBLE)) "
                            f"/ NULLIF(SUM(TRY_CAST({qwt} AS DOUBLE)), 0)) AS {qw}"
                        )
                        used_cols.add(wcol)

                # Sum any remaining required numeric columns not explicitly listed
                req_cols = _WEB_REQUIRED_COLS if table_kind == "website" else _BOX_REQUIRED_COLS
                for rcol in req_cols:
                    if rcol in out_df.columns and rcol not in used_cols:
                        q = _quote_ident(rcol)
                        agg_selects.append(f"SUM(TRY_CAST({q} AS DOUBLE)) AS {q}")
                        used_cols.add(rcol)

                group_by_sql = ", ".join(_quote_ident(c) for c in grain_cols)
                out_df = conn.execute(
                    f"SELECT {', '.join(agg_selects)} FROM stage_pre_agg GROUP BY {group_by_sql}"
                ).df()
    finally:
        conn.close()

    # 9. Post-condition checks
    required_cols = _WEB_REQUIRED_COLS if table_kind == "website" else _BOX_REQUIRED_COLS
    allowed_types = _ALLOWED_WEB_TYPES if table_kind == "website" else _ALLOWED_BOX_TYPES

    if out_df.empty:
        result.errors.append(f"[{table_kind}] Bảng sau transform bị rỗng (0 dòng).")

    missing_req = [c for c in required_cols if c not in out_df.columns]
    if missing_req:
        result.errors.append(
            f"[{table_kind}] Thiếu cột chuẩn bắt buộc sau transform: {missing_req}"
        )

    if "Type" in out_df.columns and not out_df.empty:
        type_series = out_df["Type"].astype(str).str.strip()
        unknown_mask = ~type_series.isin(allowed_types)
        dropped_count = int(unknown_mask.sum())
        if dropped_count > 0:
            dropped_vals = sorted(set(type_series[unknown_mask].tolist()))
            result.dropped_unknown_type_rows = dropped_count
            result.dropped_unknown_types = dropped_vals
            result.errors.append(
                f"[{table_kind}] Có {dropped_count} dòng mang giá trị 'Type' không hợp lệ "
                f"(chỉ cho phép {sorted(allowed_types)}): {dropped_vals}"
            )
            out_df = out_df.loc[~unknown_mask].reset_index(drop=True)
            if out_df.empty:
                result.errors.append(
                    f"[{table_kind}] Bảng rỗng sau khi loại bỏ các dòng 'Type' không hợp lệ."
                )

    if "Exit View Rate" in out_df.columns and not out_df.empty:
        evr = pd.to_numeric(out_df["Exit View Rate"], errors="coerce").dropna()
        if not evr.empty:
            if float(evr.max()) > 1.0:
                result.errors.append(
                    f"[{table_kind}] 'Exit View Rate' vượt quá 1.0 (max={float(evr.max()):.4f}). "
                    "Hãy chia cho 100.0 qua computed_columns."
                )
            if float(evr.min()) < 0.0:
                result.errors.append(
                    f"[{table_kind}] 'Exit View Rate' âm (min={float(evr.min()):.4f})."
                )

    # Duplicate primary key check
    present_grain = [c for c in grain_cols if c in out_df.columns]
    if len(present_grain) == len(grain_cols) and not out_df.empty:
        dup_mask = out_df.duplicated(subset=grain_cols, keep=False)
        dup_count = int(dup_mask.sum())
        if dup_count > 0:
            result.errors.append(
                f"[{table_kind}] Trùng khóa chính {tuple(grain_cols)}: {dup_count} dòng."
            )

    # Cross-check Domain against site_cfg.metadata.domain_values if provided
    if (
        site_cfg is not None
        and "Domain" in out_df.columns
        and not out_df.empty
    ):
        domain_values = getattr(getattr(site_cfg, "metadata", None), "domain_values", None) or []
        if domain_values:
            allowed_domains = {str(d).strip().lower() for d in domain_values}
            actual_domains = {
                str(d).strip().lower()
                for d in out_df["Domain"].dropna().unique().tolist()
                if str(d).strip()
            }
            if not (actual_domains & allowed_domains):
                result.errors.append(
                    f"[{table_kind}] Không có giá trị Domain nào khớp site_cfg.metadata.domain_values "
                    f"({sorted(allowed_domains)}); thực tế: {sorted(actual_domains)}"
                )
            elif actual_domains - allowed_domains:
                result.warnings.append(
                    f"[{table_kind}] Có Domain ngoài site_cfg.metadata.domain_values: "
                    f"{sorted(actual_domains - allowed_domains)}"
                )

    # 10. Reconciliation
    result.rows_out = int(len(out_df))
    result.columns = [str(c) for c in out_df.columns]
    result.reconciliation = _build_reconciliation(
        rows_in=result.rows_in,
        rows_after_filter=result.rows_after_filter,
        rows_out=result.rows_out,
        pre_totals=pre_totals,
        post_df=out_df,
        overwritten_by_computed=overwritten_by_computed,
        errors=result.errors,
    )

    sample_rows: list[dict[str, Any]] = []
    for record in out_df.head(_MAX_SAMPLE_ROWS).to_dict(orient="records"):
        sample_rows.append({str(k): _to_json_scalar(v) for k, v in record.items()})
    result.sample_rows = sample_rows
    result.ok = len(result.errors) == 0 and bool(result.reconciliation.get("reconciliation_ok", False))
    return out_df, result, source_shas


def _default_val_to_sql(val: Any) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            raise ValueError("Giá trị default không hợp lệ (NaN/Inf).")
        return repr(val)
    if isinstance(val, str):
        return _quote_literal(val)
    raise ValueError(f"Giá trị default phải là scalar tĩnh, không hỗ trợ {type(val).__name__}.")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def execute_transform(
    spec: RawTransformSpec,
    data_root: Union[Path, str],
    site_cfg: Optional[Any] = None,
) -> TransformExecutionResult:
    """Execute a ``RawTransformSpec`` deterministically and return DataFrames + report."""
    allowed_root = Path(data_root).expanduser().resolve()
    report = TransformPreviewReport(site_id=spec.site_id, ok=False)
    all_shas: dict[str, str] = {}
    web_df: Optional[pd.DataFrame] = None
    box_df: Optional[pd.DataFrame] = None

    if spec.website is None and spec.box_rec is None:
        report.errors.append("RawTransformSpec không có cấu hình website hay box_rec.")
        return TransformExecutionResult(report=report, source_shas=all_shas)

    if spec.website is not None:
        web_df, web_res, web_shas = _transform_single_table(
            "website", spec.website, allowed_root, site_cfg
        )
        report.website = web_res
        report.errors.extend(web_res.errors)
        report.warnings.extend(web_res.warnings)
        all_shas.update(web_shas)

    if spec.box_rec is not None:
        box_df, box_res, box_shas = _transform_single_table(
            "box_rec", spec.box_rec, allowed_root, site_cfg
        )
        report.box_rec = box_res
        report.errors.extend(box_res.errors)
        report.warnings.extend(box_res.warnings)
        all_shas.update(box_shas)

    report.source_shas = dict(sorted(all_shas.items()))
    table_results = [r for r in (report.website, report.box_rec) if r is not None]
    report.ok = bool(table_results) and all(r.ok for r in table_results)

    return TransformExecutionResult(
        report=report,
        website_df=web_df,
        box_df=box_df,
        source_shas=report.source_shas,
    )


def preview_transform(
    spec: RawTransformSpec,
    data_root: Union[Path, str],
    site_cfg: Optional[Any] = None,
) -> TransformPreviewReport:
    """Dry-run ``RawTransformSpec`` and return up to 5 sample rows, checks, and reconciliation."""
    return execute_transform(spec, data_root=data_root, site_cfg=site_cfg).report
