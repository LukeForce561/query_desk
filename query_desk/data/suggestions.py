"""Smart suggestion generator for follow-up questions."""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

_PII_PATTERNS = [
    # A-12/fix-2: patterns covering the old inline-set PII nouns (the 18
    # words `suggest_followups` used before fix 5) allow an optional
    # plural `s(es)` — word-boundary matching alone lost plural forms the
    # old substring check caught (`emails`, `passwords`, `ips`, ... were
    # wrongly newly-offered as "Show full record by ..." once the check
    # was unified on has_pii). Curated per concept, NOT a blanket `s?`:
    # plurals that are ambiguous (token→NLP token counts) or neutral
    # (race→races, cell→cells, street→streets) stay singular — documented
    # in tests/test_suggestions.py.
    r"\bemails?\b",
    r"\be[-_]?mails?\b",
    r"\bphones?\b",
    r"\bphonenumbers?\b",
    r"\bmobile\b",
    r"\bcell\b",
    r"\btelephone\b",
    r"\bssns?\b",
    r"\bsocial security\b",
    r"\bsocialsecurity\b",
    r"\bpasswords?\b",
    r"\bpasswd\b",
    r"\bpwd\b",
    r"\bcredit cards?\b",
    r"\bcreditcards?\b",
    r"\bcard numbers?\b",
    r"\bcardnumbers?\b",
    r"\bcc number\b",
    r"\bccnumber\b",
    r"\bcvvs?\b",
    r"\bcvc\b",
    r"\baddress(?:es)?\b",
    r"\bstreet\b",
    r"\bzips?\b",
    r"\bzip ?codes?\b",
    r"\bpostal\b",
    r"\bpostcode\b",
    r"\bmailing address\b",
    r"\bhome address\b",
    r"\bbilling address\b",
    r"\bip address\b",
    r"\bipaddress\b",
    r"\bips?\b(?![a-z])",
    r"\buser agents?\b",
    r"\buseragents?\b",
    r"\bdobs?\b",
    r"\bdate of birth\b",
    r"\bdateofbirth\b",
    r"\bbirthdays?\b",
    r"\btax ids?\b",
    r"\btaxids?\b",
    r"\bein\b",
    r"\bnational id\b",
    r"\bssn last\b",
    r"\bpassports?\b",
    r"\bdriver licenses?\b",
    r"\bdriverlicenses?\b",
    r"\bsecrets?\b",
    r"\bapi keys?\b",
    r"\bapikeys?\b",
    r"\btoken\b",
    r"\bauth(?!or)\b",
    r"\b(first name|last name|full name|given name|family name|surname)\b",
    r"\busername\b",
    r"\buser name\b",
    r"\b(device id|deviceid|mac address|macaddress|imei|imsi|udid|idfa|gaid)\b",
    r"\b(latitude|longitude|geo|location|gps coord)\b",
    r"\b(salary|compensation|income|wage|pay)\b",
    r"\b(medical|diagnosis|prescription|health)\b",
    r"\b(race|ethnicity|religion|gender|orientation)\b",
]


def _column_name(entry: Any) -> str:
    """Best-effort column name from a schema entry (task ⑦ fix 4).

    - ``str`` entry → it IS the column name;
    - ``dict`` entry → its ``"name"`` value when that's a string;
    - anything else (None, numbers, objects) → ``""``, which matches no
      pattern — makes ``has_pii`` total instead of crashing.
    """
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        name = entry.get("name", "")
        return name if isinstance(name, str) else ""
    return ""


def has_pii(columns: list[dict]) -> list[str]:
    """Return list of PII column names found using word-boundary regex patterns.

    Entries may be dicts (``{"name": ...}``), plain strings (the name
    itself), or unknown types (skipped) — never raises on entry shape.
    """
    found = []
    compiled = [re.compile(p, re.IGNORECASE) for p in _PII_PATTERNS]
    for c in columns:
        name = _column_name(c)
        name_norm = re.sub(r"[-_.]+", " ", name)
        for pat in compiled:
            if pat.search(name_norm):
                found.append(name)
                break
    return found


def suggest_followups(
    df: pd.DataFrame,
    table_name: str = "",
) -> list[str]:
    """Generate up to 4 contextual follow-up question suggestions."""
    if df is None or df.empty:
        return []
    suggestions = []
    cols = list(df.columns)
    types = {c: str(df[c].dtype) for c in cols}
    numeric = [c for c, t in types.items() if "int" in t or "float" in t]
    temporal = [c for c, t in types.items() if "datetime" in t]
    non_numeric = [c for c in cols if c not in numeric and c not in temporal]
    categorical = [c for c in non_numeric if df[c].nunique() < max(20, len(df) * 0.1)]
    id_like = [c for c in non_numeric if c not in categorical]

    if temporal and numeric:
        suggestions.append(f"Show {numeric[0]} trends by {temporal[0]}")
    if categorical and numeric:
        top_cat = df[categorical[0]].value_counts().head(3).index.tolist()
        if top_cat:
            val = top_cat[0]
            if isinstance(val, str):
                val = val.replace("'", "''")
            suggestions.append(f"Filter where `{categorical[0]}` = '{val}'")
        suggestions.append(f"Compare average {numeric[0]} across `{categorical[0]}`")
    if len(numeric) >= 2:
        suggestions.append(f"Rank by {numeric[0]} and {numeric[1]}")
    if categorical:
        suggestions.append(f"Group by `{categorical[0]}` and count rows")
    if id_like:
        c = id_like[0]
        # Task ⑦ fix 5: single source of truth — the same _PII_PATTERNS
        # has_pii() uses, instead of a drifted inline word set.
        if not has_pii([{"name": c}]):
            suggestions.append(f"Show full record by `{c}`")
    if not suggestions:
        if numeric:
            suggestions.append(f"Summarize `{numeric[0]}` (min, max, average)")
        else:
            suggestions.append(
                f"Show first 10 rows of {table_name}" if table_name else "Show top 10 rows"
            )

    return suggestions[:4]


def explain_error(err: str, schema: list[dict] | None = None) -> str:
    """Make SQL errors actionable by suggesting fixes across SQL dialects."""
    e = err.lower()

    table_not_found_patterns = [
        ("catalog error", "does not exist"),
        ("does not exist",),
        ("doesn't exist",),
        ("undefined table",),
        ("no such table",),
        ("unknown table",),
        ("table not found",),
        ("relation", "does not exist"),
    ]
    for combo in table_not_found_patterns:
        if all(token in e for token in combo):
            if schema:
                tables = [s.get("table", "?") for s in schema if "table" in s]
                if tables:
                    return f"💡 Try one of: {', '.join(f'`{t}`' for t in tables[:6])}"
            return "💡 The table doesn't exist. Use `list_tables` to see what's available."

    if "syntax error" in e or "parse error" in e or "syntax error at" in e:
        return "💡 Check the SQL syntax. Common issues: missing comma, unclosed quote, reserved keyword used as column name."
    if "permission denied" in e or "access denied" in e or "insufficient privilege" in e:
        if "password" in e or "authentication" in e or "api" in e or "credential" in e:
            return "💡 Authentication failed. Check the API key or connection credentials."
        return "💡 Permission issue. The connection user may lack access to this table."
    if "authentication failed" in e or "auth failed" in e or "invalid api key" in e:
        return "💡 Authentication failed. Check the API key or connection credentials."
    if "timeout" in e or "timed out" in e:
        return "💡 Query took too long. Try adding LIMIT or filtering on indexed columns."
    if "connection" in e and ("refused" in e or "failed" in e or "unreachable" in e):
        return "💡 Can't reach the database. Check the connection in the sidebar."
    if "ambiguous" in e:
        return "💡 Column name is ambiguous. Qualify it with the table name (e.g., `orders.id`)."
    if "no space left" in e or "disk full" in e:
        return "💡 Disk is full. Free space on your local drive."
    return ""
