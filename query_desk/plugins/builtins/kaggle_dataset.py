"""Plugin: Download and load a Kaggle dataset into local DuckDB.

Requires the `kaggle` package and credentials at ~/.kaggle/kaggle.json
(or env vars KAGGLE_USERNAME + KAGGLE_KEY).

Context dependencies (injected via `context.extra`):
    - sql_executor:        SQLExecutor instance with a registered `_local` engine.
                           Falls back to `st.session_state.sql_executor` if absent.
    - refresh_local_schema: callable() -> None. Invoked after loading so the LLM
                           schema context reflects the new tables. Falls back to
                           a lazy `query_desk.state` lookup. Pass None to skip.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pandas as pd

from query_desk.plugins import PluginContext

NAME = "kaggle_dataset"
DESCRIPTION = (
    "Download a Kaggle dataset and load it into local DuckDB for querying. "
    "Supports both dataset slugs and full Kaggle URLs.\n"
    "- dataset_slug: e.g. 'ruchi798/taylor-swift-all-lyrics' or the full URL\n"
    "- table_name: optional table name prefix (auto-derived from slug if omitted)\n"
    "Each file in the dataset becomes a separate table named '{prefix}_{filename}'."
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "dataset_slug": {
            "type": "string",
            "description": "Kaggle dataset slug (e.g. 'ruchi798/data') or full URL.",
        },
        "table_name": {
            "type": "string",
            "description": "Optional table name prefix. Auto-derived from slug if omitted.",
        },
    },
    "required": ["dataset_slug"],
}


# ── Helpers (testable in isolation) ────────────────────────────────────────


def _parse_slug(raw: str) -> str:
    """Extract 'owner/dataset-name' from a URL or accept it directly."""
    raw = raw.strip()
    m = re.search(r"kaggle\.com/datasets/([\w\-]+/[\w\-]+)", raw)
    if m:
        return m.group(1)
    if "/" in raw and " " not in raw:
        return raw
    raise ValueError(
        f"Could not parse Kaggle dataset slug from: '{raw}'. "
        "Expected 'owner/dataset-name' or a full Kaggle URL."
    )


def _check_credentials() -> bool:
    """Return True if Kaggle credentials are available."""
    if os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY"):
        return True
    kaggle_json = Path.home() / ".kaggle" / "kaggle.json"
    return kaggle_json.exists()


def _check_kaggle_installed() -> bool:
    try:
        import kaggle  # noqa: F401

        return True
    except ImportError:
        return False


def _safe_table_name(s: str) -> str:
    """Slugify a string into a valid SQL table name."""
    s = re.sub(r"[^a-zA-Z0-9_]", "_", s)
    s = re.sub(r"_+", "_", s).strip("_").lower()
    return s or "kaggle_data"


def _load_file_to_duckdb(file_path: Path, table_name: str, engine) -> int:
    """Load a single file into DuckDB. Returns row count (0 for unsupported extensions)."""
    ext = file_path.suffix.lower()
    if ext == ".csv":
        df = pd.read_csv(file_path)
    elif ext in (".parquet", ".pq"):
        df = pd.read_parquet(file_path)
    elif ext == ".json":
        df = pd.read_json(file_path)
    elif ext == ".jsonl":
        df = pd.read_json(file_path, lines=True)
    elif ext in (".xlsx", ".xls"):
        df = pd.read_excel(file_path)
    elif ext == ".tsv":
        df = pd.read_csv(file_path, sep="\t")
    else:
        return 0

    # Replace semantics without pandas' if_exists="replace": that path
    # reflects the existing table through SQLAlchemy, and duckdb_engine's
    # reflection query references pg_catalog.pg_collation, which DuckDB
    # does not provide (Binder Error on the second load of a table).
    # Drop first, then append (append creates the table when absent).
    from sqlalchemy import text

    quoted = '"' + table_name.replace('"', '""') + '"'
    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {quoted}"))
    df.to_sql(table_name, engine, if_exists="append", index=False)
    return len(df)


# ── Dependency-resolution helpers (testable) ──────────────────────────────


def _resolve_sql_executor(context: PluginContext):
    """Pull the active SQLExecutor from context.extra, fall back to streamlit.

    Returns None if no executor is available (caller decides how to react).
    """
    extra = context.extra or {}
    exe = extra.get("sql_executor")
    if exe is not None:
        return exe
    # Fall back to streamlit's session_state (production runtime).
    try:
        import streamlit as st

        return st.session_state.get("sql_executor")
    except Exception:
        return None


def _resolve_refresh_local_schema(context: PluginContext):
    """Return a callable() that refreshes the local schema, or None to skip.

    Resolution order: context.extra['refresh_local_schema'] → query_desk.state
    helper → None (no-op).
    """
    extra = context.extra or {}
    ref = extra.get("refresh_local_schema")
    if callable(ref):
        return ref
    if extra.get("refresh_local_schema") is False:
        # Explicit opt-out
        return None
    try:
        from query_desk.state import _refresh_local_schema

        return _refresh_local_schema
    except Exception:
        return None


# ── Main entry point ──────────────────────────────────────────────────────


def execute(params: dict, context: PluginContext) -> dict:
    slug = params.get("dataset_slug", "").strip()
    if not slug:
        return {"success": False, "error": "dataset_slug is required"}

    try:
        parsed_slug = _parse_slug(slug)
    except ValueError as e:
        return {"success": False, "error": str(e)}

    if not _check_kaggle_installed():
        return {
            "success": False,
            "error": (
                "The `kaggle` package is not installed. "
                "Install it with: pip install kaggle"
            ),
        }

    if not _check_credentials():
        return {
            "success": False,
            "error": (
                "Kaggle credentials not found. Set up ~/.kaggle/kaggle.json "
                "or env vars KAGGLE_USERNAME + KAGGLE_KEY. "
                "See: https://github.com/Kaggle/kaggle-api#api-credentials"
            ),
        }

    prefix = params.get("table_name") or _safe_table_name(parsed_slug.split("/")[-1])

    sql_executor = _resolve_sql_executor(context)
    if sql_executor is None:
        return {"success": False, "error": "No SQL executor available"}
    engine = sql_executor._engines.get("_local")
    if engine is None:
        return {"success": False, "error": "No local DuckDB engine available"}

    import tempfile

    with tempfile.TemporaryDirectory(prefix="querydesk_kaggle_") as tmpdir:
        tmp_path = Path(tmpdir)

        try:
            from kaggle.api.kaggle_api import KaggleApi

            api = KaggleApi()
            api.authenticate()
            api.dataset_download_files(parsed_slug, path=str(tmp_path), unzip=True)
        except Exception as e:
            return {"success": False, "error": f"Kaggle download failed: {e}"}

        loadable_exts = {".csv", ".parquet", ".pq", ".json", ".jsonl", ".xlsx", ".xls", ".tsv"}
        files = [f for f in tmp_path.rglob("*") if f.suffix.lower() in loadable_exts]

        if not files:
            return {
                "success": False,
                "error": f"No CSV/Parquet/JSON/Excel files found in dataset '{parsed_slug}'",
            }

        loaded_tables = []
        total_rows = 0

        for f in files:
            file_table = f"{prefix}_{_safe_table_name(f.stem)}"
            try:
                rows = _load_file_to_duckdb(f, file_table, engine)
                if rows > 0:
                    sample_cols = pd.read_sql(
                        f"SELECT * FROM {file_table} LIMIT 1", engine
                    ).columns
                    loaded_tables.append({
                        "table": file_table,
                        "rows": rows,
                        "columns": len(sample_cols),
                        "source_file": f.name,
                    })
                    total_rows += rows
            except Exception as e:
                loaded_tables.append({
                    "table": file_table,
                    "error": str(e),
                    "source_file": f.name,
                })

        if not loaded_tables:
            return {"success": False, "error": "No files could be loaded"}

        first_table = next(
            (t for t in loaded_tables if "rows" in t and t["rows"] > 0), None
        )
        pii_cols: list[Any] = []
        if first_table:
            try:
                df = pd.read_sql(
                    f"SELECT * FROM {first_table['table']} LIMIT 5000", engine
                )
                context.last_df = df
                context.last_sql = f"SELECT * FROM {first_table['table']}"
                try:
                    from query_desk.data.suggestions import has_pii

                    schema_dicts = [{"name": c} for c in df.columns]
                    pii_cols = has_pii(schema_dicts)
                except Exception:
                    pii_cols = []
            except Exception:
                pass

        # Refresh the LLM-visible schema for the local engine
        ref = _resolve_refresh_local_schema(context)
        if callable(ref):
            try:
                ref()
            except Exception:
                pass

        return {
            "success": True,
            "dataset": parsed_slug,
            "tables": loaded_tables,
            "total_rows": total_rows,
            "total_tables": len(loaded_tables),
            "pii_columns": pii_cols,
            "preview": (
                context.last_df.head(10).to_dict(orient="records")
                if context.last_df is not None
                else []
            ),
        }
