# QueryDesk — Agent Context

## Project
Local-first, agentic BI harness. Streamlit UI + DuckDB store + LLM tools.

## Architecture
```
query_desk/
├── app.py              # Streamlit entry point (main UI, prompt handler)
├── db.py               # ConversationStore (DuckDB persistence)
├── models.py           # Pydantic models (Conversation, Message, Connection, etc.)
├── __main__.py         # CLI entry point (querydesk command)
├── state.py            # Session-state helpers shared by app/sidebar (breaks import cycle)
├── data/
│   ├── samples.py              # Sample datasets (sales_orders, customers, web_events)
│   └── suggestions.py          # Follow-up suggestions, PII detection, error hints
├── llm/
│   ├── base.py                  # Abstract LLMProvider interface
│   ├── ollama_provider.py       # Ollama (local) provider
│   ├── stream_adapters.py       # Adapt Ollama response chunks → plain text token stream
│   └── openai_compatible.py     # OpenAI, Anthropic, Groq, etc.
├── tools/
│   ├── connection_manager.py    # SQLAlchemy connection testing
│   ├── sql_executor.py          # Multi-dialect SQL execution
│   ├── sql_guard.py             # Layered read-only SQL validation (pure, no I/O)
│   ├── schema_discovery.py      # Introspect DB schemas (accepts pre-built engine)
│   ├── tool_call_parser.py      # Extract <function=…> tool calls from LLM text (pure)
│   └── agent_router.py          # Tool dispatch (run_sql, generate_chart, etc.)
├── viz/
│   └── recommender.py           # Heuristic chart recommendation (Plotly)
├── scheduler/
│   └── job_manager.py           # APScheduler background jobs
└── ui/
    ├── styles.py                # Dark theme CSS injection
    ├── sidebar.py               # Sidebar: connections, LLM settings, jobs, quick upload
    └── chat.py                  # Message rendering (bubbles, code, tool calls, PII warnings)
```

Top-level `tests/` (9 files) covers the SQL guard, tool-call parser, state helpers, samples, suggestions, recommender, models, schema discovery, row limits, and result fidelity.

## Key Files

| File | Purpose |
|------|---------|
| `app.py` | Main Streamlit app. `handle_prompt()` routes user input. `_handle_llm_query()` streams LLM + processes tool calls. Empty-state CTA, follow-up chips, query history, sample loaders. |
| `db.py` | `ConversationStore` — DuckDB-backed CRUD for conversations, messages, connections, charts, jobs. |
| `state.py` | Session-state helpers shared by `app.py` and `ui/sidebar.py` (one-way import edge replaces the old lazy cycle); Ollama status cache (30s TTL). |
| `data/samples.py` | 3 demo datasets: sales_orders (rolling 180-day window, ~1433–1442 rows, varies by date; uuid ids), customers (150), web_events (315 over 30 hours). |
| `data/suggestions.py` | `suggest_followups()`, `has_pii()` (word-boundary regex), `explain_error()` (multi-dialect). |
| `llm/ollama_provider.py` | Local Ollama via `ollama` Python client. Auto-detects installed models. |
| `llm/openai_compatible.py` | OpenAI, Anthropic, Groq, or any OpenAI-compatible endpoint. |
| `tools/agent_router.py` | `AgentRouter` with `get_tool_definitions()` and `execute_tool()`. Runs `validate_read_only()` before `run_sql`; tool-call *parsing* lives in `tools/tool_call_parser.py`. |
| `tools/sql_executor.py` | `SQLExecutor` — wraps SQLAlchemy engines. `register_engine()`, `execute()`, `execute_to_df()`. Re-validates with `sql_guard` and applies the row limit. |
| `tools/sql_guard.py` | `validate_read_only(sql)` — layered read-only check (masked single-statement + keyword scan + leading-token allowlist). Pure, fail-closed, unit-tested. |
| `tools/tool_call_parser.py` | `_extract_tool_calls()` / `_clean_text()` — pure regex extraction of tool calls from LLM text (moved out of `app.py` for testability). |
| `tools/schema_discovery.py` | `discover_schema(connection_string, dialect, engine=None)` — introspects table names, columns, types, row counts. **Reuses pre-built engine when given** to avoid DuckDB file locks. |
| `viz/recommender.py` | `recommend_chart()` — heuristic: temporal→line, cat→bar/pie, 2 numeric→scatter, string+numeric→bar, 1 numeric→histogram. |
| `ui/styles.py` | Dark theme CSS (Slate/Indigo palette). |
| `ui/sidebar.py` | Sidebar: LLM provider selection, conversation list, connection management, Quick Upload expander. |
| `ui/chat.py` | Renders chat bubbles, code blocks, dataframes, tool call badges, PII warnings. |

## Data Flow
1. User types prompt → `handle_prompt()` → `add_user_message()`
2. If `/command`: `_handle_command()` → direct execution
3. If natural language: `_handle_llm_query()` → build `messages` list → `LLMProvider.stream_chat()` → stream to placeholder
4. After streaming: `process_tool_calls()` → `_extract_tool_calls()` (in `tools/tool_call_parser.py`) parses tool calls from response text
5. `_exec_tool()` → `agent.execute_tool()` → results added as `MessageRole.tool` messages
6. `st.rerun()` → conversation displays all messages

## Tool Call Format
Primary form: `<function=tool_name>{"param": "value"}</function>` (`<tool=…>` and `<tool_call=…>` tags are accepted aliases; the tag body is the params object).
Also accepted (see `tools/tool_call_parser.py` for the exact regexes):
- **Fenced code block** — ```` ```json {"tool": "run_sql", "params": {"sql": "SELECT 1"}} ``` ```` — top-level `"tool"` **or** `"name"` key; nested objects (e.g. `"params"`) are fine.
- **Inline (unfenced) JSON** — flat object only, literal `"tool"` key required, no nested braces: `{"tool": "run_sql", "sql": "SELECT 1"}`. `"name"` is *not* matched inline, and params are only read from a top-level `"params"` key (impossible inline), so an inline call yields just the tool name with `params: {}`.

## Commands
| Command | Handler | Description |
|---------|---------|-------------|
| `/load <path>` | `_handle_command` | Load CSV/Parquet into local DuckDB |
| `/sql <query>` | `_handle_command` | Execute raw SQL against first connection |
| `/export` | `_handle_command` | Export last results to CSV |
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
- **Ollama section auto-detects installed models** via `ollama.list()` and shows one-click ➕ to save each, plus a "Save all" button for bulk add
- **Ollama status**: shows "✓ Running · N model(s) installed"; if Ollama isn't running, offers a manual model-name entry form
- Each saved model has: name, provider_type, base_url, api_key, model, temperature, max_tokens
- API key masked by default with "Show key" toggle; never logged
- Active model name shown at the top of the sidebar ("● name") and in chat header ("🤖 {model name} thinking…")
- Edit / Test / Delete actions per row (✏️ / 🔗 / 🗑️)
- `_is_llm_configured()` accepts either `LLMProviderConfig` or `LLMModel`

## UX Features
- **Empty state CTA**: 3 buttons — Load All Samples, Load Single (popover), Upload File
- **Sample data**: 3 datasets loadable in one click — sales_orders (rolling 180-day window, row count varies by day; uuid ids), customers (150), web_events (315 rows / 30 hours)
- **Collision-safe loading**: if a sample table already exists, asks before overwriting
- **Follow-up chips**: After every query result, up to 4 contextual suggestions
- **Query history**: Per-conversation scrollback with one-click re-run
- **Conversation search**: text filter in conversation list
- **Smart SQL errors**: Multi-dialect error hints
- **PII detection**: Word-boundary regex; flags email/phone/ssn/health/geo/etc.
- **PII redaction in system prompt**: schema dump marks PII columns with `[PII — do not echo verbatim]` and adds safety rules
- **Per-conversation state**: `last_df`, `last_sql`, `query_history` keyed by `conv_id`
- **Loaded tables panel**: shows all tables in `_local` with row counts and column preview; drop-all with confirm
- **Persistent DuckDB**: file-based `~/.querydesk/local_cache.duckdb`
- **Cancel button**: visible right above chat input during streaming
- **SQL editor**: Edit any past query, pick connection, re-run
- **Schema engine reuse**: `discover_schema()` accepts pre-built engine; uses parallelism for multi-table introspection
- **Destructive confirmations**: delete conv, drop tables, delete model, remove connection all require 2-click confirm
- **Recent files sidebar**: shows last 5 loaded file names
- **Commands quick-ref sidebar**: shows available `/` commands

## Safety
- **Layered read-only SQL guard** (`tools/sql_guard.py`): single-statement check on comment/string-masked SQL + write-keyword scan + leading-token allowlist {SELECT, WITH, VALUES, SHOW, DESCRIBE, DESC, EXPLAIN} (EXPLAIN re-validated, `PRAGMA` blocked); enforced in both the `AgentRouter` and `SQLExecutor.execute_to_df`, fail-closed
- **Auto row limit**: queries without LIMIT get `LIMIT 5000` appended (configurable); `OFFSET`-without-LIMIT gets `LIMIT 5000` inserted *before* the OFFSET clause (LIMIT must precede OFFSET in PG/DuckDB/SQLite). Comments **and** string literals are masked (same length) before the LIMIT/OFFSET check — a comment keyword can't suppress the cap or fake an OFFSET; the append never lands inside a trailing comment (it goes on a new line); a real `;` hidden behind a trailing comment is dropped; leading comments don't defeat the anchor; trailing `;` runs are normalized. Accepted masker residuals (pre-existing, dialect-specific): `$$...$$` dollar-quotes, MySQL `#` comments and backslash escapes are not masked
- **PII detection**: word-boundary regex with curated plural tolerance (`emails`, `passwords`, `ips`, …); ambiguous plurals (`tokens` = NLP counts vs API tokens) deliberately unflagged
- **Ollama status cache**: 30s TTL prevents synchronous Ollama pings on every chat
- **Schema discovery parallelism**: 8 workers via ThreadPoolExecutor

## Viz Recommendation Logic
`recommend_chart(df)` → heuristics in order:
1. Temporal + Numeric → `px.line`
2. Categorical (≤6) + Numeric → `px.pie`
3. Categorical (7+) + Numeric → `px.bar`
4. 2+ Numeric → `px.scatter`
5. String + Numeric → `px.bar` (high-cardinality string, i.e. ≥20 uniques)
6. 1 Numeric → `px.histogram`

## Important Notes
- `ConversationStore` uses DuckDB (`store.duckdb`) for persistence
- Streamlit runs on `127.0.0.1:8501` only (local-first)
- API keys are stored plaintext in the DuckDB `llm_models.api_key` column; `~/.querydesk/secrets.yaml` (0600) is created by the CLI as an empty template but is never read
- No telemetry, no external tracking
- License audit: all deps are MIT/Apache-2/BSD; no AGPL/GPL/SSPL
