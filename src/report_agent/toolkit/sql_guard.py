"""SQL safety guard enforcing single read-only SELECT/WITH queries for DuckDB."""

from __future__ import annotations

from dataclasses import dataclass


class SqlGuardError(ValueError):
    """Raised when a SQL statement fails read-only safety validation."""


_FORBIDDEN_KEYWORDS: frozenset[str] = frozenset(
    {
        "attach",
        "detach",
        "copy",
        "install",
        "load",
        "pragma",
        "export",
        "import",
        "create",
        "insert",
        "update",
        "delete",
        "drop",
        "alter",
        "call",
        "merge",
        "replace",
        "truncate",
        "vacuum",
        "checkpoint",
        "set",
        "reset",
        "use",
        "execute",
        "prepare",
        "deallocate",
        "transaction",
        "begin",
        "commit",
        "rollback",
    }
)

_FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_json_objects",
        "read_ndjson",
        "read_ndjson_auto",
        "read_text",
        "read_blob",
        "parquet_scan",
        "parquet_metadata",
        "parquet_schema",
        "csv_scan",
        "json_scan",
        "glob",
        "httpfs",
        "duckdb_settings",
        "duckdb_extensions",
        "duckdb_secrets",
        "getenv",
        "current_setting",
        "sniff_csv",
        "sqlite_scan",
        "postgres_scan",
        "mysql_scan",
        "iceberg_scan",
        "delta_scan",
    }
)

_ALL_FORBIDDEN: frozenset[str] = _FORBIDDEN_KEYWORDS | _FORBIDDEN_FUNCTIONS


@dataclass(frozen=True)
class _Token:
    kind: str  # "word", "string", "ident", "semi", "other"
    text: str


def _tokenize_sql(sql: str) -> list[_Token]:
    """Lex SQL into tokens, stripping comments and rejecting unclosed quotes/comments."""
    tokens: list[_Token] = []
    i = 0
    n = len(sql)

    while i < n:
        ch = sql[i]

        # Whitespace
        if ch.isspace():
            i += 1
            continue

        # Line comment: -- ... \n
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue

        # Block comment: /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise SqlGuardError("SQL không hợp lệ: comment dạng /* ... */ chưa được đóng.")
            i = end + 2
            continue

        # Single-quoted string literal ('...' with '' escape)
        if ch == "'":
            start = i
            i += 1
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise SqlGuardError("SQL không hợp lệ: chuỗi ký tự '...' chưa được đóng.")
            tokens.append(_Token("string", sql[start:i]))
            continue

        # Double-quoted identifier ("..." with "" escape)
        if ch == '"':
            start = i
            i += 1
            closed = False
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise SqlGuardError('SQL không hợp lệ: định danh "..." chưa được đóng.')
            tokens.append(_Token("ident", sql[start:i]))
            continue

        # Statement separator
        if ch == ";":
            tokens.append(_Token("semi", ";"))
            i += 1
            continue

        # Bare word / keyword / identifier
        if ch.isalpha() or ch == "_":
            start = i
            i += 1
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            tokens.append(_Token("word", sql[start:i]))
            continue

        # Numbers or other single-char punctuation/operators
        tokens.append(_Token("other", ch))
        i += 1

    return tokens


def _reconstruct_sql(tokens: list[_Token]) -> str:
    """Join sanitized tokens back into a clean, comment-free SQL string."""
    parts: list[str] = []
    for idx, tok in enumerate(tokens):
        if idx == 0:
            parts.append(tok.text)
            continue
        prev = tokens[idx - 1]
        if prev.kind == "other" and tok.kind == "other":
            parts.append(tok.text)
        elif tok.text in {",", ")", "."} or prev.text in {"(", "."}:
            parts.append(tok.text)
        else:
            parts.append(" " + tok.text)
    return "".join(parts)


def validate_sql(sql: str) -> str:
    """Validate that SQL is a single safe read-only SELECT or WITH ... SELECT statement.

    Returns a clean, comment-free SQL string without trailing semicolon.
    Raises SqlGuardError on any disallowed syntax or keyword.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise SqlGuardError("Câu SQL rỗng hoặc không hợp lệ.")

    tokens = _tokenize_sql(sql)
    if not tokens:
        raise SqlGuardError("Câu SQL không chứa lệnh thực thi nào sau khi bỏ comment.")

    # Single statement check: allow at most one trailing ';'
    semi_positions = [idx for idx, tok in enumerate(tokens) if tok.kind == "semi"]
    if len(semi_positions) > 1:
        raise SqlGuardError("Chỉ cho phép đúng 1 câu lệnh SQL (phát hiện nhiều dấu ';').")
    if semi_positions:
        if semi_positions[0] != len(tokens) - 1:
            raise SqlGuardError("Chỉ cho phép đúng 1 câu lệnh SQL (không cho phép multi-statement).")
        tokens = tokens[:-1]

    if not tokens:
        raise SqlGuardError("Câu SQL không chứa lệnh thực thi nào.")

    # Must begin with SELECT or WITH
    first = tokens[0]
    first_word = first.text.lower() if first.kind == "word" else ""
    if first_word not in {"select", "with"}:
        raise SqlGuardError(
            f"Chỉ cho phép câu lệnh bắt đầu bằng SELECT hoặc WITH (nhận được: {first.text!r})."
        )

    if first_word == "with":
        if not any(t.kind == "word" and t.text.lower() == "select" for t in tokens):
            raise SqlGuardError("Câu lệnh WITH phải chứa ít nhất một SELECT.")

    # Check forbidden keywords/functions in both bare words and double-quoted identifiers
    for idx, tok in enumerate(tokens):
        if tok.kind == "word":
            low = tok.text.lower()
            if low in _ALL_FORBIDDEN:
                raise SqlGuardError(f"Từ khóa/hàm bị cấm trong SQL chỉ đọc: '{tok.text}'.")
            # Block DuckDB implicit file scan: FROM 'path/to/file.csv' / JOIN 'file.parquet'
            if low in {"from", "join"} and idx + 1 < len(tokens) and tokens[idx + 1].kind == "string":
                raise SqlGuardError(
                    "Không cho phép truy vấn trực tiếp đường dẫn file sau FROM/JOIN."
                )
        elif tok.kind == "ident":
            inner = tok.text[1:-1].replace('""', '"').strip().lower()
            if inner in _ALL_FORBIDDEN:
                raise SqlGuardError(f"Định danh/hàm bị cấm trong SQL chỉ đọc: {tok.text}.")

    return _reconstruct_sql(tokens)
