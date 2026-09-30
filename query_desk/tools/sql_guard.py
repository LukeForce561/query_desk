"""Layered read-only SQL validation for the run_sql tool.

Pure and I/O-free: no database access, no engine, fully unit-testable.
The validator never parses SQL properly (no dialect grammar); instead it
stacks cheap, individually fail-closed layers:

1. **Single statement** — comments and string literals are masked out
   first, then the SQL is split on ``;`` outside those regions. Multiple
   statements and stray empty statements (``;;``) are rejected. A single
   trailing ``;`` is fine.
2. **Keyword scan** — with comments/literals blanked, write keywords are
   rejected *anywhere* in the statement (catches CTE-DML, subquery DML,
   first-token writes, ``EXPLAIN <write>``, ``SELECT INTO``, ...).
3. **Allowlist grammar** — the first token must be a read statement
   (SELECT / WITH / VALUES / SHOW / DESCRIBE / DESC / EXPLAIN). ``EXPLAIN``
   is re-validated recursively and ``EXPLAIN ANALYZE`` is rejected because
   ANALYZE *runs* the plan. Bare ``PRAGMA`` is NOT allowlisted: pragmas can
   mutate database state.
4. Defense in depth: ``SQLExecutor.execute_to_df`` calls this again before
   touching the engine (see sql_executor.py).

Masking decisions (safety direction documented):
- Single/double/backtick quotes are literal/identifier regions; ``''``/
  ``""`` doubling is honoured. Backslash is a LITERAL character inside
  quotes (PostgreSQL/SQLite/DuckDB semantics) — MySQL-style ``\'`` escapes
  are NOT honoured: honoring them let ``'a\'`` swallow the real closing
  quote and blind the statement split (a multi-statement bypass). Under the
  literal-backslash rule a MySQL ``'don\'t'`` fails-closed-rejected as an
  unterminated literal (over-reject, never a bypass). An unterminated
  literal or comment is rejected (fail-closed — under-masking could hide
  a write).
- Line comments require ``--`` followed by whitespace/EOL (the MySQL rule):
  treating a bare ``--x`` as a comment would *hide* real SQL from the
  scanner on MySQL (where ``--x`` is not a comment). Seeing too much only
  causes false rejections; seeing too little is a bypass.
- Block comments support nesting (PostgreSQL semantics). MySQL's executable
  comments ``/*! ... */`` and optimizer hints ``/*+ ... */`` are deliberately
  left UNMASKED so their content stays visible to the scanner (fail-closed).
- Dollar-quoted strings ($$...$$ / $tag$...$tag$, PostgreSQL) are masked.
- ``#`` (MySQL comment) is not masked — its content stays visible
  (fail-closed: may over-reject, never under-rejects).

Uniform across dialects: the ``dialect`` argument is accepted for future
use but does not change behaviour. Uniform-but-safe beats
clever-but-leaky: a dialect-aware allowance would have to be re-audited
per backend, while the conservative default only ever over-rejects.
"""
from __future__ import annotations

import re

# Statement-initial keywords that are allowed to reach the database.
_ALLOWED_LEADING = frozenset(
    {"SELECT", "WITH", "VALUES", "SHOW", "DESCRIBE", "DESC", "EXPLAIN"}
)

# Keywords rejected ANYWHERE once comments/strings are masked.
# Rationale:
# - INSERT UPDATE DELETE DROP ALTER TRUNCATE CREATE: core DML/DDL.
# - GRANT REVOKE: privilege changes.
# - COPY: PostgreSQL COPY ... TO/FROM (and FROM PROGRAM = command exec).
# - CALL EXECUTE: invoke procedures / prepared statements (side effects).
# - ATTACH DETACH INSTALL LOAD: attach/load databases or code
#   extensions (DuckDB ATTACH/LOAD/INSTALL, SQLite ATTACH).
# - SET: session/state mutation (also catches SET inside write statements).
# - VACUUM REINDEX CLUSTER: maintenance commands that rewrite state.
# - MERGE: upsert-style DML.
# - INTO: SELECT ... INTO creates a table (PostgreSQL); also redundant
#   coverage of INSERT INTO. Legit read queries rarely use a bare column
#   named "into", and string literals are masked before this scan.
# - REPLACE deliberately EXCLUDED: SELECT replace(col,'a','b') is a common
#   READ function (PostgreSQL/SQLite/MySQL). Statement-level REPLACE INTO
#   is already blocked by the leading-token allowlist (layer 3).
_WRITE_KEYWORDS = (
    "ALTER", "ATTACH", "CALL", "CLUSTER", "COPY", "CREATE", "DELETE",
    "DROP", "EXECUTE", "GRANT", "INSERT", "INSTALL", "INTO", "LOAD",
    "MERGE", "REINDEX", "REVOKE", "SET", "TRUNCATE", "UPDATE", "VACUUM",
)

_WRITE_RE = re.compile(r"\b(" + "|".join(_WRITE_KEYWORDS) + r")\b", re.IGNORECASE)
_DOLLAR_TAG = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")
_WORD = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)")
_ANALYZE = re.compile(r"\bANALYZE\b", re.IGNORECASE)

_SNIPPET_CAP = 30
_SQL_ECHO_CAP = 60


def _snippet(text: str, cap: int = _SNIPPET_CAP) -> str:
    text = text.strip()
    return text if len(text) <= cap else text[: cap - 3] + "..."


def _mask(sql: str) -> tuple[str, str | None]:
    """Blank out comments and string literals (same length as input).

    Returns (masked_sql, None) on success or ("", reason) when the input
    contains an unterminated literal/comment (fail-closed: masking could
    otherwise swallow real SQL).
    """
    out = list(sql)
    n = len(sql)
    i = 0

    def blank(start: int, end: int) -> None:
        for k in range(start, end):
            out[k] = " "

    while i < n:
        c = sql[i]
        two = sql[i : i + 2]
        if two == "--":
            # MySQL requires whitespace after `--`; bare `--x` is arithmetic
            # there. Stay visible unless it is unambiguously a comment start.
            if i + 2 >= n or sql[i + 2] in " \t\r\n\f\v":
                j = sql.find("\n", i)
                j = n if j == -1 else j
                blank(i, j)
                i = j
                continue
            i += 1
            continue
        if two == "/*":
            if sql[i : i + 3] in ("/*!", "/*+"):
                # MySQL executable comment / optimizer hint: keep visible so
                # its content is scanned (fail-closed over-rejection).
                i += 3
                continue
            depth = 1
            j = i + 2
            while j < n and depth:
                if sql[j : j + 2] == "/*":
                    depth += 1
                    j += 2
                elif sql[j : j + 2] == "*/":
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth:
                return "", "unterminated block comment"
            blank(i, j)
            i = j
            continue
        if c in "'\"`":
            quote = c
            j = i + 1
            closed = False
            while j < n:
                ch = sql[j]
                # Backslash is a LITERAL character inside quotes for
                # PostgreSQL/SQLite/DuckDB. Honoring MySQL-style ``\x``
                # escapes here let ``'a\'`` swallow the closing quote and
                # hide a trailing ``; DROP ...`` from layer 1 (B-4 bypass).
                # Failing to honor MySQL escapes only over-rejects
                # (``'don\'t'`` -> unterminated-literal reject), never
                # under-rejects: everything this masker blanks is also a
                # string to a backslash-honoring server.
                if ch == quote:
                    if j + 1 < n and sql[j + 1] == quote:
                        j += 2  # doubled-quote escape ('' / "" / ``)
                        continue
                    j += 1
                    closed = True
                    break
                j += 1
            if not closed:
                return "", "unterminated string literal"
            blank(i, j)
            i = j
            continue
        if c == "$":
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                tag = m.group(0)
                close = sql.find(tag, m.end())
                if close == -1:
                    return "", "unterminated dollar-quoted string"
                end = close + len(tag)
                blank(i, end)
                i = end
                continue
        i += 1
    return "".join(out), None


def _single_statement_check(masked: str) -> str | None:
    """Layer 1: exactly one statement (one optional trailing ``;`)."""
    parts = masked.split(";")
    if len(parts) > 1 and parts[-1].strip() == "":
        parts.pop()  # ordinary trailing semicolon
    non_empty = [p for p in parts if p.strip()]
    if len(non_empty) > 1:
        return f"multiple statements are not allowed (found {len(non_empty)})"
    if not non_empty:
        return "empty statement (stray semicolon)" if masked.strip() else "empty query"
    if len(non_empty) < len(parts):
        return "empty statement (stray semicolon)"
    return None


def _validate_explain(rest: str, dialect: str) -> tuple[bool, str]:
    """EXPLAIN must not execute: reject ANALYZE, re-validate the rest."""
    if _ANALYZE.search(rest):
        return False, "Blocked: EXPLAIN ANALYZE executes queries — use plain EXPLAIN."
    rest_s = rest.lstrip()
    if rest_s.startswith("("):
        depth = 0
        close = None
        for idx, ch in enumerate(rest_s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    close = idx
                    break
        if close is None:
            return False, "Blocked: unbalanced parentheses in EXPLAIN options."
        rest_s = rest_s[close + 1 :]
    if not rest_s.strip():
        return False, "Blocked: EXPLAIN must be followed by a statement."
    return validate_read_only(rest_s, dialect)


def validate_read_only(sql: str, dialect: str = "") -> tuple[bool, str]:
    """Return (ok, reason). ``reason`` starts with "Blocked:" when not ok.

    ``dialect`` is accepted for future dialect-aware allowances; behaviour
    is intentionally uniform across dialects (see module docstring).
    """
    masked, mask_err = _mask(sql or "")
    if mask_err is not None:
        return False, f"Blocked: {mask_err}."

    # Layer 1 — single statement.
    layer1 = _single_statement_check(masked)
    if layer1 is not None:
        return False, f"Blocked: {layer1}."

    m = _WORD.match(masked)
    first = m.group(1) if m else ""

    # Layer 3a — EXPLAIN is re-validated recursively; ANALYZE executes.
    if first.upper() == "EXPLAIN":
        return _validate_explain(masked[m.end() :], dialect)

    # Layer 2 — write keywords anywhere (comments/literals already masked).
    hit = _WRITE_RE.search(masked)
    if hit:
        return False, f"Blocked: write keyword '{hit.group(1).upper()}' found (read-only queries only)."

    # Layer 3b — leading-token allowlist.
    if first.upper() == "PRAGMA":
        return False, "Blocked: PRAGMA statements are not allowed (they can change database state)."
    if first and first.upper() in _ALLOWED_LEADING:
        return True, ""
    if not first:
        return False, (
            "Blocked: only read-only statements are allowed "
            f"(got '{_snippet(masked, _SQL_ECHO_CAP)}')."
        )
    return False, f"Blocked: only read-only statements are allowed (got '{_snippet(first)}')."
