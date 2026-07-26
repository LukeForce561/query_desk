"""SQL safety layer: statement validation + read-only enforcement.

Defense in depth for every SQL path (agent, editor, /sql command, jobs):

Layer 1 — `validate_read_only` (dialect-independent):
    Uses sqlparse to split statements and reject multi-statement input,
    then checks the first verb is in an allow-list. Catches `SELECT 1; DROP` and
    comment-prefixed DDL.

Layer 2 — `apply_read_only_session` (dialect-specific):
    Where the dialect supports it, pins the connection/transaction to READ ONLY
    so a writable CTE or a parser-slip cannot mutate data:
      - SQLite:   `PRAGMA query_only = ON`
      - DuckDB:   engine opened with `connect_args={"read_only": True}` (handled at registration)
      - Postgres: `BEGIN READ ONLY` (SET TRANSACTION READ ONLY)
      - MySQL:    `SET TRANSACTION READ ONLY`

Layer 3 — job blocklist:
    `run_sql_job` validates its SQL with `validate_read_only` before executing.
    The separate `target_table` write-back is an explicit, user-configured operation.
"""

from __future__ import annotations

import re

from sqlalchemy import Connection, text

try:
    import sqlparse
except Exception:  # pragma: no cover - sqlparse may be missing in some envs
    sqlparse = None  # type: ignore


__SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


READ_ONLY_VERBS = {"SELECT", "WITH", "VALUES", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "PRAGMA"}


def _strip_sql_comments(sql: str) -> str:
    """Remove -- and /* */ comments from SQL."""
    # Strip /* ... */ comments
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    # Strip -- comments (up to end of line)
    lines = []
    for line in sql.splitlines():
        idx = line.find("--")
        lines.append(line[:idx] if idx != -1 else line)
    return "\n".join(lines)


def _split_statements(sql: str) -> list[str]:
    """Split SQL on semicolons, ignoring those inside quotes."""
    statements: list[str] = []
    current = []
    in_single = False
    in_double = False
    for ch in sql:
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ";" and not in_single and not in_double:
            stmt = "".join(current).strip()
            if stmt:
                statements.append(stmt)
            current = []
            continue
        current.append(ch)
    stmt = "".join(current).strip()
    if stmt:
        statements.append(stmt)
    return statements


def validate_read_only(sql: str) -> tuple[bool, str]:
    """Validate that `sql` is a single read-only statement.

    Returns (ok, error_message). On success error_message is empty.
    """
    if not sql or not sql.strip():
        return False, "Empty SQL"

    cleaned = sql.strip().rstrip(";").strip()

    if sqlparse is not None:
        statements = sqlparse.parse(cleaned)
        real: list[str] = []
        for stmt in statements:
            s = str(stmt).strip().rstrip(";").strip()
            if s:
                real.append(s)
    else:
        real = _split_statements(cleaned)

    if not real:
        return False, "Empty SQL"
    if len(real) > 1:
        return False, f"Blocked: multiple statements are not allowed (found {len(real)})."

    first = real[0]
    # Strip comments so a leading `-- ...` or `/* ... */` doesn't mask the real verb
    if sqlparse is not None:
        stripped = sqlparse.format(first, strip_comments=True).strip()
    else:
        stripped = _strip_sql_comments(first).strip()
    tokens = stripped.split(None, 1)
    first_token = tokens[0].upper() if tokens else ""

    if first_token not in READ_ONLY_VERBS:
        return False, f"Blocked: only read-only queries are allowed (got '{first_token}')."
    return True, ""


def apply_read_only_session(conn: Connection, dialect: str) -> None:
    """Pin a connection to read-only mode where the dialect supports it.

    Silently no-ops for dialects without a clean per-connection READ ONLY mode;
    the allow-list (Layer 1) remains the primary guard in those cases.
    """
    try:
        if dialect == "sqlite":
            conn.execute(text("PRAGMA query_only = ON"))
        elif dialect == "postgresql":
            # Must be the first statement in the transaction; SQLAlchemy 2.0
            # begins a transaction on connect(), so this runs before any query.
            conn.execute(text("SET TRANSACTION READ ONLY"))
        elif dialect == "mysql":
            conn.execute(text("SET TRANSACTION READ ONLY"))
        # duckdb: read-only is enforced at engine-registration time via connect_args
        # other dialects: rely on the allow-list + a read-only DB role
    except Exception:
        # READ ONLY is defense-in-depth; if the dialect/version rejects it,
        # we do not want to block legitimate reads. The allow-list still guards.
        pass


def is_safe_identifier(name: str) -> bool:
    """True if `name` is a safe SQL identifier (no quotes, semicolons, or injection).

    Used to validate table names before interpolating them into DDL/metadata SQL.
    """
    if not name:
        return False
    return bool(__SAFE_IDENT_RE.fullmatch(name))
