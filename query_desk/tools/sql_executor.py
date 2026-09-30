from __future__ import annotations

import re
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, text

from query_desk.tools.sql_guard import validate_read_only


DEFAULT_ROW_LIMIT = 5000


def _mask_spans(sql: str) -> tuple[str, bool]:
    """Blank out comments AND quoted literals (same length as input) so
    LIMIT/OFFSET detection only sees clauses the engine will actually
    execute (task ⑦ fix 7a + B-11 comment safety).

    Returns ``(masked, ends_open)``:

    - ``masked`` — same length as ``sql``; every comment/literal region is
      spaces, so keyword positions map 1:1 back onto the original string.
    - ``ends_open`` — the input ends INSIDE an unterminated span (a
      trailing ``-- ...`` line comment that runs to EOF, or an
      unterminated ``/* ... `` / quote). Appending at end-of-string would
      land INSIDE that span: after a trailing line comment the appended
      ``LIMIT`` would be commented out — a fake cap that reports
      ``modified=True`` while the query runs uncapped (B-11's defect).
      ``enforce_row_limit`` therefore appends on a fresh line in that
      case (a newline escapes line comments).

    Degradation for unterminated input: ``enforce_row_limit`` cannot
    reject queries (it is not a guard), so unterminated spans mask to EOF
    and flag ``ends_open`` — detection then sees no keywords (append on a
    new line). For an unterminated block comment/quote the input is
    already invalid SQL (the read-only guard rejects it upstream), so a
    newline append never makes it worse.

    Span rules — chosen for the row-limit role; deliberately different
    from ``sql_guard._mask`` where that masker's safety direction is
    inverted:

    - ``--`` starts a line comment unconditionally (PostgreSQL/SQLite/
      DuckDB semantics — both app engines treat ``5--3`` as ``5`` with
      ``--3`` commented). sql_guard's whitespace-after-``--`` rule exists
      to *see more* under MySQL; for DETECTION the danger is inverted:
      seeing a keyword inside ``--x LIMIT 99`` suppresses the cap on
      every supported engine. Over-masking here only ever risks a
      redundant second LIMIT under a dialect we don't target — never an
      uncapped table.
    - Block comments nest (PostgreSQL; duckdb nests too, sqlite does
      not). Assuming nesting errs toward appending a (redundant) LIMIT,
      never toward suppression.
    - ``/*!``/``/*+`` executable comments ARE masked here — sql_guard
      keeps them visible to see more; a row-limit detector that sees
      more *suppresses* more, the dangerous direction.
    - NOT handled (accepted residuals, identical to pre-fix behavior —
      exotic, dialect-specific, and no app code path generates them):
      PostgreSQL ``$$...$$`` / ``$tag$...$tag$`` dollar-quoted literals
      (a LIMIT keyword inside one still counts → can suppress the cap on
      PG), MySQL ``#`` line comments, and MySQL backslash escapes
      (``'a\\'`` — irrelevant to PG/SQLite/DuckDB, which treat
      backslash as a literal character, which is what this masker
      assumes).
    """
    out = list(sql)
    n = len(sql)
    i = 0

    def blank(start: int, end: int) -> None:
        for k in range(start, end):
            out[k] = " "

    while i < n:
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            if j == -1:
                blank(i, n)
                return "".join(out), True  # line comment runs to EOF
            blank(i, j)
            i = j  # the newline itself is real whitespace
            continue
        if sql.startswith("/*", i):
            depth = 1
            j = i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth += 1
                    j += 2
                elif sql.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth:
                blank(i, n)
                return "".join(out), True  # unterminated block comment
            blank(i, j)
            i = j
            continue
        c = sql[i]
        if c in "'\"`":
            quote = c
            j = i + 1
            closed = False
            while j < n:
                if sql[j] == quote:
                    if j + 1 < n and sql[j + 1] == quote:
                        j += 2  # doubled-quote escape ('' / "")
                        continue
                    j += 1
                    closed = True
                    break
                j += 1
            if not closed:
                blank(i, n)
                return "".join(out), True  # unterminated literal
            blank(i, j)
            i = j
            continue
        i += 1
    return "".join(out), False


def enforce_row_limit(sql: str, limit: int = DEFAULT_ROW_LIMIT) -> tuple[str, bool]:
    """Auto-append a LIMIT clause if a SELECT/WITH/VALUES query has none.

    Returns (modified_sql, was_modified). DDL/DML and already-LIMITed
    queries come back byte-identical (caller must reject writes before
    calling — the read-only guard does).

    Task ⑦ fixes (incl. B-11's comment-safety correction):
    - Trailing ``;``/whitespace runs are normalized first, so
      ``"SELECT 1 ; ;"`` → ``"SELECT 1 LIMIT 5000"`` (never a stray ``;``
      followed by a bogus second statement). A real ``;`` that the raw
      rstrip cannot see because a trailing comment follows it is dropped
      too (``"SELECT * FROM t; -- note"`` used to keep the ``;``, so the
      appended LIMIT either fell inside the comment or opened a second
      statement — both uncapped/invalid).
    - Comments AND string literals are masked (same length) before the
      LIMIT/OFFSET keyword checks, so keywords the engine will not
      execute can neither suppress the cap nor trigger a bogus OFFSET
      insertion. Before B-11: ``SELECT * FROM t -- LIMIT 99`` counted as
      limited (comment-based cap bypass) and ``SELECT ... -- OFFSET 10``
      fired the insertion, placing ``LIMIT`` inside the comment — both
      executed UNCAPPED while reporting ``modified=True``.
    - The append position is never inside a comment: if the statement
      ends inside a comment (trailing ``-- ...`` line comment or an
      unterminated ``/* ... */``), the clause goes on a NEW line —
      ``"... -- tail\\nLIMIT 5000"`` — which escapes the line comment;
      otherwise a plain `` LIMIT n`` is appended (after a closed block
      comment that is outside it, e.g. ``... /* c */ LIMIT 5000``).
    - Leading comments no longer defeat the statement-type anchor: they
      are masked to spaces, so a commented SELECT still gets its LIMIT.
    - Real OFFSET-without-LIMIT gets ``LIMIT <n>`` inserted BEFORE the
      OFFSET clause — ``LIMIT`` must precede ``OFFSET`` in PostgreSQL/
      DuckDB/SQLite; naive append would be invalid. Comment-embedded
      OFFSET is not a real clause and falls through to the append path.
    """
    cleaned = sql.strip().rstrip("; \t\n\r\f\v")
    masked, ends_open = _mask_spans(cleaned)
    if not re.match(r"\s*(SELECT|WITH|VALUES)\b", masked, re.IGNORECASE):
        return sql, False
    if re.search(r"\bLIMIT\s+\d+", masked, re.IGNORECASE):
        return sql, False
    # Real trailing ';' hidden behind a trailing comment (raw rstrip stops
    # at the comment text): drop it so the append cannot start a second
    # statement. Walk back over masked whitespace — comment/literal chars
    # are already blanked there, so an unblanked ';' is a real separator;
    # stop at the first real token.
    k = len(cleaned) - 1
    drop: set[int] = set()
    while k >= 0 and masked[k] in " \t\n\r\f\v;":
        if masked[k] == ";":
            drop.add(k)
        k -= 1
    if drop:
        cleaned = "".join(ch for idx, ch in enumerate(cleaned) if idx not in drop)
    off = re.search(r"\bOFFSET\s+\d+", masked, re.IGNORECASE)
    if off:
        # masked == same length as cleaned before the tail-only drop, and
        # the drop only removed characters AFTER the last real token (the
        # OFFSET digits), so off.start() still maps 1:1
        return f"{cleaned[: off.start()]}LIMIT {limit} {cleaned[off.start():]}", True
    if ends_open:
        # A space-appended LIMIT would land inside the trailing comment
        # (commented out → fake cap). A fresh line escapes line comments;
        # for unterminated block comments/literals the input is invalid
        # anyway (guard rejects it upstream) and a newline is never worse.
        return f"{cleaned}\nLIMIT {limit}", True
    return f"{cleaned} LIMIT {limit}", True


class SQLExecutor:
    def __init__(self, default_row_limit: int = DEFAULT_ROW_LIMIT):
        self._engines: dict[str, Any] = {}
        self.default_row_limit = default_row_limit

    def register_engine(self, name: str, connection_string: str, dialect: str = "postgresql"):
        url = connection_string
        if dialect == "sqlite" and not url.startswith("sqlite://"):
            url = f"sqlite:///{url}"
        engine = create_engine(url, pool_pre_ping=True)
        self._engines[name] = engine

    def execute(self, connection_name: str, sql: str) -> tuple[list[str], list[list[Any]], int]:
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found. Available: {list(self._engines.keys())}")
        with engine.connect() as conn:
            result = conn.execute(text(sql))
            conn.commit()
            if result.returns_rows:
                columns = list(result.keys())
                rows = [list(row) for row in result.fetchall()]
                return columns, rows, len(rows)
            return [], [], 0

    def execute_to_df(self, connection_name: str, sql: str, auto_limit: bool = True) -> pd.DataFrame:
        """Run ONE read query and return a DataFrame.

        Defense in depth (task ③): the read-only guard runs here too, before
        anything touches the engine, so no caller (unguarded or future) can
        push a non-read statement through this method. The old fallback that
        executed SQL and ``commit()``-ed it when ``pd.read_sql`` failed is
        gone — pandas read failures now always propagate to the caller.
        """
        ok, reason = validate_read_only(sql)
        if not ok:
            raise ValueError(reason)
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found")
        if auto_limit:
            sql, _ = enforce_row_limit(sql, self.default_row_limit)
        return pd.read_sql(sql, engine)
