from __future__ import annotations

import asyncio
import json
import re
import uuid
from pathlib import Path

import pandas as pd
import plotly.io as pio
import streamlit as st

from query_desk.db import ConversationStore, DEFAULT_DB_DIR
from query_desk.llm.ollama_provider import OllamaProvider
from query_desk.llm.openai_compatible import OpenAICompatibleProvider, AnthropicProvider
from query_desk.models import Connection, LLMModel, LLMProviderConfig, MessageRole, ToolCall, Message
from query_desk.scheduler.job_manager import JobManager
from query_desk.tools.agent_router import AgentRouter
from query_desk.tools.connection_manager import ConnectionManager
from query_desk.tools.schema_discovery import discover_schema
from query_desk.tools.sql_executor import SQLExecutor
from query_desk.data.samples import DATASETS as SAMPLE_DATASETS, get_sample, safe_table_name
from query_desk.data.suggestions import suggest_followups, explain_error, has_pii
from query_desk.ui.chat import add_assistant_message, add_tool_message, display_conversation
from query_desk.ui.sidebar import render_sidebar
from query_desk.ui.styles import DARK_CSS
from query_desk.viz.recommender import recommend_chart, render_chart, infer_types


LOCAL_CACHE_DB = str(DEFAULT_DB_DIR / "local_cache.duckdb")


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


def _set_last(df, sql: str, conv_id: str):
    st.session_state.last_df_by_conv[conv_id] = df
    st.session_state.last_sql_by_conv[conv_id] = sql


def _get_last(conv_id: str):
    df = st.session_state.last_df_by_conv.get(conv_id)
    sql = st.session_state.last_sql_by_conv.get(conv_id)
    return df, sql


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
            real = [
                s for s in c.schema_snapshot
                if "table" in s and "error" not in s
            ]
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


def init_session_state():
    if "store" not in st.session_state:
        st.session_state.store = ConversationStore()
    store = st.session_state.store
    if "sql_executor" not in st.session_state:
        st.session_state.sql_executor = SQLExecutor()
        st.session_state.sql_executor.register_engine("_local", f"duckdb:///{LOCAL_CACHE_DB}", "duckdb")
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
    if "agent_router" not in st.session_state:
        st.session_state.agent_router = AgentRouter(st.session_state.sql_executor)
    if "job_manager" not in st.session_state:
        try:
            st.session_state.job_manager = JobManager()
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
    if "show_chart_panel" not in st.session_state:
        st.session_state.show_chart_panel = False
    if "selected_chart_types" not in st.session_state:
        st.session_state.selected_chart_types = {}
    if "cancel_requested" not in st.session_state:
        st.session_state.cancel_requested = False
    if "sql_editor_open" not in st.session_state:
        st.session_state.sql_editor_open = False
    if "sql_editor_text" not in st.session_state:
        st.session_state.sql_editor_text = ""
    if "sql_editor_conn" not in st.session_state:
        st.session_state.sql_editor_conn = "_local"
    if "export_path" not in st.session_state:
        _ensure_paths()
        st.session_state.export_path = str(Path.home() / ".querydesk" / "exports")
    if "stream_state" not in st.session_state:
        st.session_state.stream_state = None
    if "recent_files" not in st.session_state:
        st.session_state.recent_files = []
    if "query_history" not in st.session_state:
        st.session_state.query_history = {}  # conv_id -> [sql, ...]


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
    return bool(config.api_key and config.model)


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


def build_system_prompt(store: ConversationStore) -> str:
    from query_desk.data.suggestions import has_pii
    conns = store.list_connections()
    schema_blocks = []
    pii_warnings: list[str] = []
    for conn in conns:
        if conn.schema_snapshot:
            lines = [f"Connection '{conn.name}' ({conn.dialect}):"]
            for entry in conn.schema_snapshot:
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
                    is_pii = any(p.lower() == name.lower() for p in pii_here) if pii_here else False
                    suffix = " [PII — do not echo verbatim]" if is_pii else ""
                    visible_cols.append(f"{name} ({ctype}){suffix}")
                cols = ", ".join(visible_cols)
                lines.append(f"  - {table_name} ({row_count} rows): [{cols}]")
            schema_blocks.append("\n".join(lines))
    schema_str = "\n\n".join(schema_blocks) if schema_blocks else "No database connections configured."
    pii_section = ""
    if pii_warnings:
        pii_section = "\n## ⚠️ PII detected\n" + "\n".join(f"- {w}" for w in pii_warnings) + (
            "\nWhen querying PII columns, prefer aggregations (COUNT, AVG, COUNT DISTINCT) over "
            "echoing values. Never include raw PII values in chart labels or summaries."
        )
    return f"""You are QueryDesk, an expert data analysis assistant. You help users explore their data.

## Connected Databases
{schema_str}
{pii_section}

## Available Tools
When you need to fetch data, output EXACTLY one of these XML tags. Never explain or describe the tool call — just emit it inline.

### Tool: run_sql
<function=run_sql>{{"connection": "name", "sql": "SELECT ... LIMIT 50"}}</function>

### Tool: list_tables
<function=list_tables>{{"connection": "name"}}</function>

### Tool: generate_chart
<function=generate_chart>{{}}</function>

### Tool: summarize
<function=summarize>{{"description": "what was queried"}}</function>

## Workflow
1. First, call list_tables to see what's available.
2. Then query the relevant tables with run_sql.
3. After getting results, summarize what you found.
4. Suggest follow-up questions.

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


_TOOL_TAG_RE = re.compile(
    r'<(?:function|tool|tool_call)(?:=(\w+))?>\s*(\{.*?\})\s*</(?:function|tool|tool_call)>',
    re.DOTALL,
)
_INLINE_TOOL_RE = re.compile(r'\{[^{}]*"tool"[^{}]*\}', re.DOTALL)
_CODEBLOCK_TOOL_RE = re.compile(r'```(?:json)?\s*(\{.*?\})\s*```', re.DOTALL)


def _extract_tool_calls(text: str) -> list[dict]:
    seen = set()
    calls = []

    for match in _TOOL_TAG_RE.finditer(text):
        tool_name = match.group(1)
        try:
            params = json.loads(match.group(2))
        except (json.JSONDecodeError, IndexError):
            try:
                params = json.loads(match.group(2).rstrip(" \t\n\r") + "}")
            except (json.JSONDecodeError, IndexError):
                params = {}
        if not tool_name and isinstance(params, dict):
            tool_name = params.get("tool") or params.get("name", "")
        if tool_name:
            key = (tool_name, json.dumps(params, sort_keys=True))
            if key not in seen:
                seen.add(key)
                calls.append({"tool": tool_name, "params": params})

    for match in _CODEBLOCK_TOOL_RE.finditer(text):
        try:
            obj = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            tn = obj.get("tool") or obj.get("name", "")
            if tn:
                key = (tn, json.dumps(obj.get("params", {}), sort_keys=True))
                if key not in seen:
                    seen.add(key)
                    calls.append({"tool": tn, "params": obj.get("params", {})})

    for match in _INLINE_TOOL_RE.finditer(text):
        try:
            obj = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            tn = obj.get("tool") or obj.get("name", "")
            if tn:
                key = (tn, json.dumps(obj.get("params", {}), sort_keys=True))
                if key not in seen:
                    seen.add(key)
                    calls.append({"tool": tn, "params": obj.get("params", {})})

    return calls


def process_tool_calls(text: str, agent: AgentRouter, conv_id: str, store: ConversationStore) -> list[dict]:
    results = []
    for call in _extract_tool_calls(text):
        result = _exec_tool(call["tool"], call["params"], agent, conv_id, store)
        results.append(result)
    return results


def _exec_tool(tool_name: str, params: dict, agent: AgentRouter, conv_id: str, store: ConversationStore) -> dict:
    result = agent.execute_tool(tool_name, params)
    tc = ToolCall(tool=tool_name, params=params, result_summary=json.dumps(result)[:300])
    add_assistant_message(conv_id, content=None, tool_calls=[tc], store=store)
    add_tool_message(conv_id, json.dumps(result), store=store)
    if tool_name == "run_sql" and result.get("success"):
        df = pd.DataFrame(result.get("rows", []), columns=result.get("columns", []))
        _set_last(df, params.get("sql", ""), conv_id)
        if params.get("sql"):
            _record_query(params["sql"], conv_id)
    return result


def _run_stream(provider, messages, tools, temperature, max_tokens) -> str:
    loop = _get_event_loop()
    gen = provider.stream_chat(messages, tools=tools, temperature=temperature, max_tokens=max_tokens)
    full = ""
    while True:
        if st.session_state.cancel_requested:
            break
        try:
            chunk = loop.run_until_complete(gen.__anext__())
            full += chunk
            yield chunk, full
        except StopAsyncIteration:
            break
        except Exception as e:
            yield f"\n\n> {e}", full
            break


def render_dataframe_toolbar(df: pd.DataFrame, sql: str | None):
    st.markdown("---")
    cols = st.columns(5)
    with cols[0]:
        if st.button("📋 Copy CSV", use_container_width=True, key="copy_csv"):
            csv = df.to_csv(index=False)
            st.session_state["copy_csv_payload"] = csv
    with cols[1]:
        if st.button("💾 Save", use_container_width=True, key="save_csv"):
            path = f"{st.session_state.export_path}/query_{uuid.uuid4().hex}.csv"
            df.to_csv(path, index=False)
            st.toast(f"Saved → {path}", icon="✅")
    with cols[2]:
        st.download_button("📥 Download", df.to_csv(index=False), "results.csv", "text/csv", use_container_width=True, key="dl_csv")
    with cols[3]:
        if st.button("🎨 Chart", use_container_width=True, key="show_chart_btn"):
            st.session_state.show_chart_panel = not st.session_state.get("show_chart_panel", False)
            st.rerun()
    with cols[4]:
        if sql and st.button("✏️ Edit SQL", use_container_width=True, key="edit_sql_btn"):
            st.session_state.sql_editor_open = not st.session_state.sql_editor_open
            st.session_state.sql_editor_text = sql
            st.rerun()

    copy_csv = st.session_state.pop("copy_csv_payload", None)
    if copy_csv:
        st.text_area(
            "📋 CSV (Ctrl+A → Ctrl+C to copy)",
            value=copy_csv,
            height=180,
            key="copy_csv_viewer",
        )

    if st.session_state.get("sql_editor_open") and sql:
        st.text_area("SQL", value=st.session_state.sql_editor_text, key="sql_editor_input", height=100)
        conns = st.session_state.store.list_connections()
        conn_names = [c.name for c in conns]
        sel_conn = st.selectbox("Connection", conn_names, index=conn_names.index(st.session_state.sql_editor_conn) if st.session_state.sql_editor_conn in conn_names else 0, key="sql_editor_conn_sel")
        st.session_state.sql_editor_conn = sel_conn
        cols2 = st.columns(4)
        with cols2[0]:
            if st.button("▶️ Run", use_container_width=True, key="sql_run_btn"):
                _execute_sql_editor(sel_conn, st.session_state.sql_editor_text, st.session_state.current_conversation_id)
        with cols2[1]:
            if st.button("✕ Close", use_container_width=True, key="sql_editor_close"):
                st.session_state.sql_editor_open = False
                st.rerun()


def _execute_sql_editor(conn_name: str, sql: str, conv_id: str):
    if not sql.strip():
        st.toast("SQL query is empty", icon="⚠️")
        return
    store = st.session_state.store
    agent = st.session_state.agent_router
    agent.clear_results()
    result = agent.execute_tool("run_sql", {"connection": conn_name, "sql": sql})
    if result.get("success"):
        df = pd.DataFrame(result["rows"], columns=result["columns"])
        _set_last(df, sql, conv_id)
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
        err = result.get('error', 'Query failed')
        target = next((c for c in store.list_connections() if c.name == conn_name), None)
        schema = target.schema_snapshot if target else None
        hint = explain_error(err, schema)
        add_assistant_message(
            conv_id,
            f"❌ **{err}**\n\n```sql\n{sql}\n```\n\n{hint}" if hint else f"❌ {err}\n\n```sql\n{sql}\n```",
            store=store,
        )
        st.error(err)
    st.rerun()


def render_chart_controls(df: pd.DataFrame, stable_key: str = "chart"):
    if not st.session_state.get("show_chart_panel", False):
        return
    st.markdown("#### Chart Type")
    types = _available_chart_types(df)
    if not types:
        st.info("Not enough data to chart")
        return
    btns = st.columns(len(types))
    for i, ct in enumerate(types):
        with btns[i]:
            ctype = st.session_state.selected_chart_types.get("selected")
            if st.button(ct.title(), key=f"{stable_key}_{ct}", use_container_width=True, type="primary" if ctype == ct else "secondary"):
                st.session_state.selected_chart_types["selected"] = ct
                st.rerun()
    ct = st.session_state.selected_chart_types.get("selected", "auto")
    fig = recommend_chart(df) if ct == "auto" else render_chart(df, ct)
    if fig:
        st.plotly_chart(fig, use_container_width=True, key=f"plot_{stable_key}")
    else:
        st.info("Not enough data for this chart type")


def _available_chart_types(df: pd.DataFrame) -> list[str]:
    if df.empty or len(df.columns) < 1:
        return []
    ct = infer_types(df)
    nc = [c for c, t in ct.items() if t == "numeric"]
    tc = [c for c, t in ct.items() if t == "datetime"]
    cc = [c for c, t in ct.items() if t == "categorical"]
    types = ["auto"]
    if tc and nc:
        types.append("line")
    if cc and nc:
        types.append("bar")
        if df[cc[0]].nunique() <= 6:
            types.append("pie")
    if len(nc) >= 2:
        types.append("scatter")
        types.append("heatmap")
    if nc:
        types.append("histogram")
    return types


def _clean_text(text: str) -> str:
    return re.sub(r'<function=\w+>.*?(</function>|$)', '', text, flags=re.DOTALL).strip()


def handle_prompt(prompt: str, conv_id: str, store: ConversationStore, llm_config: LLMProviderConfig | LLMModel | None):
    add_user_message(conv_id, prompt, store)
    if prompt.startswith("/"):
        _handle_command(prompt, conv_id, store)
    elif not _is_llm_configured(llm_config):
        _show_llm_setup_guide(conv_id, store)
    else:
        _handle_llm_query(prompt, conv_id, store, llm_config)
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
    elif cmd in ("help", "h", "?"):
        add_assistant_message(conv_id, """\
**Commands**

| Command | Description |
|---------|-------------|
| `/help` | Show this help |
| `/clear` | Clear conversation |
| `/new` | New conversation |
| `/sql <query>` or `/sql conn: <query>` | Run SQL |
| `/load <path>` | Load CSV/Parquet into DuckDB |
| `/export` | Export last results |\
""", store=store)
    elif cmd in ("new", "n"):
        conv = store.create_conversation()
        st.session_state.current_conversation_id = conv.id
    elif cmd == "sql":
        conns = store.list_connections()
        if not conns:
            add_assistant_message(conv_id, "No connections. Add one in the sidebar first.", store=store)
            return
        conn_name = conns[0].name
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
        agent.clear_results()
        result = agent.execute_tool("run_sql", {"connection": conn_name, "sql": sql})
        if result.get("success"):
            df = pd.DataFrame(result["rows"], columns=result["columns"])
            _set_last(df, sql, conv_id)
            _record_query(sql, conv_id)
            suggestions = suggest_followups(df)
            sug_str = "\n".join(f"- `{s}`" for s in suggestions[:3])
            add_assistant_message(
                conv_id,
                f"✅ **{result['row_count']:,} rows** × {len(result['columns'])} columns on `{conn_name}`\n\n```sql\n{sql}\n```\n\n**Try next:**\n{sug_str}",
                store=store,
            )
        else:
            err = result.get('error', 'Query failed')
            target = next((c for c in conns if c.name == conn_name), None)
            schema = target.schema_snapshot if target else None
            hint = explain_error(err, schema)
            add_assistant_message(
                conv_id,
                f"❌ **{err}**\n\n```sql\n{sql}\n```\n\n{hint}" if hint else f"❌ {err}\n\n```sql\n{sql}\n```",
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
        path = str(Path(path).expanduser())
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
                add_assistant_message(conv_id, "❌ Unsupported format. Use `.csv` or `.parquet`.", store=store)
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
            _set_last(df, f"SELECT * FROM {table_name}", conv_id)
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
        last_df, _ = _get_last(conv_id)
        if last_df is not None:
            path = f"{st.session_state.export_path}/query_{uuid.uuid4().hex}.csv"
            last_df.to_csv(path, index=False)
            add_assistant_message(conv_id, f"📤 Exported {len(last_df):,} rows → `{path}`", store=store)
        else:
            add_assistant_message(conv_id, "No results to export. Run a query first.", store=store)


def build_messages_for_llm(conv_id: str, store: ConversationStore, system_prompt: str) -> list[dict]:
    msgs = [{"role": "system", "content": system_prompt}]
    recent = store.get_messages(conv_id)[-10:]
    pending_ids: list[str] = []
    for m in recent:
        if m.role == MessageRole.assistant and m.tool_calls:
            entry: dict = {"role": "assistant", "content": m.content}
            tcs = []
            for tc in m.tool_calls:
                cid = tc.id
                tcs.append({
                    "id": cid, "type": "function",
                    "function": {"name": tc.tool, "arguments": json.dumps(tc.params)},
                })
                pending_ids.append(cid)
            entry["tool_calls"] = tcs
            msgs.append(entry)
        elif m.role == MessageRole.tool:
            tcid = pending_ids.pop(0) if pending_ids else "call_0"
            msgs.append({"role": "tool", "tool_call_id": tcid, "content": (m.content or "")[:2000]})
        else:
            msgs.append({"role": m.role.value, "content": m.content or ""})
    return msgs


def _handle_llm_query(prompt: str, conv_id: str, store: ConversationStore, llm_config: LLMProviderConfig | LLMModel):
    if st.session_state.cancel_requested:
        st.session_state.cancel_requested = False
        st.info("Previous response was cancelled. Send a new message.")
        return

    st.session_state.cancel_requested = False
    st.session_state.stream_state = conv_id
    agent = st.session_state.agent_router

    with st.chat_message("assistant"):
        model_label = getattr(llm_config, "name", None) or f"{llm_config.provider_type}:{llm_config.model}"
        with st.status(f"🤖 {model_label} thinking…", expanded=True) as status:
            try:
                llm = get_llm_provider(llm_config)
                system_prompt = build_system_prompt(store)
                msgs = build_messages_for_llm(conv_id, store, system_prompt)
                response_placeholder = st.empty()
                full_text = ""
                status.update(label="Generating response…")

                for chunk, full in _run_stream(llm, msgs, agent.get_tool_definitions(),
                                                llm_config.temperature, llm_config.max_tokens):
                    full_text = full
                    if st.session_state.cancel_requested:
                        full_text = full.rstrip("▌")
                        break
                    response_placeholder.markdown(full_text + "▌")

                if st.session_state.cancel_requested:
                    st.session_state.cancel_requested = False
                    st.session_state.stream_state = None
                    if full_text.strip():
                        response_placeholder.markdown(f"{full_text}\n\n_— Cancelled_")
                        add_assistant_message(conv_id, _clean_text(full_text) + "\n\n_— Cancelled_", store=store)
                    else:
                        response_placeholder.markdown("_Cancelled_")
                        add_assistant_message(conv_id, "_Response cancelled_", store=store)
                    status.update(label="Cancelled", state="error")
                    return

                if not full_text.strip():
                    status.update(label="Empty response", state="error")
                    add_assistant_message(conv_id, "The model returned an empty response.", store=store)
                    return

                clean_full = _clean_text(full_text) or "Analyzing your request..."
                response_placeholder.markdown(clean_full)
                add_assistant_message(conv_id, clean_full, store=store)
                status.update(label="Response generated", state="complete")

                tool_results = process_tool_calls(full_text, agent, conv_id, store)
                if tool_results:
                    status.update(label=f"Executed {len(tool_results)} tool(s) — synthesizing...", state="running")
                    msgs2 = build_messages_for_llm(conv_id, store, system_prompt)
                    msgs2.append({"role": "user", "content": "Based on the tool results above, summarize what you found and suggest next steps."})
                    synthesis = ""
                    for chunk, full in _run_stream(llm, msgs2, agent.get_tool_definitions(),
                                                    llm_config.temperature, llm_config.max_tokens):
                        if st.session_state.cancel_requested:
                            break
                        synthesis = full
                    if not st.session_state.cancel_requested and synthesis.strip():
                        response_placeholder.markdown(f"{clean_full}\n\n{synthesis}")
                        add_assistant_message(conv_id, synthesis, store=store)
                        full_text = f"{clean_full}\n\n{synthesis}"
                    status.update(label=f"{len(tool_results)} tool(s) executed", state="complete")

                st.session_state.stream_state = None

                if tool_results:
                    st.rerun()

            except Exception as e:
                st.session_state.stream_state = None
                status.update(label="Error", state="error")
                st.error(f"Error: {e}")
                add_assistant_message(conv_id, f"❌ Error: {e}", store=store)

        last_df, last_sql = _get_last(conv_id)
        if last_df is not None:
            with st.expander("📊 Results & Charts", expanded=True):
                st.dataframe(last_df, use_container_width=True, height=250)
                render_dataframe_toolbar(last_df, last_sql)
                render_chart_controls(last_df, conv_id)
                st.markdown("**💡 Suggested next:**")
                _render_followup_chips(last_df, last_sql or "", conv_id)


def _render_empty_state():
    """Render the empty-state CTA: load samples or upload a file."""
    st.markdown(
        """<div style="text-align:center; padding: 40px 20px; max-width: 600px; margin: 0 auto;">
        <h2 style="margin-bottom: 8px;">Get started in one click</h2>
        <p style="color:#94a3b8; margin-bottom: 24px;">Try the app instantly with sample data, or load your own.</p>
        </div>""",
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
            if st.button("✅ Overwrite", type="primary", use_container_width=True, key="confirm_overwrite"):
                st.session_state["force_overwrite"] = True
                st.rerun()
        with cc_cols[1]:
            if st.button("✕ Skip samples", use_container_width=True, key="cancel_overwrite"):
                st.session_state["force_overwrite"] = "skip"
                st.rerun()
        st.divider()

    cols = st.columns(3)
    with cols[0]:
        if st.button("📦 Load All Samples", type="primary", use_container_width=True, key="load_all_samples"):
            if pending_force == "skip":
                st.toast("Skipped — sample tables already exist", icon="ℹ️")
            else:
                with st.spinner("Loading samples..."):
                    ok = _load_samples(force=bool(pending_force))
                if ok:
                    st.toast("✅ Loaded 3 sample datasets", icon="📊")
                    if "force_overwrite" in st.session_state:
                        del st.session_state["force_overwrite"]
                    st.session_state["pending_prompt"] = "Show me a summary of each sample table"
                    st.rerun()
                else:
                    st.error("Failed to load samples")
    with cols[1]:
        with st.popover("📂 Load Single Sample", use_container_width=True):
            for label in SAMPLE_DATASETS:
                tname = safe_table_name(label)
                in_use = tname in existing
                suffix = "  *(already loaded)*" if in_use else ""
                if st.button(
                    f"{label}{suffix}",
                    key=f"sample_{label}",
                    use_container_width=True,
                    disabled=False,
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
                        st.session_state["pending_prompt"] = f"Show me a summary of {tname}"
                        st.rerun()
                    else:
                        st.error("Collision — use Overwrite button above")
    with cols[2]:
        with st.popover("📤 Upload File", use_container_width=True):
            uploaded = st.file_uploader("CSV or Parquet", type=["csv", "parquet", "pq"], key="empty_state_upload")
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
                        _set_last(df, f"SELECT * FROM {tname}", cid)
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
        "📊 Show me a summary of the data",
        "🔍 What tables are available?",
        "📈 Show trends by month",
        "🏆 Find the top 10 by revenue",
    ]
    pcols = st.columns(2)
    for i, p in enumerate(example_prompts):
        with pcols[i % 2]:
            if st.button(p, use_container_width=True, key=f"ex_{i}"):
                st.session_state["pending_prompt"] = p.split(" ", 1)[1] if " " in p else p
                st.rerun()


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
            stable = hashlib.md5(f"{conv_id}:{sql}:{sug}".encode()).hexdigest()[:8]
            if st.button(sug, key=f"followup_{stable}", use_container_width=True):
                st.session_state["pending_prompt"] = sug
                st.rerun()


def _render_query_history(conv_id: str):
    """Render a compact history dropdown above the chat input."""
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
                stable = hashlib.md5(f"{conv_id}:{sql}".encode()).hexdigest()[:8]
                if st.button("▶", key=f"hist_{stable}", help="Re-run this query"):
                    st.session_state["pending_prompt"] = f"/sql {sql}"
                    st.rerun()


def main():
    st.set_page_config(
        page_title="QueryDesk",
        page_icon="◈",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown(DARK_CSS, unsafe_allow_html=True)
    init_session_state()

    store = st.session_state.store
    active_model = render_sidebar(store)

    conv_id = st.session_state.current_conversation_id
    conv = store.get_conversation(conv_id)
    if conv:
        title = conv.title[:60] + "..." if len(conv.title) > 60 else conv.title
        st.markdown(
            f"<div style='padding: 0 24px; margin-bottom: 4px;'>"
            f"<h2 style='color: #f8fafc; margin: 0;'>{title}</h2>"
            f"<p style='color: #64748b; font-size: 12px; margin: 2px 0 0 0;'>"
            f"</p></div>",
            unsafe_allow_html=True,
        )

    msgs = store.get_messages(conv_id)
    has_user_msgs = any(m.role == MessageRole.user for m in msgs)
    if not has_user_msgs:
        _render_empty_state()
    else:
        display_conversation(conv_id, store)

    _render_query_history(conv_id)

    if st.session_state.stream_state is not None:
        ac1, ac2 = st.columns([6, 1])
        with ac1:
            st.markdown(
                "<div style='background:#1e293b;border:1px solid #6366f1;border-radius:10px;"
                "padding:10px 14px;color:#cbd5e1;font-size:14px;'>"
                "🤖 <b>AI is thinking</b> — please wait…"
                "</div>",
                unsafe_allow_html=True,
            )
        with ac2:
            if st.button("✕ Cancel", type="secondary", use_container_width=True, key="global_cancel"):
                st.session_state.cancel_requested = True
                st.rerun()

    pending = st.session_state.pop("pending_prompt", None)
    prompt = st.chat_input(
        "Ask about your data or type / to run a command...",
        key=f"chat_input_{conv_id}",
    )
    if pending and not prompt:
        prompt = pending
    if prompt:
        handle_prompt(prompt, conv_id, store, active_model)

    last_df, last_sql = _get_last(conv_id)
    if last_df is not None and msgs and any(m.role == MessageRole.user for m in msgs):
        with st.expander("📋 Quick reference (latest)", expanded=False):
            st.caption(f"{len(last_df):,} rows × {len(last_df.columns)} cols · `{last_sql or 'no SQL'}`")
            _render_followup_chips(last_df, last_sql or "", conv_id)

    


if __name__ == "__main__":
    main()
