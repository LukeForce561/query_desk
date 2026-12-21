# QueryDesk — Agent Context

## Project
Local-first, agentic BI harness. Streamlit UI + DuckDB store + LLM tools + plugin system.

## Architecture
```
query_desk/
├── app.py                 # Streamlit entry point (main UI, prompt handler, ReAct loop)
├── db.py                  # ConversationStore (DuckDB persistence, write-locked for thread safety)
├── models.py              # Pydantic models (Conversation, Message, Connection, LLMModel, etc.)
├── __main__.py            # CLI entry point (querydesk command)
├── data/
│   ├── samples.py                  # 3 demo datasets (sales_orders, customers, web_events)
│   └── suggestions.py              # Follow-up suggestions, PII detection, error hints
├── llm/
│   ├── base.py                      # Abstract LLMProvider + StreamChunk types
│   ├── ollama_provider.py           # Ollama (local) provider
│   └── openai_compatible.py         # OpenAI, Anthropic, Groq, DeepSeek, etc. + URL normalization
├── plugins/
│   ├── __init__.py                  # PluginRegistry, Plugin base, PluginContext, discovery
│   └── builtins/
│       ├── rest_api.py              # Call any HTTP endpoint
│       ├── python_transform.py      # Run Python on the last result
│       ├── notify.py                # Send to webhooks (with PII masking)
│       └── render_viz.py            # Render Plotly specs + pin to gallery
├── tools/
│   ├── agent_router.py              # Tool dispatch (run_sql, generate_chart, list_tables, summarize, + plugins)
│   ├── comparison.py                # DataFrame diff for saved-query comparison
│   ├── context.py                   # Schema compression + message window
│   ├── limits.py                    # Rate limiter + query cost caps
│   ├── safety.py                    # sqlparse + READ ONLY session enforcement
│   ├── schema_discovery.py          # Introspect DB schemas
│   ├── sql_executor.py              # SQLAlchemy + auto-LIMIT + cancellation
│   └── connection_manager.py
├── viz/
│   ├── recommender.py               # Heuristic chart recommendation
│   └── chart_editor.py              # User-configurable chart builder (type, columns, aggregation)
├── scheduler/
│   └── job_manager.py               # APScheduler (SQL + REST jobs, retries, run history)
├── ui/
│   ├── styles.py                    # Dark theme CSS
│   ├── chat.py                      # Message rendering
│   ├── sidebar.py                   # Tabbed sidebar (Chat/Data/Tools)
│   └── buttons.py                   # Button taxonomy: primary/secondary/danger/icon
├── utils/
│   ├── secrets.py                   # OS keyring wrapper for API keys
│   └── costs.py                     # Per-model cost estimation
└── tests/                           # 195 tests, 46% coverage
```

## Key Files

| File | Purpose |
|------|---------|
| `app.py` | Main Streamlit app. `handle_prompt()` routes user input (commands vs LLM). `_handle_llm_query()` streams LLM + processes tool calls in a ReAct loop. Empty-state CTA, follow-up chips, dashboard view, settings export, plugin audit logging, code-executed panel. |
| `db.py` | `ConversationStore` — DuckDB-backed CRUD. Write-locked (threading.Lock) for safe concurrent access from the scheduler thread. Date/datetime/Decimal safe JSON encoding. |
| `data/suggestions.py` | `suggest_followups()`, `has_pii()` (word-boundary regex for email/phone/SSN/credit-card/geo/etc.), `explain_error()`. |
| `llm/base.py` | Abstract `LLMProvider` + `StreamChunk` dataclass hierarchy (`TextChunk`, `ToolCallChunk`). |
| `llm/ollama_provider.py` | Local Ollama via `ollama` Python client. Auto-detects installed models. |
| `llm/openai_compatible.py` | OpenAI, Anthropic, Groq, DeepSeek, OpenRouter, Together, or any OpenAI-compatible endpoint. URL normalization via `_normalize_base_url()` strips `/chat/completions` etc. so users can paste either a host root or a full endpoint. |
| `tools/agent_router.py` | `AgentRouter` with `get_tool_definitions()` and `execute_tool()`. Merges built-in tools with the plugin registry. Dispatches to plugins for unknown tool names. Audit-logs every plugin execution (source="plugin"). |
| `tools/safety.py` | `validate_read_only()` uses `sqlparse` to reject multi-statement input and check the first verb is in `READ_ONLY_VERBS` (SELECT, WITH, VALUES, SHOW, DESCRIBE, EXPLAIN, PRAGMA). Has a regex fallback if `sqlparse` is missing. |
| `tools/sql_executor.py` | `SQLExecutor` — wraps SQLAlchemy engines. `execute_to_df()` with auto-LIMIT. Cancellation via raw DBAPI. `enforce_row_limit()` auto-appends LIMIT 5000 to SELECT/WITH/VALUES. |
| `tools/schema_discovery.py` | `discover_schema(connection_string, dialect, engine=None)` — introspects tables/columns/PKs/FKs/indexes/samples. |
| `tools/limits.py` | `RateLimiter` (sliding window), `RateLimitRegistry` (per-connection DB limits, global LLM limits), `QueryCostConfig` (max rows/seconds per connection). |
| `tools/context.py` | `compress_schema()` (keyword-overlap ranking), `build_messages_for_llm()` (rolling window). |
| `tools/comparison.py` | `diff_dataframes()` — row/column/numeric deltas for comparing two result sets. |
| `plugins/__init__.py` | `Plugin` abstract base, `PluginContext` dataclass, `PluginRegistry`. Discovery from `builtins/` and `~/.querydesk/plugins/`. |
| `plugins/builtins/` | 4 built-in plugins: `rest_api`, `python_transform`, `notify` (PII-masked), `render_viz` (Plotly). |
| `viz/recommender.py` | Heuristic chart recommendation (temporal→line, cat→bar/pie, 2 numeric→scatter). |
| `viz/chart_editor.py` | `ChartConfig` + `build_chart()` for the user-facing chart editor (type/columns/aggregation/title). |
| `scheduler/job_manager.py` | APScheduler background scheduler. `run_sql_job()` and `run_rest_job()` with retry backoff. `_dispatch_job()` routes based on `job_type`. |
| `ui/styles.py` | Dark theme CSS (Slate/Indigo palette), Inter font, responsive tweaks, accessibility (`*:focus-visible`, `prefers-reduced-motion`). |
| `ui/sidebar.py` | Tabbed sidebar: **Chat** (AI Model, Conversations, Saved Queries, Command Palette) / **Data** (Connections, Quick Upload, Recent Files, Pinned Charts) / **Tools** (Jobs, Plugins, Audit Log, Backup). |
| `ui/chat.py` | Message rendering (user/assistant bubbles, tool badges, dataframes, Plotly charts, PII warnings). |
| `ui/buttons.py` | 4-role button taxonomy: `primary()`, `secondary()`, `danger()`, `icon()`. Ensures consistent `type=`, `help=`, and `use_container_width=`. |
| `utils/secrets.py` | OS keyring wrapper (`set_credential`, `get_credential`, `delete_credential`). Falls back to DuckDB column if keyring is unavailable. |
| `utils/costs.py` | `estimate_cost(model, input_text, output_text)` — approximate token count + per-model USD pricing for OpenAI/Anthropic/Groq/etc. |
| `tests/` | 195 tests, 46% coverage. See `tests/` directory and `CONTRIBUTING.md`. |

## Data Flow

1. User types prompt → `handle_prompt()` → `add_user_message()`
2. If `/command`: `_handle_command()` → direct execution
3. If natural language: `_handle_llm_query()` → build `messages` list → `LLMProvider.stream_chat()` → stream to placeholder
4. After streaming: `process_tool_calls()` dispatches via `AgentRouter.execute_tool()`
5. `_execute_native_tool_call()` runs each tool, persists the result, records in `query_audit`, updates `last_df` for SQL/plugin runs
6. `_reflect_and_continue()` runs a Plan→Act→Observe→Reflect loop (max 5 rounds) until the model produces a final answer
7. `st.rerun()` → `display_conversation()` renders the full transcript with messages, dataframes, and charts

## Tool Call Format

LLMs call tools using two formats:
- **Native function calling** (OpenAI, Anthropic): JSON tool definitions in the request, structured `tool_calls` in the response
- **Text-tag fallback** (for models without reliable native tool support): `<function=name>{json}</function>` parsed from the text

`AgentRouter.execute_tool()` accepts both. The `Plugin` system uses the same dispatch path — plugins appear as tool calls in `get_tool_definitions()`.

## Commands

| Command | Handler | Description |
|---------|---------|-------------|
| `/load <path>` | `_handle_command` | Load CSV/Parquet into local DuckDB |
| `/sql <query>` or `/sql <conn>: <query>` | `_handle_command` | Run raw SQL |
| `/export` | `_handle_command` | Export last results (CSV/Parquet/Excel/JSON/Markdown) |
| `/new` | `_handle_command` | New conversation |
| `/clear` | `_handle_command` | Clear current conversation |
| `/help` | `_handle_command` | Show help |

## Connection Flow

1. User enters connection details in sidebar
2. `_register_connection()` → `ConnectionManager.test_connection()` → `discover_schema()` → save to `ConversationStore`
3. `SQLExecutor.register_engine()` stores the engine for query execution
4. System prompt includes schema for LLM context

## LLM Provider Config

- **Sidebar split into two sections**: 🦙 Local (Ollama) primary, ☁️ Cloud APIs secondary
- **Multi-model registry** (DB-backed): users can save any number of models and switch the active one in 1 click
- **Ollama section auto-detects installed models** via `ollama.list()` and shows one-click ➕ to save each
- Each saved model has: name, provider_type, base_url, api_key, model, temperature, max_tokens
- API key stored in OS keyring (macOS Keychain, Windows Credential Manager, Linux Secret Service); falls back to DuckDB if keyring unavailable
- Active model name shown at the top of the sidebar ("● name") and in chat header ("🤖 {model name} thinking…")
- Edit / Test / Delete actions per row (✏️ / 🔗 / 🗑️)
- `_is_llm_configured()` accepts either `LLMProviderConfig` or `LLMModel`

## UX Features

- **Empty state CTA**: 3 cards (Load All Samples, Load Single, Upload File)
- **Sample data**: 3 deterministic datasets (sales_orders 1436 rows, customers 150 rows, web_events 315 rows) loadable in one click
- **Collision-safe loading**: if a sample table already exists, asks before overwriting
- **Follow-up chips**: After every query result, 3-4 contextual suggestions
- **Query history**: Per-conversation scrollback with one-click re-run
- **Conversation search**: text filter in conversation list
- **Smart SQL errors**: Multi-dialect error hints
- **PII detection**: Word-boundary regex; flags email/phone/ssn/health/geo/etc.
- **PII redaction in system prompt**: schema dump marks PII columns with `[PII — do not echo verbatim]` and adds safety rules
- **Per-conversation state**: `last_df`, `last_sql`, `query_history` keyed by `conv_id`
- **Loaded tables panel**: shows all tables in `_local` with row counts and column preview; drop-all with confirm
- **Persistent DuckDB**: file-based `~/.querydesk/local_cache.duckdb`
- **Cancel button**: visible during streaming
- **SQL editor**: Edit any past query, pick connection, re-run
- **Schema engine reuse**: `discover_schema()` accepts pre-built engine; uses parallelism for multi-table introspection
- **Destructive confirmations**: delete conv, drop tables, delete model, remove connection all require 2-click confirm
- **Recent files sidebar**: shows last 5 loaded file names
- **Commands quick-ref sidebar**: shows available `/` commands
- **Settings backup**: Export/import connections and models as JSON
- **Tabbed sidebar**: 3 tabs (Chat / Data / Tools) reduce scroll
- **Code-executed panel**: Highlights python_transform invocations with collapsible code display
- **Command palette**: Quick-action sidebar panel

## Safety

- **Layered SQL defense**:
  - `sqlparse` multi-statement rejection (with regex fallback)
  - Read-only verb allow-list: `SELECT`, `WITH`, `VALUES`, `SHOW`, `DESCRIBE`, `EXPLAIN`, `PRAGMA`
  - READ ONLY transaction pinning where the dialect supports it (SQLite `PRAGMA query_only`, Postgres/MySQL `SET TRANSACTION READ ONLY`)
  - DDL/DML blocklist on scheduled jobs
  - No write-fallback in the agent
- **Per-connection limits**: `max_rows` (default 5000, hard ceiling 50,000), `max_seconds` (default 30)
- **Rate limiting**: Sliding-window `RateLimiter` per connection (120 RPM) and globally for LLMs (60 RPM)
- **Query audit log**: `query_audit` table records connection, SQL, source (agent/editor/job/plugin), row count, duration, success, error, timestamp
- **PII detection**: Word-boundary regex in `data/suggestions.py::has_pii`
- **Plugin audit logging**: Every plugin execution is recorded in `query_audit` with `source="plugin"` and the tool name + params
- **Plugin safety**: `python_transform` runs arbitrary Python but the code is shown in a highlighted "⚠️ Code executed" panel. `notify` masks PII columns to `***` when previewing data.

## Viz Recommendation Logic

`recommend_chart(df)` → heuristics:
1. Temporal + Numeric → `px.line`
2. Categorical (≤6 unique) + Numeric → `px.pie`
3. Categorical (7+ unique) + Numeric → `px.bar`
4. 2+ Numeric → `px.scatter`
5. 1 Numeric → `px.histogram`
6. String + Numeric → `px.bar`

The chart editor in `viz/chart_editor.py` exposes all chart types, column pickers, aggregation, title, and labels for explicit user control.

## Testing

- 195 tests across 8 test files
- 46% overall coverage
- Pure unit tests: `test_safety.py`, `test_pii.py`, `test_row_limit.py`, `test_limits.py`, `test_costs.py`, `test_convert_tools.py`
- Stateful tests: `test_store.py`, `test_agent_router.py`, `test_plugins.py`
- Characterization test: `test_url_normalization.py`
- Run: `pytest` or `pytest --cov=query_desk`

## Important Notes

- `ConversationStore` uses DuckDB (`store.duckdb`) for persistence
- Streamlit runs on `127.0.0.1:8501` only (local-first)
- All API keys stored in OS keyring (local-only, no telemetry)
- No telemetry, no external tracking
- License audit: all deps are MIT/Apache-2/BSD; no AGPL/GPL/SSPL
- Write lock (`threading.Lock`) on `ConversationStore` ensures safe concurrent access from the scheduler thread
- `atexit` handler cleans up background workers and closes the store

## Recent Fixes (Session 2026-07-08)

- **H5 Button taxonomy**: Created `ui/buttons.py` with 4-role model (primary/secondary/danger/icon); migrated all 63 button call sites; destructive confirms no longer styled as primary.
- **R0 Packaging**: Added `requests>=2.31` and `numpy>=1.26`; removed dead `pydantic-settings`.
- **R1 DuckDB concurrency**: Added `threading.Lock` to all write methods; removed `duckdb.close()` calls that closed the library's global state.
- **R4 atexit**: Registered handler to shut down `JobManager` and close `ConversationStore` on process exit.
- **R5 URL normalization**: Restored `_normalize_base_url()` that strips `/chat/completions` etc. (Groq/DeepSeek users pasting full URLs no longer double-append).
- **R2 Plugin security**: Added audit logging in `AgentRouter` for plugin dispatch; `notify` plugin now masks PII columns; "⚠️ Code executed" panel in chat UI for `python_transform`.
- **R3 Session state cleanup**: Added `_reset_per_conversation_state()` called on conversation switch and `/new`/`/clear`.
- **Testing**: Built infrastructure (pytest, conftest.py, dev deps); added 195 tests (46% coverage).
- **Documentation**: Rewrote README.md, created PLUGINS.md, updated AGENTS.md.
