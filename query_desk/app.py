from __future__ import annotations

import asyncio
import difflib
import importlib.util
import json
import logging
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from query_desk.data.samples import DATASETS as SAMPLE_DATASETS
from query_desk.data.samples import get_sample, safe_table_name
from query_desk.data.suggestions import explain_error, has_pii, suggest_followups
from query_desk.db import DEFAULT_DB_DIR, ConversationStore
from query_desk.llm.base import LLMProviderError, TextChunk, ToolCallChunk
from query_desk.llm.ollama_provider import OllamaProvider
from query_desk.llm.openai_compatible import AnthropicProvider, OpenAICompatibleProvider
from query_desk.models import (
    ChartGallery,
    Connection,
    LLMModel,
    LLMProviderConfig,
    Message,
    MessageRole,
    ToolCall,
)
from query_desk.scheduler.job_manager import JobManager
from query_desk.tools.agent_router import AgentRouter
from query_desk.tools.connection_manager import ConnectionManager
from query_desk.tools.schema_discovery import discover_schema
from query_desk.tools.sql_executor import SQLExecutor
from query_desk.ui.buttons import danger, primary, secondary
from query_desk.ui.buttons import icon as icon_button
from query_desk.ui.chat import add_assistant_message, add_tool_message, display_conversation, render_agent_cot_drawer
from query_desk.ui.dashboard_view import render_dashboard_grid
from query_desk.ui.sidebar import render_sidebar
from query_desk.ui.styles import DARK_CSS, get_theme_css
from query_desk.ui.table_browser import render_table_browser
from query_desk.ui.query_builder import render_query_builder
from query_desk.ui.erd_diagram import render_erd_diagram
from query_desk.ui.components.command_palette import show_command_palette_modal
from query_desk.ui.components.job_logs import render_job_log_inspector



from query_desk.viz.chart_editor import ChartConfig, build_chart
from query_desk.viz.recommender import infer_types

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("query_desk")


def _sql_diff(previous: str, current: str) -> str:
    return "\n".join(
        difflib.unified_diff(
            previous.splitlines(),
            current.splitlines(),
            fromfile="previous.sql",
            tofile="current.sql",
            lineterm="",
        )
    )


def _log_crash(exc: Exception, context: dict | None = None):
    """Append a crash record to ~/.querydesk/crashes.ndjson. Never raises."""
    try:
        import traceback as _tb

        record = {
            "timestamp": datetime.now().isoformat(),
            "exception_type": type(exc).__name__,
            "message": str(exc),
            "traceback": _tb.format_exc(),
            "context": context or {},
        }
        crash_file = Path.home() / ".querydesk" / "crashes.ndjson"
        crash_file.parent.mkdir(parents=True, exist_ok=True)
        with open(crash_file, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        pass  # crash logging must never crash

LOCAL_CACHE_DB = str(DEFAULT_DB_DIR / "local_cache.duckdb")


# Must run before any other Streamlit element is rendered.
st.set_page_config(
    page_title="QueryDesk",
    page_icon="◈",
    layout="wide",
    initial_sidebar_state="collapsed",
)


def _ensure_paths():
    d = Path.home() / ".querydesk"
    (d / "exports").mkdir(parents=True, exist_ok=True)


def _record_query(sql: str, conv_id: str):
    if not sql or not sql.strip():
        return
    sql = sql.strip()
    history = st.session_state.get("query_history", {})
    conv_hist = history.get(conv_id, [])
    conv_hist = [s for s in conv_hist if s != sql]
    conv_hist.insert(0, sql)
    history[conv_id] = conv_hist[:25]
    st.session_state.query_history = history
    # Persist to DuckDB so history survives refresh
    try:
        st.session_state.store.add_query_history(conv_id, sql)
    except Exception:
        pass


def _reset_per_conversation_state(conv_id: str | None = None):
    """Clear transient session state that shouldn't leak across conversations.

    Called on conversation switch, /new, and /clear commands.
    """
    for key in (
        "show_chart_panel",
        "sql_editor_open",
        "sql_editor_text",
        "sql_editor_conn",
        "save_query_open",
        "save_query_sql",
        "save_query_conn",
        "save_query_name",
        "save_query_tags",
        "conv_edit_id",
        "comparison_result",
        "command_palette",
        "pending_prompt",
        "code_executed_log",
    ):
        st.session_state.pop(key, None)


def _set_last(df, sql: str, conv_id: str, connection: str | None = None):
    st.session_state.last_df_by_conv[conv_id] = df
    st.session_state.last_sql_by_conv[conv_id] = sql
    if connection:
        st.session_state.last_conn_by_conv[conv_id] = connection
    # Persist so results survive page refresh
    try:
        st.session_state.store.save_last_result(conv_id, sql, df)
    except Exception:
        pass


def _get_last(conv_id: str):
    df = st.session_state.last_df_by_conv.get(conv_id)
    sql = st.session_state.last_sql_by_conv.get(conv_id)
    conn = st.session_state.last_conn_by_conv.get(conv_id)
    if df is None:
        # Fall back to persisted result on refresh / conversation switch
        persisted = st.session_state.store.get_last_result(conv_id)
        if persisted:
            df, sql = persisted
            st.session_state.last_df_by_conv[conv_id] = df
            st.session_state.last_sql_by_conv[conv_id] = sql
    return df, sql, conn


def _refresh_local_schema():
    """Re-discover the _local DuckDB schema and update the store."""
    engine = st.session_state.sql_executor._engines.get("_local")
    if engine is None:
        return
    schema_data = discover_schema(f"duckdb:///{LOCAL_CACHE_DB}", "duckdb", engine=engine)
    conns = st.session_state.store.list_connections()
    duck_conn = next((c for c in conns if c.name == "_local"), None)
    if duck_conn:
        duck_conn.schema_snapshot = schema_data
        st.session_state.store.add_connection(duck_conn)


def _run_saved_query(sql: str, connection: str) -> pd.DataFrame:
    """Execute a saved query through the registered SQLExecutor."""
    executor = st.session_state.sql_executor
    return executor.execute_to_df(sql, connection_name=connection)


def _existing_local_table_names() -> set[str]:
    """Names of all tables currently in _local DuckDB."""
    names: set[str] = set()
    conns = st.session_state.store.list_connections()
    for c in conns:
        if c.name == "_local" and c.schema_snapshot:
            for s in c.schema_snapshot:
                if "table" in s:
                    names.add(s["table"])
    return names


def _load_samples(force: bool = False) -> bool:
    """Load all sample datasets into the _local DuckDB engine.

    If `force` is False and any sample would overwrite a user table with the
    same name, returns False without loading. Caller must check the return
    value and either confirm or skip.
    """
    engine = st.session_state.sql_executor._engines.get("_local")
    if engine is None:
        return False
    from query_desk.data.samples import SAMPLE_TABLE_NAMES

    existing = _existing_local_table_names()
    collisions = [t for t in SAMPLE_TABLE_NAMES if t in existing]
    if collisions and not force:
        return False
    try:
        from query_desk.data.samples import load_all_into

        load_all_into(engine)
        _refresh_local_schema()
        return True
    except Exception as e:
        st.error(f"Failed to load samples: {e}")
        return False


def _load_single_sample(label: str, force: bool = False) -> bool:
    engine = st.session_state.sql_executor._engines.get("_local")
    if engine is None:
        return False
    try:
        df = get_sample(label)
        if df is None:
            return False
        tname = safe_table_name(label)
        if tname in _existing_local_table_names() and not force:
            return False
        df.to_sql(tname, engine, if_exists="replace", index=False)
        _refresh_local_schema()
        return True
    except Exception as e:
        st.error(f"Failed to load sample: {e}")
        return False


def _has_local_tables() -> bool:
    """Check whether _local DuckDB has any user/sample tables."""
    conns = st.session_state.store.list_connections()
    for c in conns:
        if c.name == "_local" and c.schema_snapshot:
            real = [s for s in c.schema_snapshot if "table" in s and "error" not in s]
            if real:
                return True
    return False


def _get_event_loop():
    try:
        return asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        return loop


def _restore_scheduled_jobs(store: ConversationStore, jm):
    """Re-register job configs from DB with the APScheduler after restart."""
    configs = store.list_job_configs()
    for cfg in configs:
        try:
            jm.add_sql_job(
                job_id=cfg["id"],
                name=cfg["name"],
                cron_schedule=cfg.get("schedule", "0 * * * *"),
                connection_name=cfg.get("connection_name", "_local"),
                sql=cfg.get("sql", ""),
                target_table=cfg.get("target_table"),
            )
            logger.info("Restored job '%s' (%s)", cfg["name"], cfg["id"])
        except Exception as e:
            logger.warning("Failed to restore job '%s': %s", cfg["name"], e)


def _register_persisted_connections(store: ConversationStore, sql_executor: SQLExecutor):
    """Re-register every persisted (non-_local) connection into the SQL executor.

    Without this, connections restored from DuckDB on app restart are visible in
    the sidebar but raise "Connection 'X' not found" the moment the LLM tries to
    query them. Engines are session-scoped; this rebuilds them from stored URLs.
    """
    for conn in store.list_connections():
        if conn.name == "_local":
            continue  # already registered
        if conn.name in sql_executor._engines:
            continue  # idempotent
        try:
            normalized = ConnectionManager.normalize_url(conn.connection_string, conn.dialect)
            sql_executor.register_engine(conn.name, normalized, conn.dialect)
            logger.info("Restored connection '%s' (%s)", conn.name, conn.dialect)
        except Exception as e:
            logger.warning("Could not restore connection '%s': %s", conn.name, e)


def _register_connection_engine(name: str) -> bool:
    """Register a single persisted connection by name. Returns True on success."""
    store = st.session_state.store
    sql_executor = st.session_state.sql_executor
    conn = next((c for c in store.list_connections() if c.name == name), None)
    if not conn or conn.name == "_local":
        return False
    try:
        normalized = ConnectionManager.normalize_url(conn.connection_string, conn.dialect)
        sql_executor.register_engine(conn.name, normalized, conn.dialect)
        return True
    except Exception as e:
        logger.warning("Could not register connection '%s': %s", name, e)
        return False


def _atexit_cleanup():
    """Shut down background workers and close the store on process exit."""
    import logging

    logger = logging.getLogger(__name__)
    jm = st.session_state.get("job_manager")
    if jm is not None:
        try:
            jm.shutdown()
        except Exception as e:
            logger.warning("Error shutting down job manager: %s", e)
    store = st.session_state.get("store")
    if store is not None:
        try:
            store.close()
        except Exception as e:
            logger.warning("Error closing store: %s", e)


def init_session_state():
    import atexit

    if "atexit_registered" not in st.session_state:
        st.session_state.atexit_registered = True
        atexit.register(_atexit_cleanup)
    if "store" not in st.session_state:
        st.session_state.store = ConversationStore()
    store = st.session_state.store
    if "sql_executor" not in st.session_state:
        st.session_state.sql_executor = SQLExecutor()
        st.session_state.sql_executor.register_engine(
            "_local", f"duckdb:///{LOCAL_CACHE_DB}", "duckdb"
        )
        local_engine = st.session_state.sql_executor._engines["_local"]
        local_schema = discover_schema(LOCAL_CACHE_DB, "duckdb", engine=local_engine)
        local_conn = Connection(
            id="00000000-0000-0000-0000-000000000001",
            name="_local",
            dialect="duckdb",
            connection_string=f"duckdb:///{LOCAL_CACHE_DB}",
            schema_snapshot=local_schema if local_schema and "error" not in local_schema[0] else [],
        )
        store.add_connection(local_conn)
        _register_persisted_connections(store, st.session_state.sql_executor)
    if "plugin_registry" not in st.session_state:
        from pathlib import Path as _Path

        from query_desk.plugins import build_default_registry

        user_dir = _Path.home() / ".querydesk" / "plugins"
        user_dir.mkdir(parents=True, exist_ok=True)
        st.session_state.plugin_registry = build_default_registry(user_plugins_dir=user_dir)
    if "agent_router" not in st.session_state:
        st.session_state.agent_router = AgentRouter(
            st.session_state.sql_executor,
            store=store,
            plugin_registry=st.session_state.plugin_registry,
        )
    if "job_manager" not in st.session_state:
        try:
            jm = JobManager()
            st.session_state.job_manager = jm
            _restore_scheduled_jobs(store, jm)
        except Exception:
            st.session_state.job_manager = None

    convs = store.list_conversations()
    if not convs:
        conv = store.create_conversation("New Conversation")
        st.session_state.current_conversation_id = conv.id
    elif "current_conversation_id" not in st.session_state:
        st.session_state.current_conversation_id = convs[0].id

    if "last_df_by_conv" not in st.session_state:
        st.session_state.last_df_by_conv = {}
    if "last_sql_by_conv" not in st.session_state:
        st.session_state.last_sql_by_conv = {}
    if "last_conn_by_conv" not in st.session_state:
        st.session_state.last_conn_by_conv = {}
    if "show_chart_panel" not in st.session_state:
        st.session_state.show_chart_panel = False
    if "selected_chart_types" not in st.session_state:
        st.session_state.selected_chart_types = {}
    if "chart_config_by_conv" not in st.session_state:
        st.session_state.chart_config_by_conv = {}
    if "cancel_requested" not in st.session_state:
        st.session_state.cancel_requested = False
    if "sql_editor_open" not in st.session_state:
        st.session_state.sql_editor_open = False
    if "sql_editor_text" not in st.session_state:
        st.session_state.sql_editor_text = ""
    if "sql_editor_conn" not in st.session_state:
        st.session_state.sql_editor_conn = "_local"
    if "save_query_open" not in st.session_state:
        st.session_state.save_query_open = False
    if "save_query_sql" not in st.session_state:
        st.session_state.save_query_sql = ""
    if "save_query_conn" not in st.session_state:
        st.session_state.save_query_conn = "_local"
    if "export_path" not in st.session_state:
        _ensure_paths()
        st.session_state.export_path = str(Path.home() / ".querydesk" / "exports")
    if "stream_state" not in st.session_state:
        st.session_state.stream_state = None
    if "view_mode" not in st.session_state:
        st.session_state.view_mode = "chat"
    if "recent_files" not in st.session_state:
        st.session_state.recent_files = []
    if "query_history" not in st.session_state:
        st.session_state.query_history = {}  # conv_id -> [sql, ...]
    if "session_cost_usd" not in st.session_state:
        st.session_state.session_cost_usd = 0.0
    if "session_input_tokens" not in st.session_state:
        st.session_state.session_input_tokens = 0
    if "session_output_tokens" not in st.session_state:
        st.session_state.session_output_tokens = 0
    if "session_msg_count" not in st.session_state:
        st.session_state.session_msg_count = 0


_OLLAMA_CACHE_TTL_S = 30


def _ollama_models_cached() -> list[str] | None:
    """Return installed Ollama model names, cached for TTL seconds.

    Returns None if Ollama is not reachable. Cache prevents hitting Ollama
    on every chat message.
    """
    import time

    now = time.time()
    cached = st.session_state.get("ollama_cache")
    if cached and (now - cached["ts"]) < _OLLAMA_CACHE_TTL_S:
        return cached["models"]
    try:
        import ollama

        resp = ollama.Client().list()
        models = [m.model for m in getattr(resp, "models", [])]
    except Exception:
        models = None
    st.session_state["ollama_cache"] = {"ts": now, "models": models}
    return models


def _is_llm_configured(config: LLMProviderConfig | LLMModel | None) -> bool:
    if config is None:
        return False
    if config.provider_type == "ollama":
        if not config.model:
            return False
        models = _ollama_models_cached()
        if models is None:
            return False
        return config.model in models
    result = bool(config.api_key and config.model)
    if not result:
        logging.getLogger("query_desk").warning(
            "is_llm_configured=False for name=%r provider_type=%r model=%r api_key_present=%s",
            getattr(config, "name", "?"),
            config.provider_type,
            config.model,
            bool(config.api_key),
        )
    return result


def _show_llm_setup_guide(conv_id: str, store: ConversationStore):
    guide = """## ⚡ AI Model Required

QueryDesk needs an AI model to answer natural language questions. Add one in the **sidebar** → **AI Model** section.

### Option A: Local (Ollama)
1. Install [Ollama](https://ollama.com) if you haven't already
2. Pull a model: `ollama pull llama3.2`
3. In the sidebar → **AI Model** → **➕ Add / Edit Model** → pick **Ollama (local)**

### Option B: Cloud API
1. In the sidebar → **AI Model** → **➕ Add / Edit Model** → choose a preset (OpenAI, Groq, Anthropic, …)
2. Enter your API key and (optionally) override model name
3. Click 💾 Save — then click the model row to make it active

### 💡 Save as many models as you like
You can add multiple models and switch between them anytime. Click any saved model in the sidebar to activate it.

### While you wait
You can still use these commands:

| Command | What it does |
|---------|-------------|
| `/load path/to/file.csv` | Load CSV/Parquet into local DuckDB |
| `/sql SELECT ...` | Run raw SQL directly |
| `/help` | See all commands |
"""
    add_assistant_message(conv_id, guide, store=store)


def build_system_prompt(store: ConversationStore, prompt: str | None = None) -> str:
    from query_desk.data.suggestions import has_pii
    from query_desk.tools.context import compress_schema, schema_summary_line

    conns = store.list_connections()
    schema_blocks = []
    pii_warnings: list[str] = []
    for conn in conns:
        if conn.schema_snapshot:
            full_schema = conn.schema_snapshot
            compressed = compress_schema(full_schema, prompt)
            omitted = len(full_schema) - len(compressed)
            lines = [f"Connection '{conn.name}' ({conn.dialect}):"]
            if omitted > 0:
                lines.append(f"  {schema_summary_line(full_schema)}")
            for entry in compressed:
                if not isinstance(entry, dict) or "error" in entry:
                    continue
                table_name = entry.get("table", "?")
                row_count = entry.get("row_count", 0)
                cols_meta = entry.get("columns", [])
                pii_here = has_pii(cols_meta)
                if pii_here:
                    pii_warnings.append(
                        f"`{conn.name}.{table_name}` has PII columns: {', '.join(f'`{c}`' for c in pii_here)}"
                    )
                visible_cols = []
                for c in cols_meta:
                    name = c.get("name", "?")
                    ctype = c.get("type", "?")
                    nullable = " NOT NULL" if c.get("nullable") is False else ""
                    is_pii = any(p.lower() == name.lower() for p in pii_here) if pii_here else False
                    suffix = " [PII — do not echo verbatim]" if is_pii else ""
                    visible_cols.append(f"{name} ({ctype}{nullable}){suffix}")
                cols = ", ".join(visible_cols)
                parts = [f"  - {table_name} ({row_count} rows): [{cols}]"]

                pks = entry.get("primary_keys", [])
                if pks:
                    parts.append(f"    PK: {', '.join(f'`{c}`' for c in pks)}")

                fks = entry.get("foreign_keys", [])
                if fks:
                    fk_parts = []
                    for fk in fks:
                        cols = fk.get("columns", [])
                        ref_table = fk.get("referred_table", "")
                        ref_cols = fk.get("referred_columns", [])
                        if cols and ref_table:
                            fk_parts.append(
                                f"`{', '.join(cols)}` → `{ref_table}.{' ,'.join(ref_cols) or '?'}'`"
                            )
                    if fk_parts:
                        parts.append(f"    FK: {'; '.join(fk_parts)}")

                indexes = entry.get("indexes", [])
                if indexes:
                    idx_parts = []
                    for idx in indexes:
                        idx_name = idx.get("name") or "index"
                        idx_cols = idx.get("columns", [])
                        unique = "unique " if idx.get("unique") else ""
                        if idx_cols:
                            idx_parts.append(f"{unique}`{idx_name}`({', '.join(idx_cols)})")
                    if idx_parts:
                        parts.append(f"    IDX: {', '.join(idx_parts)}")

                sample = entry.get("sample")
                if sample:
                    parts.append(f"    Sample rows: {json.dumps(sample, cls=_SafeEncoder)}")

                lines.append("\n".join(parts))
            schema_blocks.append("\n".join(lines))
    schema_str = (
        "\n\n".join(schema_blocks) if schema_blocks else "No database connections configured."
    )
    pii_section = ""
    if pii_warnings:
        pii_section = (
            "\n## ⚠️ PII detected\n"
            + "\n".join(f"- {w}" for w in pii_warnings)
            + (
                "\nWhen querying PII columns, prefer aggregations (COUNT, AVG, COUNT DISTINCT) over "
                "echoing values. Never include raw PII values in chart labels or summaries."
            )
        )
    return f"""You are QueryDesk, an expert data analysis assistant. You help users explore their data through natural language.

## Connected Databases
{schema_str}
{pii_section}

## Available Tools
You have access to tools. Use them to fetch data, list schemas, and create charts. Emit tool calls directly via the tool-calling API when it is available. As a fallback, you may also emit tool calls in this exact XML format:

### Tool: run_sql
<function=run_sql>{{"connection": "name", "sql": "SELECT ... LIMIT 50"}}</function>

### Tool: list_tables
<function=list_tables>{{"connection": "name"}}</function>

### Tool: generate_chart
<function=generate_chart>{{}}</function>

### Tool: summarize
<function=summarize>{{"description": "what was queried"}}</function>

## ReAct Workflow
Follow this loop until the user's question is answered:
1. **Plan** — Decide which tables, columns, and joins are needed. If unsure about schema, call `list_tables` first.
2. **Act** — Call exactly one tool with precise parameters.
3. **Observe** — Read the tool result carefully.
4. **Reflect** — If the result answers the question, write a concise final answer with follow-up suggestions. If it does not, or if it contains an error or zero rows, diagnose the issue and call another tool to fix it.

## Error Handling & Retry
- If `run_sql` returns an error, analyze the error message, correct the SQL, and retry (fix table/column names, syntax, or joins).
- If `run_sql` returns zero rows unexpectedly, reconsider your query or the schema.
- Do not claim success if the data does not support it.

## RULES
- SELECT only. NEVER write DROP, DELETE, UPDATE, ALTER, INSERT, or TRUNCATE.
- Always LIMIT results to 50 rows unless the user asks for more.
- Show results as markdown tables.
- For PII columns, prefer aggregates; never echo raw values verbatim in summaries or chart labels.
- Be concise. No pleasantries.
"""


def get_llm_provider(config: LLMProviderConfig | LLMModel):
    if config.provider_type == "ollama":
        return OllamaProvider(model=config.model)
    elif config.provider_type == "anthropic":
        return AnthropicProvider(model=config.model, api_key=config.api_key or "")
    return OpenAICompatibleProvider(
        model=config.model,
        api_key=config.api_key or "",
        base_url=config.base_url or "https://api.openai.com/v1",
    )


_TOOL_TAG = re.compile(r"<(?:function|tool|tool_call)(?:=(\w+))?>", re.DOTALL)
_CLOSE_TAG = re.compile(r"</(?:function|tool|tool_call)>", re.DOTALL)
_CODEBLOCK_TOOL_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _find_balanced_json(text: str, start: int) -> tuple[int, int] | None:
    """Find a balanced {...} JSON object starting at or after ``start``.

    Returns (start_index, end_index_inclusive) of the outer object, or None
    if no balanced object can be found. Skips over characters until a ``{``
    is hit, then tracks brace depth. Handles nesting and ignores braces
    inside JSON string literals.
    """
    i = text.find("{", start)
    if i < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    j = i
    while j < len(text):
        ch = text[j]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i, j
        j += 1
    return None


def _find_enclosing_object(text: str, pos: int) -> tuple[int, int] | None:
    """Find the balanced JSON object that contains position ``pos``.

    Walks backwards from ``pos`` looking for an opening ``{``. Returns
    (open_index, close_index) of the outer object, or None.
    """
    # Walk back to the nearest ``{`` before ``pos``. Since the text is short
    # and we only have a handful of well-formed JSON objects, this heuristic
    # is sufficient.
    open_idx = text.rfind("{", 0, pos)
    if open_idx < 0:
        return None
    # Now scan forward from open_idx to find the matching close.
    depth = 0
    in_str = False
    escape = False
    j = open_idx
    while j < len(text):
        ch = text[j]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return open_idx, j
        j += 1
    return None


def _extract_tagged_json(text: str, pos: int) -> tuple[str | None, str | None]:
    """Extract tool name and balanced-JSON body from a <function=name> tag at pos."""
    open_m = _TOOL_TAG.match(text, pos)
    if not open_m:
        return None, None
    tool_name = open_m.group(1)
    start = open_m.end()
    close_m = _CLOSE_TAG.search(text, start)
    if not close_m:
        # No closing tag — preserve the tool name so the caller can decide.
        return tool_name, None
    body_start = start
    body_end = close_m.start()
    raw = text[body_start:body_end].strip()
    if not raw.startswith("{"):
        return tool_name, None
    pair = _find_balanced_json(raw, 0)
    if pair is None:
        return tool_name, None
    return tool_name, raw[pair[0] : pair[1] + 1]


def _iter_inline_tool_objects(text: str):
    """Yield balanced JSON objects that contain a ``"tool"`` key.

    Walks the text left-to-right, finding each balanced JSON object and
    yielding it if it parses to a dict with a ``"tool"`` field. Supports
    arbitrarily nested params (``{"tool":"x","params":{"y":1}}``).
    """
    pos = 0
    while pos < len(text):
        kw = text.find('"tool"', pos)
        if kw < 0:
            return
        # Find the balanced object that contains this ``"tool"`` key,
        # by walking backward to the enclosing ``{``.
        pair = _find_enclosing_object(text, kw)
        if pair is None:
            return
        s, e = pair
        candidate = text[s : e + 1]
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            pos = kw + len('"tool"')
            continue
        # Only yield if obj actually has a "tool" key
        if isinstance(obj, dict) and "tool" in obj:
            yield s, e, obj
            pos = e + 1
        else:
            # Not a tool call (probably an unrelated JSON whose nested
            # content happened to mention "tool" elsewhere). Skip past
            # the occurrence and keep scanning.
            pos = kw + len('"tool"')


def _extract_tool_calls(text: str) -> list[dict]:
    """Extract tool-call dicts from model text.

    Supports three formats:
    1. Tagged — ``<function=name>{...}</function>``
    2. Code-block — ````json { "tool": ..., "params": ... } ````
    3. Inline — any balanced JSON object containing a ``"tool"`` key.
    """
    seen = set()
    calls = []

    # 1. Tagged
    pos = 0
    while True:
        match = _TOOL_TAG.search(text, pos)
        if not match:
            break
        tool_name, json_str = _extract_tagged_json(text, match.start())
        if json_str:
            try:
                params = json.loads(json_str)
            except json.JSONDecodeError:
                # Malformed JSON in tag → skip the call entirely
                pos = match.end()
                continue
            if not tool_name and isinstance(params, dict):
                tool_name = params.get("tool") or params.get("name", "")
            if tool_name and isinstance(params, dict):
                key = (tool_name, json.dumps(params, sort_keys=True))
                if key not in seen:
                    seen.add(key)
                    calls.append({"tool": tool_name, "params": params})
        pos = match.end()

    # 2. Code-block
    for match in _CODEBLOCK_TOOL_RE.finditer(text):
        try:
            obj = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        tn = obj.get("tool") or obj.get("name", "")
        if not tn:
            continue
        params = obj.get("params", {})
        if not isinstance(params, dict):
            continue
        key = (tn, json.dumps(params, sort_keys=True))
        if key not in seen:
            seen.add(key)
            calls.append({"tool": tn, "params": params})

    # 3. Inline (handles nested JSON)
    for _, _, obj in _iter_inline_tool_objects(text):
        tn = obj.get("tool") or obj.get("name", "")
        if not tn:
            continue
        params = obj.get("params", {})
        if not isinstance(params, dict):
            continue
        key = (tn, json.dumps(params, sort_keys=True))
        if key not in seen:
            seen.add(key)
            calls.append({"tool": tn, "params": params})

    return calls


class _SafeEncoder(json.JSONEncoder):
    def default(self, o):
        try:
            return str(o)
        except Exception:
            return None


def _safe_json(val: Any, maxlen: int | None = None) -> str:
    s = json.dumps(val, cls=_SafeEncoder)
    if maxlen:
        s = s[:maxlen]
    return s


def _exec_tool(
    tool_name: str, params: dict, agent: AgentRouter, conv_id: str, store: ConversationStore
) -> dict:
    if st.session_state.get("cancel_requested", False):
        return {"success": False, "error": "Cancelled"}
    agent.conversation_id = conv_id
    result = agent.execute_tool(tool_name, params)
    tc = ToolCall(tool=tool_name, params=params, result_summary=_safe_json(result, 300))
    add_assistant_message(conv_id, content=None, tool_calls=[tc], store=store)
    add_tool_message(conv_id, _safe_json(result), store=store)
    if tool_name == "run_sql" and result.get("success"):
        df = pd.DataFrame(result.get("rows", []), columns=result.get("columns", []))
        _set_last(df, params.get("sql", ""), conv_id, params.get("connection"))
        if params.get("sql"):
            _record_query(params["sql"], conv_id)
    return result


def _run_stream(provider, messages, tools, temperature, max_tokens, on_text=None):
    loop = _get_event_loop()
    gen = provider.stream_chat(
        messages, tools=tools, temperature=temperature, max_tokens=max_tokens
    )
    result = StreamResult()
    logger.info(
        "Starting LLM stream  model=%s  msgs=%d  tools=%d",
        provider.model,
        len(messages),
        len(tools) if tools else 0,
    )
    while True:
        if st.session_state.cancel_requested:
            logger.info("LLM stream cancelled by user")
            break
        try:
            chunk = loop.run_until_complete(gen.__anext__())
            if isinstance(chunk, TextChunk):
                result.text += chunk.content
                logger.debug("LLM chunk: %.100s", chunk.content)
                if on_text:
                    on_text(chunk.content, result.text)
            elif isinstance(chunk, ToolCallChunk):
                try:
                    params = json.loads(chunk.arguments)
                except json.JSONDecodeError:
                    params = {}
                result.tool_calls.append(ToolCall(id=chunk.id, tool=chunk.name, params=params))
                logger.info("Native tool call: %s(%s)", chunk.name, chunk.arguments[:100])
        except StopAsyncIteration:
            logger.info(
                "LLM stream complete (total %d chars, %d tool calls)",
                len(result.text),
                len(result.tool_calls),
            )
            break
        except Exception as e:
            logger.error("LLM stream error: %s", e, exc_info=True)
            # Re-raise LLMProviderError so the caller can surface it as an error,
            # not stream it into the assistant message.
            if isinstance(e, LLMProviderError):
                raise
            # Non-provider errors (e.g. event loop issues) — surface inline.
            if on_text:
                on_text(f"\n\n> {e}", result.text + f"\n\n> {e}")
            break
    return result


class StreamResult:
    def __init__(self):
        self.text = ""
        self.tool_calls: list[ToolCall] = []


def _export_dependency_error(fmt: str) -> str | None:
    """Return a user-facing dependency error for formats with optional exporters."""
    optional_deps = {
        "excel": ("openpyxl", "Install `openpyxl` to enable Excel export."),
        "parquet": ("pyarrow", "Install `pyarrow` to enable Parquet export."),
    }
    dep_info = optional_deps.get(fmt)
    if dep_info is None:
        return None
    module_name, message = dep_info
    if importlib.util.find_spec(module_name) is None:
        return message
    return None


def _export_dataframe(df: pd.DataFrame, fmt: str) -> tuple[bytes, str, str]:
    """Serialize a DataFrame to the requested format. Returns (bytes, filename, mime)."""
    dependency_error = _export_dependency_error(fmt)
    if dependency_error:
        raise RuntimeError(dependency_error)
    if fmt == "csv":
        return df.to_csv(index=False).encode("utf-8"), "results.csv", "text/csv"
    if fmt == "parquet":
        import pyarrow as pa
        import pyarrow.parquet as pq

        table = pa.Table.from_pandas(df)
        buf = pa.BufferOutputStream()
        pq.write_table(table, buf)
        return buf.getvalue().to_pybytes(), "results.parquet", "application/octet-stream"
    if fmt == "excel":
        import io

        buf = io.BytesIO()
        df.to_excel(buf, index=False, engine="openpyxl")
        return (
            buf.getvalue(),
            "results.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    if fmt == "json":
        return (
            df.to_json(orient="records", indent=2).encode("utf-8"),
            "results.json",
            "application/json",
        )
    if fmt == "markdown":
        return df.to_markdown(index=False).encode("utf-8"), "results.md", "text/markdown"
    raise ValueError(f"Unsupported export format: {fmt}")


def render_dataframe_toolbar(df: pd.DataFrame, sql: str | None, connection: str | None = None):
    st.markdown("---")
    export_formats = [
        ("csv", "CSV"),
        ("parquet", "Parquet"),
        ("excel", "Excel"),
        ("json", "JSON"),
        ("markdown", "Markdown"),
    ]
    cols = st.columns(4)
    with cols[0]:
        with st.popover("📋 Copy", width="stretch"):
            csv_text = df.to_csv(index=False)
            st.code(csv_text, language="text")
            st.caption("Use the copy icon above the code block.")
    with cols[1]:
        with st.popover("📤 Export", width="stretch"):
            st.markdown("**Download**")
            unavailable_formats: list[str] = []
            available_formats: list[str] = []
            for fmt, label in export_formats:
                dependency_error = _export_dependency_error(fmt)
                if dependency_error:
                    unavailable_formats.append(label)
                    data, fname, mime = b"", f"results.{fmt}", "application/octet-stream"
                else:
                    available_formats.append(fmt)
                    data, fname, mime = _export_dataframe(df, fmt)
                st.download_button(
                    label,
                    data,
                    fname,
                    mime,
                    width="stretch",
                    key=f"dl_{fmt}",
                    disabled=dependency_error is not None,
                    help=dependency_error,
                )
            st.markdown("**Save to disk**")
            if unavailable_formats:
                st.caption(
                    "Unavailable in this environment: " + ", ".join(unavailable_formats)
                )
            if available_formats:
                fmt_sel = st.selectbox("Format", available_formats, key="export_format_sel")
            else:
                fmt_sel = None
                st.info("No export formats are currently available.")
            if fmt_sel and secondary("💾 Save file", key="save_export_btn"):
                data, ext, _ = _export_dataframe(df, fmt_sel)
                path = (
                    f"{st.session_state.export_path}/query_{uuid.uuid4().hex}.{ext.split('.')[-1]}"
                )
                with open(path, "wb") as f:
                    f.write(data)
                st.toast(f"Saved → {path}", icon="✅")
    with cols[2]:
        if secondary("🎨 Chart", key="show_chart_btn"):
            st.session_state.show_chart_panel = not st.session_state.get("show_chart_panel", False)
            st.rerun()
    with cols[3]:
        with st.popover("⚙️ Actions", width="stretch"):
            if sql:
                st.markdown("**Save Query**")
                sq_name = st.text_input(
                    "Name",
                    value="",
                    key="save_query_name_input",
                    placeholder="e.g. Monthly revenue",
                )
                sq_tags = st.text_input(
                    "Tags", value="", key="save_query_tags_input", placeholder="comma separated"
                )
                if primary("⭐ Save to library", key="save_query_confirm"):
                    if sq_name.strip():
                        store = st.session_state.store
                        store.add_saved_query(
                            query_id=str(uuid.uuid4()),
                            conversation_id=st.session_state.current_conversation_id,
                            name=sq_name.strip(),
                            sql=sql,
                            connection=connection or "_local",
                            tags=sq_tags.strip() or None,
                        )
                        st.toast(f"Saved query '{sq_name.strip()}'", icon="⭐")
                st.divider()
                if secondary("✏️ Edit SQL", key="edit_sql_btn"):
                    st.session_state.sql_editor_open = not st.session_state.sql_editor_open
                    st.session_state.sql_editor_text = sql
                    st.session_state.sql_editor_conn = connection or "_local"
                    st.rerun()
            else:
                st.caption("No SQL to save or edit.")

    if st.session_state.get("sql_editor_open") and sql:
        with st.container(border=True):
            st.text_area(
                "SQL", value=st.session_state.sql_editor_text, key="sql_editor_input", height=100
            )
            conns = st.session_state.store.list_connections()
            conn_names = [c.name for c in conns]
            default_idx = (
                conn_names.index(st.session_state.sql_editor_conn)
                if st.session_state.sql_editor_conn in conn_names
                else (
                    conn_names.index(st.session_state.get("active_connection", conn_names[0]))
                    if st.session_state.get("active_connection") in conn_names
                    else 0
                )
            )
            sel_conn = st.selectbox(
                "Connection",
                conn_names,
                index=default_idx,
                key="sql_editor_conn_sel",
            )
            st.session_state.sql_editor_conn = sel_conn
            cols2 = st.columns(4)
            with cols2[0]:
                if primary("▶️ Run", key="sql_run_btn"):
                    _execute_sql_editor(
                        sel_conn,
                        st.session_state.sql_editor_text,
                        st.session_state.current_conversation_id,
                    )
            with cols2[1]:
                if secondary("✕ Close", key="sql_editor_close"):
                    st.session_state.sql_editor_open = False
                    st.rerun()


def _execute_sql_editor(conn_name: str, sql: str, conv_id: str):
    if not sql.strip():
        st.toast("SQL query is empty", icon="⚠️")
        return
    store = st.session_state.store
    agent = st.session_state.agent_router
    agent.conversation_id = conv_id
    agent.clear_results()
    result = agent.execute_tool("run_sql", {"connection": conn_name, "sql": sql})
    if result.get("success"):
        df = pd.DataFrame(result["rows"], columns=result["columns"])
        _set_last(df, sql, conv_id, conn_name)
        _record_query(sql, conv_id)
        suggestions = suggest_followups(df)
        sug_str = "\n".join(f"- `{s}`" for s in suggestions[:3])
        add_assistant_message(
            conv_id,
            f"✏️ **Edited query** — **{result['row_count']:,} rows** × {len(result['columns'])} columns\n\n```sql\n{sql}\n```\n\n**Try next:**\n{sug_str}",
            store=store,
        )
        st.toast(f"{result['row_count']:,} rows returned", icon="✅")
    else:
        err = result.get("error", "Query failed")
        target = next((c for c in store.list_connections() if c.name == conn_name), None)
        schema = target.schema_snapshot if target else None
        hint = explain_error(err, schema)
        add_assistant_message(
            conv_id,
            f"❌ **{err}**\n\n```sql\n{sql}\n```\n\n{hint}"
            if hint
            else f"❌ {err}\n\n```sql\n{sql}\n```",
            store=store,
        )
        st.error(err)
    st.rerun()


def render_chart_controls(df: pd.DataFrame, conv_id: str):
    """Render the full chart editor panel for the current result."""
    if not st.session_state.get("show_chart_panel", False):
        return

    cfg = st.session_state.chart_config_by_conv.get(conv_id, ChartConfig(chart_type="auto"))
    if isinstance(cfg, dict):
        cfg = ChartConfig.from_dict(cfg)

    types = infer_types(df)
    numeric_cols = [c for c, t in types.items() if t == "numeric"]
    categorical_cols = [c for c, t in types.items() if t in {"categorical", "string"}]
    all_cols = [""] + list(df.columns)
    agg_options = ["none", "sum", "avg", "count", "min", "max"]
    chart_types = ["auto", "line", "bar", "pie", "scatter", "histogram", "heatmap"]

    with st.container(border=True):
        st.markdown("#### Chart Editor")
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            cfg.chart_type = st.selectbox(
                "Chart type",
                chart_types,
                index=chart_types.index(cfg.chart_type),
                key=f"chart_type_{conv_id}",
            )
        with c2:
            cfg.x = st.selectbox(
                "X / category",
                all_cols,
                index=all_cols.index(cfg.x) if cfg.x in all_cols else 0,
                key=f"chart_x_{conv_id}",
            )
        with c3:
            cfg.y = st.selectbox(
                "Y / value",
                all_cols,
                index=all_cols.index(cfg.y) if cfg.y in all_cols else 0,
                key=f"chart_y_{conv_id}",
            )
        with c4:
            cfg.agg = st.selectbox(
                "Aggregation",
                agg_options,
                index=agg_options.index(cfg.agg),
                key=f"chart_agg_{conv_id}",
            )

        c5, c6, c7 = st.columns(3)
        with c5:
            color_options = [""] + (
                categorical_cols if cfg.chart_type in {"line", "bar", "scatter"} else all_cols[1:]
            )
            current_color = cfg.color if cfg.color in color_options else ""
            cfg.color = st.selectbox(
                "Color",
                color_options,
                index=color_options.index(current_color),
                key=f"chart_color_{conv_id}",
            )
        with c6:
            size_options = [""] + numeric_cols
            current_size = cfg.size if cfg.size in size_options else ""
            cfg.size = st.selectbox(
                "Size (scatter)",
                size_options,
                index=size_options.index(current_size),
                key=f"chart_size_{conv_id}",
            )
        with c7:
            cfg.title = st.text_input("Title", value=cfg.title or "", key=f"chart_title_{conv_id}")

        c8, c9 = st.columns(2)
        with c8:
            cfg.xlabel = st.text_input(
                "X-axis label", value=cfg.xlabel or "", key=f"chart_xlabel_{conv_id}"
            )
        with c9:
            cfg.ylabel = st.text_input(
                "Y-axis label", value=cfg.ylabel or "", key=f"chart_ylabel_{conv_id}"
            )

    st.session_state.chart_config_by_conv[conv_id] = cfg.to_dict()

    fig = build_chart(df, cfg)
    if fig:
        st.plotly_chart(fig, width="stretch", key=f"plot_{conv_id}")
        pin_cols = st.columns([1, 3])
        with pin_cols[0]:
            if secondary("📌 Pin", key=f"pin_{conv_id}", help="Save this chart to the gallery"):
                last_sql = st.session_state.last_sql_by_conv.get(conv_id, "")
                chart = ChartGallery(
                    conversation_id=conv_id,
                    title=cfg.title
                    or f"{cfg.chart_type} chart · {datetime.now().strftime('%H:%M')}",
                    plotly_json=fig.to_json(),
                    source_sql=last_sql,
                )
                st.session_state.store.save_chart(chart)
                st.toast("📌 Chart pinned to gallery", icon="✅")
    else:
        st.info("Not enough data for the current chart configuration")


def _clean_text(text: str) -> str:
    return re.sub(r"<function=\w+>.*?(</function>|$)", "", text, flags=re.DOTALL).strip()


def handle_prompt(
    prompt: str,
    conv_id: str,
    store: ConversationStore,
    llm_config: LLMProviderConfig | LLMModel | None,
):
    add_user_message(conv_id, prompt, store)
    try:
        if prompt.startswith("/"):
            _handle_command(prompt, conv_id, store)
        elif not _is_llm_configured(llm_config):
            # DIAG: capture why configuration check failed
            cfg_desc = "None" if llm_config is None else (
                f"name={getattr(llm_config,'name','?')!r} "
                f"provider_type={getattr(llm_config,'provider_type','?')!r} "
                f"model={getattr(llm_config,'model','?')!r} "
                f"api_key_len={len(getattr(llm_config,'api_key','') or '')}"
            )
            logging.getLogger("query_desk").error(
                "LLM_NOT_CONFIGURED: active_model=[%s]", cfg_desc
            )
            _show_llm_setup_guide(conv_id, store)
        else:
            _handle_llm_query(prompt, conv_id, store, llm_config)
    except Exception as e:
        _log_crash(e, {"prompt": prompt, "conversation_id": conv_id})
        add_assistant_message(
            conv_id,
            f"⚠️ **Error processing your request:** `{type(e).__name__}: {e}`\n\n"
            "This has been logged. Try rephrasing your question, or use `/clear` to reset.",
            store=store,
        )
    st.rerun()


def add_user_message(conv_id: str, content: str, store: ConversationStore):
    msg = Message(conversation_id=conv_id, role=MessageRole.user, content=content)
    store.add_message(msg)
    conv = store.get_conversation(conv_id)
    if conv and conv.title in ("New Conversation", "Welcome to QueryDesk"):
        title_seed = content.strip()
        if title_seed.startswith("/"):
            parts = title_seed[1:].split(maxsplit=1)
            if len(parts) > 1 and parts[1].strip():
                title_seed = parts[1].strip()
            else:
                title_seed = None
        if title_seed:
            title_seed = title_seed.replace("\n", " ").strip()
            title_seed = re.sub(r"\s+", " ", title_seed)
            if title_seed.startswith("~") or title_seed.startswith("/"):
                title_seed = Path(title_seed).name or title_seed
            if title_seed and len(title_seed) >= 3:
                store.update_conversation_title(conv_id, title_seed[:60])


def _handle_command(prompt: str, conv_id: str, store: ConversationStore):
    parts = prompt[1:].strip().split(maxsplit=1)
    cmd = parts[0].lower() if parts else ""
    args = parts[1] if len(parts) > 1 else ""

    if cmd in ("clear", "c"):
        store.delete_messages(conv_id)
        _reset_per_conversation_state(conv_id)
    elif cmd in ("help", "h", "?"):
        add_assistant_message(
            conv_id,
            """\
**Commands**

| Command | Description |
|---------|-------------|
| `/help` | Show this help |
| `/clear` | Clear conversation |
| `/new` | New conversation |
| `/sql <query>` or `/sql conn: <query>` | Run SQL |
| `/load <path>` | Load CSV/Parquet into DuckDB |
| `/export` | Export last results |\
""",
            store=store,
        )
    elif cmd in ("new", "n"):
        conv = store.create_conversation()
        st.session_state.current_conversation_id = conv.id
        _reset_per_conversation_state(conv.id)
    elif cmd == "sql":
        conns = store.list_connections()
        if not conns:
            add_assistant_message(
                conv_id, "No connections. Add one in the sidebar first.", store=store
            )
            return
        conn_name = st.session_state.get("active_connection", conns[0].name)
        sql = args.strip()
        m = re.match(r"^([\w\-]+)\s*:\s*(.*)$", sql, re.DOTALL)
        if m and m.group(1) in {c.name for c in conns}:
            conn_name = m.group(1)
            sql = m.group(2).strip()
        if not sql:
            add_assistant_message(
                conv_id,
                "**Usage:** `/sql <query>` or `/sql <connection>: <query>`",
                store=store,
            )
            return
        agent = st.session_state.agent_router
        agent.conversation_id = conv_id
        agent.clear_results()
        result = agent.execute_tool("run_sql", {"connection": conn_name, "sql": sql})
        if result.get("success"):
            df = pd.DataFrame(result["rows"], columns=result["columns"])
            _set_last(df, sql, conv_id, conn_name)
            _record_query(sql, conv_id)
            suggestions = suggest_followups(df)
            sug_str = "\n".join(f"- `{s}`" for s in suggestions[:3])
            add_assistant_message(
                conv_id,
                f"✅ **{result['row_count']:,} rows** × {len(result['columns'])} columns on `{conn_name}`\n\n```sql\n{sql}\n```\n\n**Try next:**\n{sug_str}",
                store=store,
            )
        else:
            err = result.get("error", "Query failed")
            target = next((c for c in conns if c.name == conn_name), None)
            schema = target.schema_snapshot if target else None
            hint = explain_error(err, schema)
            add_assistant_message(
                conv_id,
                f"❌ **{err}**\n\n```sql\n{sql}\n```\n\n{hint}"
                if hint
                else f"❌ {err}\n\n```sql\n{sql}\n```",
                store=store,
            )
    elif cmd == "load":
        path = args.strip()
        if not path:
            add_assistant_message(
                conv_id,
                "**Usage:**\n- `/load <path/to/file.csv>`\n- `/load ~/Downloads/data.csv` (tilde supported)\n- Use the file uploader in the sidebar",
                store=store,
            )
            return
        path = str(Path(path).expanduser().resolve())
        if not Path(path).exists():
            add_assistant_message(
                conv_id,
                f"❌ File not found: `{path}`\n\nTry an absolute path, a `~/...` path, or use the sidebar file uploader.",
                store=store,
            )
            return
        try:
            ext = Path(path).suffix.lower()
            if ext == ".csv":
                df = pd.read_csv(path)
            elif ext in (".parquet", ".pq"):
                df = pd.read_parquet(path)
            else:
                add_assistant_message(
                    conv_id, "❌ Unsupported format. Use `.csv` or `.parquet`.", store=store
                )
                return
            table_name = Path(path).stem.replace(" ", "_").replace("-", "_")
            table_name = re.sub(r"[^a-zA-Z0-9_]", "", table_name) or "loaded_table"
            conns = store.list_connections()
            existing_names = set()
            for c in conns:
                if c.schema_snapshot:
                    existing_names.update(s.get("table") for s in c.schema_snapshot if "table" in s)
            if table_name in existing_names:
                table_name = f"{table_name}_{uuid.uuid4().hex[:4]}"

            duck = st.session_state.sql_executor._engines.get("_local")
            if duck:
                df.to_sql(table_name, duck, if_exists="replace", index=False)
            _set_last(df, f"SELECT * FROM {table_name}", conv_id, "_local")
            if path not in st.session_state.recent_files:
                st.session_state.recent_files.insert(0, path)
                st.session_state.recent_files = st.session_state.recent_files[:10]

            pii_cols = has_pii([{"name": c} for c in df.columns])
            pii_warn = ""
            if pii_cols:
                pii_warn = f"\n\n⚠️ **PII detected:** {', '.join(f'`{c}`' for c in pii_cols)} — handle with care."

            suggestions = suggest_followups(df, table_name)
            sug_str = "\n".join(f"- `{s}`" for s in suggestions[:3])
            add_assistant_message(
                conv_id,
                f"📂 Loaded **{path}** → `{table_name}`  \n**{len(df):,}** rows × **{len(df.columns)}** columns{pii_warn}\n\n**Try asking:**\n{sug_str}",
                store=store,
            )
            _refresh_local_schema()
        except Exception as e:
            add_assistant_message(conv_id, f"❌ Error loading file: {e}", store=store)
    elif cmd == "export":
        last_df, _, _ = _get_last(conv_id)
        if last_df is not None:
            path = f"{st.session_state.export_path}/query_{uuid.uuid4().hex}.csv"
            last_df.to_csv(path, index=False)
            add_assistant_message(
                conv_id, f"📤 Exported {len(last_df):,} rows → `{path}`", store=store
            )
        else:
            add_assistant_message(conv_id, "No results to export. Run a query first.", store=store)


def build_messages_for_llm(
    conv_id: str, store: ConversationStore, system_prompt: str
) -> list[dict]:
    from query_desk.tools.context import truncate_messages

    msgs = [{"role": "system", "content": system_prompt}]
    recent = store.get_messages(conv_id)
    recent = truncate_messages(recent)
    for m in recent:
        if m.role == MessageRole.assistant and m.tool_calls:
            entry: dict = {"role": "assistant", "content": m.content or ""}
            tcs = []
            for tc in m.tool_calls:
                tcs.append(
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.tool, "arguments": json.dumps(tc.params)},
                    }
                )
            entry["tool_calls"] = tcs
            msgs.append(entry)
        elif m.role == MessageRole.tool:
            msgs.append(
                {
                    "role": "tool",
                    "tool_call_id": m.tool_call_id or "call_0",
                    "content": (m.content or "")[:2000],
                }
            )
        else:
            msgs.append({"role": m.role.value, "content": m.content or ""})
    return msgs


def _execute_native_tool_call(
    tc: ToolCall, agent: AgentRouter, conv_id: str, store: ConversationStore
) -> dict:
    """Run a single native tool call, persist the result, and update the ToolCall summary."""
    agent.conversation_id = conv_id
    try:
        result = agent.execute_tool(tc.tool, tc.params)
    except Exception as e:
        _log_crash(e, {"tool": tc.tool, "params": str(tc.params)[:200], "conversation_id": conv_id})
        result = {
            "success": False,
            "error": f"Tool '{tc.tool}' crashed: {type(e).__name__}: {e}",
        }

    # Intercept supervised-plugin pending state before persisting a tool
    # result, so the UI can show Approve/Reject instead of "success".
    if result.get("pending_approval"):
        st.session_state["pending_action"] = {
            "tool_call_id": tc.id,
            "tool": result.get("tool", tc.tool),
            "params": result.get("params", tc.params),
        }
        # Persist a placeholder assistant message that names the plugin so
        # the chat canvas shows the in-flight action.
        add_assistant_message(
            conv_id,
            f"⏳ Awaiting approval for supervised plugin `{tc.tool}`…",
            tool_calls=[ToolCall(id=tc.id, tool=tc.tool, params=tc.params, result_summary="pending")],
            store=store,
        )
        return {"tool": tc.tool, "params": tc.params, "pending_approval": True, **result}

    tc.result_summary = _safe_json(result, 300)
    add_tool_message(conv_id, _safe_json(result), store=store, tool_call_id=tc.id)
    if tc.tool == "run_sql" and result.get("success"):
        df = pd.DataFrame(result.get("rows", []), columns=result.get("columns", []))
        _set_last(df, tc.params.get("sql", ""), conv_id, tc.params.get("connection"))
        if tc.params.get("sql"):
            _record_query(tc.params["sql"], conv_id)
        # Update header telemetry from the latest successful SQL run
        try:
            st.session_state.last_turn_telemetry = {
                "sql_ms": int(result.get("duration_ms", 0) or 0),
                "rows": int(result.get("row_count", len(df)) or 0),
                "cost": float(st.session_state.pop("_last_turn_cost", 0.0) or 0.0),
            }
        except Exception:
            pass
    # Track python_transform executions so the UI can highlight them.
    if tc.tool == "python_transform" and result.get("success"):
        st.session_state.setdefault("code_executed_log", []).append(
            {
                "code": tc.params.get("code", ""),
                "stdout": result.get("stdout", ""),
                "result_type": result.get("result_type", "none"),
            }
        )
    # Enrich result with tool metadata so the reflection loop can verify/retry
    return {"tool": tc.tool, "params": tc.params, **result}


def _verify_result(prompt: str, result: dict, df: pd.DataFrame | None) -> list[str]:
    """Lightweight heuristic verification of whether a query result answers the user.

    Returns a list of issue strings to include in the reflection prompt.
    """
    issues: list[str] = []
    if not result.get("success"):
        return issues  # error handling is covered separately
    if df is None or df.empty:
        issues.append("The query returned zero rows. Consider a broader query or check the schema.")
        return issues

    prompt_lower = prompt.lower()
    ct = infer_types(df)
    has_temporal = any(t == "datetime" for t in ct.values())
    has_numeric = any(t == "numeric" for t in ct.values())
    has_categorical = any(t == "categorical" for t in ct.values())

    time_keywords = ["month", "week", "day", "year", "trend", "over time", "daily", "monthly"]
    if any(kw in prompt_lower for kw in time_keywords) and not has_temporal:
        issues.append("The user asked about time, but the result has no date/datetime column.")

    agg_keywords = ["total", "sum", "average", "avg", "count", "revenue", "sales", "amount"]
    if any(kw in prompt_lower for kw in agg_keywords) and not has_numeric:
        issues.append("The user asked for a numeric measure, but the result has no numeric column.")

    if "by" in prompt_lower and not has_categorical and not has_temporal:
        issues.append(
            "The user asked for a breakdown, but the result has no categorical or temporal column."
        )

    return issues


def _reflect_and_continue(
    prompt: str,
    tool_results: list[dict],
    agent: AgentRouter,
    conv_id: str,
    store: ConversationStore,
    llm: Any,
    llm_config: LLMProviderConfig | LLMModel,
    system_prompt: str,
    response_placeholder: Any,
    status: Any,
) -> int:
    """ReAct loop: ask the model to reflect on tool results and execute any new tool calls.

    Returns the number of additional tool calls executed.
    """
    extra_tools = 0
    last_sql = {
        result["tool"]: result.get("params", {}).get("sql", "")
        for result in tool_results
        if result.get("tool") == "run_sql"
    }
    for _round in range(5):
        if st.session_state.cancel_requested:
            break

        error_notes = [f"- {r.get('error')}" for r in tool_results if not r.get("success")]
        empty_notes = [
            "- Query returned 0 rows"
            for r in tool_results
            if r.get("success") and r.get("row_count") == 0
        ]

        # Lightweight verification: does the latest result actually answer the user's question?
        verify_notes: list[str] = []
        for r in tool_results:
            if r.get("tool") == "run_sql" and r.get("success"):
                df = pd.DataFrame(r.get("rows", []), columns=r.get("columns", []))
                verify_notes.extend(_verify_result(prompt, r, df))

        reflection = (
            "You have already used tools to gather information. Review the tool results above. "
            "If they fully answer the user's question, write a concise final answer and suggest next steps. "
            "If they do not, decide what additional tool call is needed and emit it. "
            "If a tool failed or returned zero rows, fix the underlying problem and retry."
        )
        if error_notes:
            reflection += (
                "\n\nSome tool calls failed — diagnose and retry if needed:\n"
                + "\n".join(error_notes)
            )
        if empty_notes:
            reflection += "\n\nSome queries returned zero rows — reconsider the query or schema."
        if verify_notes:
            reflection += "\n\nVerification notes — address these if relevant:\n" + "\n".join(
                f"- {n}" for n in verify_notes
            )

        status.update(
            label=f"Round {_round + 1}/5 · reflecting on {len(tool_results)} result(s)",
            state="running",
        )
        msgs2 = build_messages_for_llm(conv_id, store, system_prompt)
        msgs2.append({"role": "user", "content": reflection})

        synthesis = ""

        def _on_text(delta, full):
            nonlocal synthesis
            synthesis = full
            response_placeholder.markdown(full + "▌")

        result = _run_stream(
            llm,
            msgs2,
            agent.get_tool_definitions(),
            llm_config.temperature,
            llm_config.max_tokens,
            on_text=_on_text,
        )
        synthesis = _clean_text(synthesis or result.text) or ""

        # Fallback: some local models may emit tool calls as text tags even when tools are provided.
        if not result.tool_calls and synthesis:
            parsed = _extract_tool_calls(synthesis)
            for p in parsed:
                result.tool_calls.append(ToolCall(tool=p["tool"], params=p["params"]))

        if st.session_state.cancel_requested:
            break

        if synthesis:
            response_placeholder.markdown(synthesis)

        if synthesis or result.tool_calls:
            round_message = add_assistant_message(
                conv_id,
                synthesis or None,
                tool_calls=result.tool_calls or None,
                store=store,
            )
            if result.tool_calls:
                st.session_state.setdefault("tool_call_rounds", {})[
                    round_message.id
                ] = _round + 1

        for tc in result.tool_calls:
            if st.session_state.cancel_requested:
                break
            status.update(
                label=f"Round {_round + 1}/5 · running {tc.tool}…",
                state="running",
            )
            new_sql = tc.params.get("sql", "")
            if tc.tool == "run_sql" and tc.tool in last_sql and new_sql != last_sql[tc.tool]:
                response_placeholder.code(
                    _sql_diff(last_sql[tc.tool], new_sql), language="diff"
                )
            res = _execute_native_tool_call(tc, agent, conv_id, store)
            if tc.tool == "run_sql":
                last_sql[tc.tool] = new_sql
            tool_results.append(res)
            extra_tools += 1

        if not result.tool_calls:
            break

    return extra_tools


def _handle_llm_query(
    prompt: str, conv_id: str, store: ConversationStore, llm_config: LLMProviderConfig | LLMModel
):
    if st.session_state.cancel_requested:
        st.session_state.cancel_requested = False
        st.info("Previous response was cancelled. Send a new message.")
        return

    st.session_state.cancel_requested = False
    st.session_state.stream_state = conv_id
    agent = st.session_state.agent_router

    with st.chat_message("assistant"):
        model_label = (
            getattr(llm_config, "name", None) or f"{llm_config.provider_type}:{llm_config.model}"
        )
        with st.status(f"🤖 {model_label} thinking…", expanded=True) as status:
            try:
                llm = get_llm_provider(llm_config)
                # Stamp last_used_at on the model record for sidebar display
                if isinstance(llm_config, LLMModel):
                    store.touch_llm_model(llm_config.id)
                # F8: LLM rate limiting — guard against runaway agent loops
                allowed, retry_in = st.session_state.sql_executor.rate_limiter.check_llm()
                if not allowed:
                    status.update(label="Rate limited", state="error")
                    msg = f"⏳ LLM request rate limit reached. Please retry in {retry_in:.0f}s."
                    st.warning(msg)
                    add_assistant_message(conv_id, msg, store=store)
                    return

                system_prompt = build_system_prompt(store, prompt=prompt)
                msgs = build_messages_for_llm(conv_id, store, system_prompt)
                response_placeholder = st.empty()
                status.update(label="Generating response…")

                def _on_text(delta, full):
                    response_placeholder.markdown(full + "▌")

                result = _run_stream(
                    llm,
                    msgs,
                    agent.get_tool_definitions(),
                    llm_config.temperature,
                    llm_config.max_tokens,
                    on_text=_on_text,
                )

                if st.session_state.cancel_requested:
                    st.session_state.cancel_requested = False
                    st.session_state.stream_state = None
                    if result.text.strip():
                        response_placeholder.markdown(f"{result.text}\n\n_— Cancelled_")
                        add_assistant_message(
                            conv_id, _clean_text(result.text) + "\n\n_— Cancelled_", store=store
                        )
                    else:
                        response_placeholder.markdown("_Cancelled_")
                        add_assistant_message(conv_id, "_Response cancelled_", store=store)
                    status.update(label="Cancelled", state="error")
                    return

                # Fallback: parse any text-tag tool calls from models without reliable native tool support
                if not result.tool_calls and result.text:
                    parsed = _extract_tool_calls(result.text)
                    for p in parsed:
                        result.tool_calls.append(ToolCall(tool=p["tool"], params=p["params"]))

                if not result.text.strip() and not result.tool_calls:
                    status.update(label="Empty response", state="error")
                    add_assistant_message(
                        conv_id,
                        "The model returned an empty response. Try rephrasing your question, or check that the model is running and reachable.",
                        store=store,
                    )
                    return

                clean_full = _clean_text(result.text) or (
                    "Analyzing your request..." if result.tool_calls else ""
                )
                response_placeholder.markdown(clean_full)
                add_assistant_message(
                    conv_id, clean_full, tool_calls=result.tool_calls, store=store
                )
                try:
                    from query_desk.utils.costs import estimate_cost

                    model_name = llm_config.model if llm_config else None
                    input_text = "\n".join(f"{m['role']}: {m.get('content') or ''}" for m in msgs)
                    cost_info = estimate_cost(model_name, input_text, clean_full)
                    st.session_state.session_cost_usd += cost_info["total_cost_usd"]
                    st.session_state.session_input_tokens += cost_info["input_tokens"]
                    st.session_state.session_output_tokens += cost_info["output_tokens"]
                    st.session_state.session_msg_count += 1
                    st.session_state["_last_turn_cost"] = float(cost_info["total_cost_usd"] or 0.0)
                    if cost_info["priced"]:
                        st.caption(
                            f"💰 Last: ${cost_info['total_cost_usd']:.5f} "
                            f"({cost_info['input_tokens']:,} + {cost_info['output_tokens']:,} tokens)"
                        )
                    else:
                        st.caption(
                            f"💰 Last: {cost_info['input_tokens']:,} in / "
                            f"{cost_info['output_tokens']:,} out "
                            f"(no price data for `{model_name}`)"
                        )
                except Exception:
                    pass
                status.update(label="Response generated", state="complete")

                tool_results: list[dict] = []
                for tc in result.tool_calls:
                    res = _execute_native_tool_call(tc, agent, conv_id, store)
                    tool_results.append(res)

                if result.tool_calls:
                    extra = _reflect_and_continue(
                        prompt,
                        tool_results,
                        agent,
                        conv_id,
                        store,
                        llm,
                        llm_config,
                        system_prompt,
                        response_placeholder,
                        status,
                    )
                    status.update(
                        label=f"{len(result.tool_calls) + extra} tool(s) executed", state="complete"
                    )

                st.session_state.stream_state = None

                if result.tool_calls:
                    st.rerun()

            except LLMProviderError as e:
                st.session_state.stream_state = None
                status.update(label="LLM error", state="error")
                # Persist to the store so the error survives the st.rerun()
                # in handle_prompt(); otherwise the user sees only a flash.
                add_assistant_message(conv_id, f"❌ **LLM error:** {e}", store=store)
                st.session_state.last_error_prompt = prompt
                st.session_state.last_llm_error = str(e)
                if primary("🔄 Retry", key="retry_llm_btn"):
                    st.session_state.pop("last_error_prompt", None)
                    st.session_state.pop("last_llm_error", None)
                    st.session_state.pending_prompt = prompt
                    st.rerun()
            except Exception as e:
                st.session_state.stream_state = None
                status.update(label="Error", state="error")
                st.error(f"Error: {e}")
                add_assistant_message(conv_id, f"❌ Error: {e}", store=store)

    last_df, last_sql, last_conn = _get_last(conv_id)
    if last_df is not None:
        with st.expander("📊 Results & Charts", expanded=True):
            st.dataframe(last_df, width="stretch", height=250)
            render_dataframe_toolbar(last_df, last_sql, last_conn)
            render_chart_controls(last_df, conv_id)
            st.markdown("**💡 Suggested next:**")
            _render_followup_chips(last_df, last_sql or "", conv_id)


def _render_empty_state():
    """Render the empty-state CTA: load samples or upload a file."""
    st.markdown(
        """<div style="text-align:center; padding: 40px 20px 16px; max-width: 680px; margin: 0 auto;">
        <h1 style="margin-bottom: 8px; font-size: 2.2rem;">QueryDesk</h1>
        <p style="color:#94a3b8; margin-bottom: 32px; font-size: 1.05rem;">
            Ask questions in plain English, explore databases, build charts, and export insights — all locally.
        </p>
        </div>""",
        unsafe_allow_html=True,
    )

    # Feature cards
    cards = [
        ("💬", "Natural language", "Ask about your data like you would a colleague."),
        (
            "🗄️",
            "Connect databases",
            "PostgreSQL, MySQL, SQLite, DuckDB, BigQuery, Snowflake, MSSQL.",
        ),
        ("📊", "Charts & dashboards", "Pin charts to a dashboard and share the view."),
        ("🔒", "Local-first", "Your data and API keys stay on this machine."),
    ]
    ccols = st.columns(4)
    for i, (icon, title, desc) in enumerate(cards):
        with ccols[i]:
            st.markdown(
                f"""<div style="background:#0f172a;border:1px solid #1e293b;border-radius:12px;padding:16px;height:100%;">
                    <div style="font-size:24px;margin-bottom:8px;">{icon}</div>
                    <div style="font-weight:600;color:#f8fafc;margin-bottom:4px;">{title}</div>
                    <div style="font-size:12px;color:#94a3b8;line-height:1.5;">{desc}</div>
                </div>""",
                unsafe_allow_html=True,
            )

    st.markdown(
        "<div style='text-align:center; margin: 32px 0 8px;'><h3 style='margin:0;'>Get started</h3></div>",
        unsafe_allow_html=True,
    )
    existing = _existing_local_table_names()
    from query_desk.data.samples import SAMPLE_TABLE_NAMES

    sample_collisions = [t for t in SAMPLE_TABLE_NAMES if t in existing]
    pending_force = st.session_state.pop("force_overwrite", None)
    if sample_collisions and pending_force is None:
        st.warning(
            f"⚠️ These sample tables already exist: **{', '.join(f'`{t}`' for t in sample_collisions)}** — "
            f"loading will overwrite them.",
            icon="⚠️",
        )
        cc_cols = st.columns(2)
        with cc_cols[0]:
            if danger("✅ Overwrite", key="confirm_overwrite"):
                st.session_state["force_overwrite"] = True
                st.rerun()
        with cc_cols[1]:
            if secondary("✕ Skip samples", key="cancel_overwrite"):
                st.session_state["force_overwrite"] = "skip"
                st.rerun()
        st.divider()

    # Primary CTA order: Connect → Upload → Samples.
    primary_cols = st.columns(2)
    with primary_cols[0]:
        if primary("🔌 Connect a database", key="empty_state_connect_btn"):
            st.session_state["sidebar_tab"] = "data"
            st.session_state["open_connections_panel"] = True
            st.toast("Open the Data tab → Connections to add a database", icon="🔌")
            st.rerun()
    with primary_cols[1]:
        with st.popover("📤 Upload a file", width="stretch"):
            uploaded = st.file_uploader(
                "CSV or Parquet", type=["csv", "parquet", "pq"], key="empty_state_upload"
            )
            if uploaded is not None:
                try:
                    if uploaded.name.endswith(".csv"):
                        df = pd.read_csv(uploaded)
                    else:
                        df = pd.read_parquet(uploaded)
                    engine = st.session_state.sql_executor._engines.get("_local")
                    if engine:
                        tname = re.sub(r"[^a-zA-Z0-9_]", "", Path(uploaded.name).stem) or "uploaded"
                        cid = st.session_state.current_conversation_id
                        if tname in existing:
                            tname = f"{tname}_{uuid.uuid4().hex[:4]}"
                        df.to_sql(tname, engine, if_exists="replace", index=False)
                        _set_last(df, f"SELECT * FROM {tname}", cid, "_local")
                        _refresh_local_schema()
                        pii = has_pii([{"name": c} for c in df.columns])
                        pii_warn = ""
                        if pii:
                            pii_warn = f"\n\n⚠️ **PII detected:** {', '.join(f'`{c}`' for c in pii)}"
                        add_assistant_message(
                            cid,
                            f"📂 Loaded **{uploaded.name}** → `{tname}`  \n**{len(df):,}** rows × **{len(df.columns)}** columns{pii_warn}",
                            store=st.session_state.store,
                        )
                        st.toast(f"✅ Loaded → {tname}", icon="📂")
                        st.session_state["pending_prompt"] = f"Show me a summary of {tname}"
                        st.rerun()
                except Exception as e:
                    st.error(f"Failed: {e}")

    st.markdown("---")
    st.markdown("**Or jump right in:**")
    example_prompts = [
        "Show me a summary of the data",
        "What tables are available?",
        "Show trends by month",
        "Find the top 10 by revenue",
    ]
    pcols = st.columns(2)
    for i, p in enumerate(example_prompts):
        with pcols[i % 2]:
            if secondary(p, key=f"ex_{i}"):
                st.session_state["pending_prompt"] = p
                st.rerun()

    st.markdown("---")
    with st.expander("📦 Try sample data instead", expanded=False):
        st.caption(
            "Don't have a database handy? Load one of the bundled samples "
            "to explore QueryDesk without connecting anything."
        )
        if primary("Load all sample datasets", key="load_all_samples"):
            if pending_force == "skip":
                st.toast("Skipped — sample tables already exist", icon="ℹ️")
            else:
                with st.spinner("Loading samples..."):
                    ok = _load_samples(force=bool(pending_force))
                if ok:
                    st.toast("✅ Loaded 3 sample datasets", icon="📊")
                    if "force_overwrite" in st.session_state:
                        del st.session_state["force_overwrite"]
                    st.session_state["pending_prompt"] = (
                        "Show me a summary of each sample table"
                    )
                    st.rerun()
                else:
                    st.error("Failed to load samples")
        with st.popover("Load a single sample", width="content"):
            for label in SAMPLE_DATASETS:
                tname = safe_table_name(label)
                in_use = tname in existing
                suffix = "  (already loaded)" if in_use else ""
                if secondary(
                    f"{label}{suffix}",
                    key=f"sample_{label}",
                ):
                    if pending_force == "skip" and in_use:
                        st.toast(f"`{tname}` already exists — skipped", icon="ℹ️")
                        continue
                    with st.spinner(f"Loading {label}..."):
                        ok = _load_single_sample(label, force=bool(pending_force))
                    if ok:
                        st.toast(f"✅ Loaded {label}", icon="✅")
                        if "force_overwrite" in st.session_state:
                            del st.session_state["force_overwrite"]
                        st.session_state[
                            "pending_prompt"
                        ] = f"Show me a summary of {tname}"
                        st.rerun()
                    else:
                        st.error("Collision — use Overwrite option below")


def _render_followup_chips(df: pd.DataFrame, sql: str, conv_id: str = ""):
    """Show suggested follow-up chips below latest result."""
    if df is None or df.empty:
        return
    suggestions = suggest_followups(df)
    if not suggestions:
        return
    import hashlib

    st.markdown("**💡 Suggested next:**")
    cols = st.columns(len(suggestions))
    for i, sug in enumerate(suggestions):
        with cols[i]:
            stable = hashlib.md5(f"{conv_id}:{sql}:{i}:{sug}".encode()).hexdigest()[:16]
            if secondary(sug, key=f"followup_{stable}"):
                st.session_state["pending_prompt"] = sug
                st.rerun()


def _render_query_history(conv_id: str):
    """Render a compact history dropdown above the chat input."""
    # Load from persisted store (survives refresh), merged with session cache
    store = st.session_state.store
    try:
        persisted = store.list_query_history(conv_id, limit=25)
        history = [h["sql"] for h in persisted]
    except Exception:
        history = st.session_state.get("query_history", {}).get(conv_id, [])
    if not history:
        return
    import hashlib

    with st.expander(f"📜 Recent queries ({len(history)})", expanded=False):
        for i, sql in enumerate(history[:10]):
            label = sql.replace("\n", " ")[:70] + ("..." if len(sql) > 70 else "")
            cols = st.columns([6, 1])
            with cols[0]:
                st.code(label, language="sql")
            with cols[1]:
                stable = hashlib.md5(f"{conv_id}:{i}:{sql}".encode()).hexdigest()[:16]
                if icon_button("▶️", key=f"hist_{stable}", help="Re-run this query"):
                    st.session_state["pending_prompt"] = f"/sql {sql}"
                    st.rerun()


def _render_session_metrics():
    """Inline pill under the chat header showing running session cost & tokens."""
    cost = st.session_state.get("session_cost_usd", 0.0)
    in_t = st.session_state.get("session_input_tokens", 0)
    out_t = st.session_state.get("session_output_tokens", 0)
    msgs = st.session_state.get("session_msg_count", 0)
    if msgs == 0 and cost == 0:
        return
    pill = (
        "<div style='display:inline-flex;gap:10px;align-items:center;margin:6px 0 12px 24px;"
        "padding:4px 12px;background:#0f172a;border:1px solid #334155;border-radius:999px;"
        "font-size:11px;color:#94a3b8;'>"
        f"<span style='color:#f8fafc;'>●</span>"
        f"<span><b style='color:#f8fafc;'>${cost:.4f}</b> session</span>"
        f"<span>·</span>"
        f"<span>{in_t:,} in / {out_t:,} out</span>"
        f"<span>·</span>"
        f"<span>{msgs} msg{'' if msgs == 1 else 's'}</span>"
        "</div>"
    )
    st.markdown(pill, unsafe_allow_html=True)


def _render_dashboard(store: ConversationStore):
    """Render the pinned-charts dashboard as a responsive grid."""
    st.markdown(
        """<div style='padding: 0 24px; margin-bottom: 16px;'>
        <h2 style='color: #f8fafc; margin: 0;'>📊 Dashboard</h2>
        <p style='color: #64748b; font-size: 12px;'>Pinned charts from your conversations.</p>
        </div>""",
        unsafe_allow_html=True,
    )

    charts = store.list_all_charts(limit=50)
    if not charts:
        st.info("No pinned charts yet. Pin a chart from the Results panel to see it here.")
        return

    cols = st.columns(2)
    for i, ch in enumerate(charts):
        with cols[i % 2]:
            with st.container(border=True):
                st.markdown(f"**{ch.title or 'Untitled'}**")
                if ch.source_sql:
                    st.caption(ch.source_sql[:80].replace("\n", " "))
                try:
                    import plotly.io as pio

                    fig = pio.from_json(ch.plotly_json)
                    st.plotly_chart(fig, width="stretch", key=f"dash_{ch.id}")
                except Exception:
                    st.caption("_Chart could not be rendered_")
                if danger("Remove", key=f"dash_del_{ch.id}"):
                    store.delete_chart(ch.id)
                    st.rerun()


def main():
    active_theme = st.session_state.get("ui_theme_name", "Midnight Indigo")
    st.markdown(get_theme_css(active_theme), unsafe_allow_html=True)
    init_session_state()

    try:
        _render_app()
    except Exception as e:
        _log_crash(e, {
            "conversation_id": st.session_state.get("current_conversation_id"),
            "pending_prompt": st.session_state.get("pending_prompt"),
        })
        st.error(
            f"⚠️ Something went wrong: `{type(e).__name__}: {e}`\n\n"
            "The error has been logged to `~/.querydesk/crashes.ndjson`. "
            "Try sending a new message, or use `/clear` to reset this conversation."
        )
        # Offer a reset button
        if st.button("🔄 Reset session state", key="crash_reset_btn"):
            for key in list(st.session_state.keys()):
                if key not in ("store", "sql_executor", "atexit_registered"):
                    del st.session_state[key]
            st.rerun()


def _render_app():
    """The entire main render body, extracted so it can be wrapped in try/except."""
    store = st.session_state.store
    # Register the active store with the platform resolver so plugins can
    # look up connections by name without circular imports.
    from query_desk.platforms.store import set_active_store

    set_active_store(store)
    if "sql_executor" in st.session_state:
        from query_desk.platforms.federation import set_active_executor

        set_active_executor(st.session_state.sql_executor)

    # Canvas-first: top header bar (idempotent + always safe)
    from query_desk.ui.header import render_top_header

    render_top_header(store)

    # Schema drawer (slide-over; mounts inside st.sidebar)
    from query_desk.ui.schema_drawer import render_schema_drawer

    render_schema_drawer(store)

    active_model = render_sidebar(store)

    # Detect conversation change and reset transient UI state
    _active_conv = st.session_state.current_conversation_id
    if st.session_state.get("_active_conv_id") != _active_conv:
        _reset_per_conversation_state(_active_conv)
        st.session_state._active_conv_id = _active_conv

    # Top View Navigation Bar (compact pill strip)
    nav_view = st.pills(
        "View",
        options=["💬 Chat", "📊 Dashboard", "🗃️ Tables", "🛠️ Builder", "🕸️ ERD", "📜 Jobs"],
        default="💬 Chat",
        key="app_view_nav",
        label_visibility="collapsed",
    ) or "💬 Chat"

    if nav_view == "📊 Dashboard" or st.session_state.get("view_mode") == "dashboard":
        render_dashboard_grid(st.session_state.current_conversation_id, store)
        return
    elif nav_view == "🗃️ Tables":
        executor = st.session_state.get("sql_executor")
        render_table_browser(store, executor)
        return
    elif nav_view == "🛠️ Builder":
        executor = st.session_state.get("sql_executor")
        render_query_builder(store, executor, st.session_state.current_conversation_id)
        return
    elif nav_view == "🕸️ ERD":
        executor = st.session_state.get("sql_executor")
        render_erd_diagram(store, executor)
        return
    elif nav_view == "📜 Jobs":
        render_job_log_inspector(store)
        return




    conv_id = st.session_state.current_conversation_id
    conv = store.get_conversation(conv_id)
    if conv:
        title = conv.title[:45] + "..." if len(conv.title) > 45 else conv.title
        meta_parts = []
        if conv.pinned:
            meta_parts.append("📌")
        if conv.folder:
            meta_parts.append(f"📁 {conv.folder}")
        if conv.tags:
            meta_parts.append(f"🏷 {conv.tags}")
        meta = " · ".join(meta_parts)
        meta_html = (
            f"<p style='color: #64748b; font-size: 12px; margin: 2px 0 0 0;'>{meta}</p>"
            if meta
            else ""
        )
        h_col1, h_col2 = st.columns([6, 1])
        with h_col1:
            st.markdown(
                f"<div style='padding: 0 24px; margin-bottom: 4px;'>"
                f"<h2 style='color: #f8fafc; margin: 0;'>{title}</h2>"
                f"{meta_html}</div>",
                unsafe_allow_html=True,
            )
            _render_session_metrics()
        with h_col2:
            export = store.export_conversation(conv_id)
            st.download_button(
                "📤 Export",
                json.dumps(export, indent=2, default=str),
                f"querydesk_conversation_{conv_id[:8]}.json",
                "application/json",
                width="stretch",
                key="export_conversation_btn",
            )

    msgs = store.get_messages(conv_id)
    has_user_msgs = any(m.role == MessageRole.user for m in msgs)
    if not has_user_msgs:
        _render_empty_state()
    else:
        display_conversation(conv_id, store)

    _render_query_history(conv_id)

    if st.session_state.stream_state is not None:
        if secondary("✕ Cancel generation", key="global_cancel"):
            st.session_state.cancel_requested = True
            st.rerun()

    # Pending supervised-plugin banner (renders Approve/Reject UI)
    _render_pending_action(conv_id, store)

    pending = st.session_state.pop("pending_prompt", None)
    from query_desk.ui.command_bar import render_floating_command_bar

    prompt = render_floating_command_bar()
    if pending and not prompt:
        prompt = pending
    if prompt:
        handle_prompt(prompt, conv_id, store, active_model)

    last_df, last_sql, _ = _get_last(conv_id)

    code_log = st.session_state.get("code_executed_log", [])
    if code_log:
        with st.expander(f"⚠️ Code executed ({len(code_log)})", expanded=False):
            st.caption(
                "⚠️ Arbitrary Python was executed by the python_transform plugin. Review the code below."
            )
            for i, entry in enumerate(code_log, 1):
                st.markdown(f"**Run {i}** — result type: `{entry['result_type']}`")
                st.code(entry["code"], language="python")
                if entry.get("stdout"):
                    st.caption(f"stdout: {entry['stdout']}")

    if last_df is not None and msgs and any(m.role == MessageRole.user for m in msgs):
        with st.expander("📋 Quick reference (latest)", expanded=False):
            st.caption(
                f"{len(last_df):,} rows × {len(last_df.columns)} cols · `{last_sql or 'no SQL'}`"
            )
            _render_followup_chips(last_df, last_sql or "", conv_id)


def _render_pending_action(conv_id: str, store: ConversationStore) -> None:
    """Render the supervised-plugin approval banner if a pending action exists.

    The pending state is written into ``st.session_state['pending_action']``
    by ``_execute_native_tool_call`` whenever ``AgentRouter.execute_tool``
    returns ``pending_approval=True``. Approve re-dispatches with
    ``force=True`` and (optionally) marks the plugin as always-allowed for
    this conversation. Reject records a tool failure so the ReAct loop
    can continue with a reflective message.
    """
    pending = st.session_state.get("pending_action")
    if not pending:
        return

    from query_desk.ui.chat import render_supervised_banner

    tool = pending.get("tool", "?")
    params = pending.get("params", {})
    msg_id = pending.get("tool_call_id", "pending")

    decision, always = render_supervised_banner(tool, params, msg_id)
    if not decision:
        return

    if decision == "approve":
        agent = st.session_state.get("agent_router")
        if agent is not None:
            agent.conversation_id = conv_id
            try:
                result = agent.execute_tool(tool, params, force=True)
            except Exception as exc:
                result = {"success": False, "error": str(exc)}
            tc = ToolCall(
                id=msg_id,
                tool=tool,
                params=params,
                result_summary=_safe_json(result, 300),
            )
            add_assistant_message(conv_id, content=None, tool_calls=[tc], store=store)
            add_tool_message(conv_id, _safe_json(result), store=store, tool_call_id=msg_id)
            try:
                store.log_plugin_decision(conv_id, tool, "approve", always_allow=always)
            except Exception:
                pass
    elif decision == "reject":
        rejection = {"success": False, "error": "User rejected execution"}
        add_tool_message(conv_id, _safe_json(rejection), store=store, tool_call_id=msg_id)
        try:
            store.log_plugin_decision(conv_id, tool, "reject")
        except Exception:
            pass

    st.session_state.pop("pending_action", None)
    st.rerun()


# We intentionally do NOT add a `if __name__ == "__main__": main()` guard here.
# Streamlit replaces sys.modules["__main__"] with this module before exec()-ing
# it (per Streamlit's documented behavior), so any check on `__name__` would
# incorrectly trigger when running under `streamlit run`.
#
# To launch QueryDesk, use one of:
#   querydesk                          (if installed via pip/pipx)
#   python -m streamlit run query_desk/app.py
#   python -m query_desk
# The `querydesk` CLI is the canonical entry point — see query_desk/__main__.py.
#
# Detection: check the call-stack / script-run context. Tests do not
# have a Streamlit ScriptRunContext, so `main()` is skipped on import.
import sys as _sys

try:
    from streamlit.runtime.scriptrunner import get_script_run_ctx as _get_ctx

    _in_streamlit_context = _get_ctx() is not None
except Exception:
    _in_streamlit_context = False

if _in_streamlit_context:
    main()
