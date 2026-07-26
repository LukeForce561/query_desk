# QueryDesk — Build Decisions & Progress

This file tracks the incremental journey toward a world-class local-first agentic BI harness. It records what was changed, why, and any course-corrections made along the way.

## Locked direction

- Target users: analysts, developers, and business users — balanced.
- Scope: local-first now; data models designed so team features can be added later without re-architecture.
- LLM parity: Ollama, OpenAI-compatible, and Anthropic all reach first-class status simultaneously.
- Safety: maximum hardening (defense-in-depth SQL safety, query cost limits, rate limiting, audit log).

---

## Phase 0 — Stop the bleeding (COMPLETED)

### F1: Re-register persisted connections on startup
**What:** `app.py` now iterates `store.list_connections()` and re-registers each engine in `SQLExecutor` at startup, skipping `_local` (already registered) and ignoring failures per connection.

**Why:** Persisted connections appeared in the sidebar after restart but raised `Connection 'X' not found` when queried, because `SQLExecutor._engines` is session-scoped and only `_local` was rebuilt.

**Decision:** Rebuild all engines at init time rather than lazily. This makes the app state self-healing after every restart.

### F2: Fix DuckDB row counts + cap scans
**What:** `tools/schema_discovery.py` now actually returns `duckdb_tables().estimated_size`, and `_count_table()` uses a subquery `SELECT COUNT(*) FROM (SELECT 1 FROM "{table}" LIMIT {cap}) t` so discovery never full-scans a 100M-row table.

**Why:** The DuckDB fast path was dead code (always returned `None`), and `COUNT(*)` per table could block discovery on large databases.

**Decision:** Capped count is good enough for schema context — the LLM only needs magnitude. Small tables get exact counts; large tables report the cap value.

### F3: Persist query history, last results, and pin charts
**What:**
- Added `query_history` table; `last_results` table + Parquet file storage; chart delete/gallery methods.
- `_record_query()` and `_set_last()` now persist; `_get_last()` and `_render_query_history()` load from store.
- Added a "📌 Pin" button in the chart panel and a "📌 Pinned Charts" sidebar gallery.

**Why:** Previously these vanished on every page refresh, which felt broken even though messages persisted.

**Decision:** Store DataFrames as Parquet files keyed by conversation_id rather than in DuckDB binary columns — preserves dtypes and keeps the DB lightweight.

### F4: Hard SQL safety (sqlparse + READ ONLY + job blocklist)
**What:**
- New `tools/safety.py`: `validate_read_only()` uses `sqlparse` to reject multi-statement input and checks the first verb is in the read-only allow-list.
- `SQLExecutor` now pins connections to READ ONLY where the dialect supports it (SQLite `PRAGMA query_only`, Postgres/MySQL `SET TRANSACTION READ ONLY`).
- Removed the write-fallback branch in `execute_to_df()`.
- `job_manager.run_sql_job()` validates its SQL with the blocklist before executing.

**Why:** The previous first-token regex could be bypassed by comment tricks, and a write-fallback branch could silently commit DDL/DML.

**Decision:** Layered defense. Blocklist first (dialect-independent), READ ONLY second (catches writable CTEs/parser slips), no fallback third.

### F5: Real DBAPI-level cancellation
**What:** `SQLExecutor._run_cancellable()` opens a raw DBAPI connection, runs the query in a daemon thread, and calls `interrupt()`/`cancel()` on timeout.

**Why:** The old ThreadPoolExecutor timeout only stopped waiting; the DB query kept running on a leaked thread.

**Decision:** Use raw DBAPI connections for execution so we have a handle to cancel. Build DataFrames from cursor results. Error text now indicates whether cancellation used DB-level interrupt or thread-abandon fallback.

### F6: Provider errors raise, not stream
**What:**
- Added `LLMProviderError` in `llm/base.py`.
- All three providers now raise `LLMProviderError` on failures instead of yielding `"Error: ..."` into the response text.
- `_run_stream()` re-raises provider errors; `_handle_llm_query()` shows `st.error` with a retry button.

**Why:** Streaming errors as model output persisted them as assistant messages and confused subsequent agent rounds.

**Decision:** Treat provider failures as first-class errors. The retry button stores the failed prompt in `pending_prompt` and reruns it.

### F7: Query cost limits
**What:** `tools/limits.py` provides `QueryCostConfig` with per-connection `max_rows` and `max_seconds`. The executor auto-appends LIMIT and truncates fetched rows; explicit `LIMIT` in SQL cannot exceed the hard ceiling of 50,000.

**Why:** Prevents a single runaway query from returning millions of rows or running for minutes.

**Decision:** Per-connection limits are configured via the `limits` parameter on `register_engine()`; a future settings UI can write these to the connection row.

### F8: Rate limiting
**What:** `tools/limits.py` provides a sliding-window `RateLimiter` and `RateLimitRegistry`. The executor checks DB rate limits per connection; the LLM streaming path checks a global LLM rate limit.

**Why:** Prevents runaway agent loops or tight retry cycles from hammering APIs/databases.

**Decision:** In-memory rate limiter is sufficient for a local-first single-user app; no external store needed. Defaults are 120 DB RPM per connection and 60 LLM RPM.

### F9: Audit log
**What:**
- Added `query_audit` table recording connection, SQL, source (agent/editor/job), row count, duration, success, error, timestamp.
- Explicit logging in `AgentRouter`, `/sql`, editor, and `job_manager`.
- Added a "📜 Query Audit Log" viewer in the sidebar.

**Why:** Users need visibility into what SQL was executed against their databases.

**Decision:** Blocked DDL (Layer 1) is NOT logged because it never reached the DB. If a security audit of *attempts* is needed later, it should be a separate `security_attempts` table.

---

## Learnings / plan updates so far

1. **DuckDB `estimated_size` can be 0 for freshly created tables.** The `_quick_row_count` path still returns the value; if it's 0 or None, `_count_table` runs the capped scan. This is fine — freshly loaded local files are small anyway.

2. **Raw DBAPI execution changes how some edge-case types are returned.** Pandas builds DataFrames from cursor rows, which is fine for DuckDB/SQLite/Postgres. We should watch for Decimal/date types in larger dialects.

3. **The old text-tag tool-call system is still in place.** Phase 1 will replace it with native function-calling end-to-end while keeping text-tag fallback for small local Ollama models that lack reliable tool support.

4. **PyArrow is already a dependency** — using Parquet for result persistence required no new packages.

---

## Phase 1 — Agentic engine (COMPLETED)

### A1: Native tool-calling architecture
**What:** `LLMProvider.stream_chat` now yields `StreamChunk` objects (`TextChunk` or `ToolCallChunk`) instead of plain text. Providers accumulate streaming tool-call deltas internally and emit complete tool calls. Text-tag parsing is retained only as a fallback for small local models that lack reliable native tool support.

**Why:** The previous architecture forced every provider to translate native tool calls into `<function=name>{args}</function>` text tags and then re-parse them with regex. This was lossy, brittle, and silently swallowed malformed JSON.

**Decision:** Keep the abstract base provider-agnostic. Each provider emits fully-formed `ToolCallChunk`s with stable IDs; the app stores them as `ToolCall` models with matching IDs. This makes the OpenAI/Anthropic tool-calling paths first-class rather than second-class.

### A2: Anthropic native tool support
**What:** `AnthropicProvider` now converts OpenAI-style tool definitions to Anthropic's `input_schema` format, sends `tools` in the request body, and parses streaming `content_block_start` / `content_block_delta` / `content_block_stop` events to emit `ToolCallChunk`s.

**Why:** Previously Anthropic had zero tool support, breaking parity.

**Decision:** Convert tool schemas at request time rather than maintaining two schemas. For tool-result round-trips, map `role: tool` messages to Anthropic user messages containing `<tool_result>` blocks.

### A3/A4: ReAct-style loop + tool-error retry
**What:** `_handle_llm_query` now runs an explicit Plan → Act → Observe → Reflect loop via `_reflect_and_continue()`. The reflection prompt tells the model to review results, retry failed SQL, and decide if another tool is needed. It includes error messages and zero-row notes.

**Why:** The old loop used a fixed "summarize what you found" prompt that discouraged self-correction.

**Decision:** Reflection prompt is dynamic and includes explicit instructions to fix failed queries and retry. The loop is capped at 5 rounds with a clear status label per round.

### A5: Context management
**What:**
- New `tools/context.py`: `compress_schema()` ranks tables by keyword overlap with the user's prompt and returns the most relevant subset (default 30 tables).
- `build_messages_for_llm()` now keeps up to 20 recent messages and notes when older context was dropped.

**Why:** Schema dumps for large databases and long conversations could blow up the context window.

**Decision:** Keyword-based schema compression is cheap and effective for the common case. Full LLM-based rolling summarization of old messages is deferred; the message window increase handles most practical conversation lengths.

### A6: Richer schema discovery
**What:** `tools/schema_discovery.py` now captures primary keys, foreign keys, indexes, nullability, and 3-row PII-redacted samples per table. DuckDB uses `information_schema` queries (including `referential_constraints` for FKs); Postgres/MySQL/SQLite use the SQLAlchemy inspector.

**Why:** The LLM couldn't infer joins because the old schema only had table/column names and counts.

**Decision:** Surface PK/FK/IDX directly in the system prompt so the model knows how tables relate. Samples are redacted using the existing PII detector.

### A7: Verify-before-answer
**What:** `_verify_result()` runs lightweight heuristic checks after `run_sql`: zero rows, missing temporal column for time questions, missing numeric column for aggregate questions, missing breakdown column for "by" questions. Issues are injected into the reflection prompt.

**Why:** Catches cases where the model writes syntactically valid SQL that doesn't actually answer the user's question.

**Decision:** Keep verification cheap and rule-based; no extra LLM call. Heuristics cover the most common failure modes.

---

---

## Phase 2 — BI polish (COMPLETED)

### B1: Dashboard view
**What:** Added `view_mode` session state with a "📊 Dashboard" button. `_render_dashboard()` displays pinned charts from `chart_gallery` in a responsive 2-column grid with titles and source SQL captions.

**Why:** Pinned charts were buried in the sidebar; users need a single place to monitor KPIs.

**Decision:** Dashboard is read-only for now; editing charts still happens inside the chat flow. A future iteration can add drag-to-reorder and date-range filters.

### B2: Chart editor
**What:** New `viz/chart_editor.py` with `ChartConfig` and `build_chart()`. The chart panel now exposes pickers for chart type, X/Y/color columns, aggregation, orientation, title, axis labels, and color. Replaced the old heuristic `recommender.py` first-selection logic.

**Why:** Heuristic chart selection often picked the wrong column or aggregation, forcing users to re-prompt.

**Decision:** Give users explicit control while still defaulting reasonable values based on column types. Keep Plotly as the renderer; configuration is stored in `chart_gallery.plotly_json`.

### B3: Saved queries library
**What:**
- Added `saved_queries` table and CRUD in `db.py`.
- Results toolbar has a "⭐ Save Query" form (name + tags).
- Sidebar has a "⭐ Saved Queries" panel listing saved queries with run/delete actions.

**Why:** Analysts rerun the same KPI queries repeatedly; a library removes the need to remember SQL.

**Decision:** Store SQL text + connection name (lightweight). Results are recomputed on run so they stay fresh. Tags are a simple comma-separated string.

### B4: Export beyond CSV
**What:** Results toolbar now has a "📤 Export" popover supporting CSV, Parquet, Excel, JSON, and Markdown downloads plus disk save. Added `openpyxl` and `tabulate` dependencies.

**Why:** Business users expect Excel/Parquet; Markdown is useful for pasting into docs.

**Decision:** Chart PNG export is handled by Plotly's built-in modebar download button; static image export via Kaleido is deferred to avoid a heavy optional dependency.

### B5: Result comparison
**What:** New `tools/comparison.py` with `diff_dataframes()` and `format_diff_summary()`. The Saved Queries panel can compare two saved queries, showing row counts, column overlap, numeric deltas, and row-level overlap.

**Why:** Comparing two result sets (e.g., this week vs last week) is a common BI task.

**Decision:** Lightweight in-sidebar comparison; full diffing of very large results is capped and best done by writing explicit SQL joins.

### B6: Conversation organization
**What:**
- `Conversation` model now has `folder`, `tags`, `pinned`, and `archived` fields.
- `db.py` migrated the table and added `update_conversation_metadata()` plus filtered `list_conversations()`.
- Sidebar conversation list now supports folder filter, tag filter, archived toggle, pin/unpin, and inline folder/tag editing.
- Chat header shows folder/tags/pin metadata.

**Why:** As users accumulate many conversations, they need ways to organize and surface the important ones.

**Decision:** Simple folder strings (not a separate folders table) keeps the model flat. Tags are comma-separated. Pinned conversations sort to the top.

---

---

## Phase 3 — Power-user UX & ops (COMPLETED)

### P2/P3: Responsive layout + accessibility
**What:** Added CSS media queries to shrink the sidebar and widen chat bubbles on narrow viewports, `:focus-visible` outlines for keyboard navigation, and `prefers-reduced-motion` support for the spinner.

**Why:** Streamlit defaults are not mobile-friendly and focus indicators are invisible in dark themes.

**Decision:** Pure CSS improvements; no custom components needed yet.

### P6: Onboarding / empty-state guidance
**What:** Rewrote `_render_empty_state()` with a hero header, four feature cards (Natural language, Connect databases, Charts & dashboards, Local-first), and clearer "Get started" actions.

**Why:** The previous empty state was functional but did not explain what QueryDesk does for first-time users.

**Decision:** Keep actions one-click; advanced onboarding tour deferred until command palette/shortcuts are added.

### P1: Command palette
**What:** Added a "⌨️ Command Palette" expander in the sidebar with quick actions: New conversation, Clear current conversation, Toggle dashboard view, Load sample data, Show help. Also added a shortcut reference inside the palette.

**Why:** Power users need fast navigation without scrolling or typing commands.

**Decision:** Use a selectbox palette that resets its own state after triggering an action to avoid rerun loops. Native browser keyboard shortcuts are deferred because Streamlit's architecture makes global hotkey binding complex without a custom component.

### P4: Keyring-backed API key storage
**What:** New `utils/secrets.py` wraps the OS keyring (`querydesk/models` service). `ConversationStore` now stores API keys in the OS keychain when possible and falls back to the database column if keyring is unavailable. Existing plaintext keys are migrated on startup. Deleting a model removes the keyring entry.

**Why:** API keys were stored in DuckDB plaintext, which is acceptable for local-only use but not ideal.

**Decision:** Best-effort keyring with plaintext fallback. This keeps the app working in headless/CI environments while protecting keys on normal desktops. On first run in a terminal-only environment the fallback may leave keys in the DB; users who want full protection can re-save after enabling keyring access.

### P5: Scheduler v2
**What:**
- Added `job_runs` table and `record_job_run()` / `list_job_runs()` / `count_recent_job_failures()` methods.
- `run_sql_job()` now records every execution, including retry count and duration.
- Failed jobs schedule one-time retries with backoff: 60s, 300s, 900s (max 3 retries).
- Sidebar jobs panel shows a failure warning and a "Recent Runs" expander.

**Why:** The old scheduler only kept in-memory results and had no visibility into failures or retries.

**Decision:** Use APScheduler `DateTrigger` retries scheduled from the job function via a module-level scheduler reference. Retry state is ephemeral (not persisted across restarts), which is acceptable for a local scheduler; persistent retry state would add significant complexity.

### P7: Batch import/export of connections and models
**What:** Added `export_settings()` and `import_settings()` to `ConversationStore`, plus a "💾 Settings Backup" expander in the sidebar. Exports connections and LLM models to JSON; API keys are excluded by default but can be included with a checkbox. Imported connections are re-registered in `SQLExecutor` automatically.

**Why:** Users need a way to back up or migrate their configuration without copying the entire DuckDB store.

**Decision:** Export as plain JSON for portability; exclude API keys by default to avoid accidental leaks. Imports are additive and skip existing names by default.

---

### E4: Conversation export
**What:** Added `export_conversation()` to `ConversationStore` and a "📤 Export" button in the chat header. Exports conversation metadata, all messages, query history, last result preview, and pinned charts as JSON.

**Why:** Users may want to archive or share a conversation outside the app.

**Decision:** Export as structured JSON rather than Markdown so it can be re-imported later if needed. Results include only a 20-row preview to keep exports small.

---

## Phase 4 — Extensibility (COMPLETED)

Focus areas:
1. Plugin tool registry (load custom Python tools).
2. REST job type for scheduled API calls.
3. LLM cost estimation / token counting.
### E2: REST job type
**What:** Added `run_rest_job()` to the scheduler and a "REST API" option in the job creation form. REST jobs perform a scheduled GET request, record rows/preview for JSON list responses, log runs, and retry on failure with the same backoff as SQL jobs. Job dispatch now routes through `_dispatch_job()` based on the stored `job_type`.

**Why:** Users need to ingest external data sources that expose HTTP APIs, not just databases.

**Decision:** Start with simple GET requests. POST bodies, headers, and auth can be added later via a JSON payload field if needed.

### E3: Cost estimation
**What:** New `utils/costs.py` provides approximate token counting and per-model pricing. After each assistant response, `_handle_llm_query()` displays an estimated cost caption (or token counts if no price is known for the model).

**Why:** Paid API users need visibility into spend, especially during iterative analysis with long system prompts.

**Decision:** Character-based approximation is good enough for awareness; precise token counts would require `tiktoken` and per-provider tokenizers. If billing-grade accuracy is needed later, we can swap in real token counting.

### E1: Plugin tools (IMPLEMENTED)
**What:** Added a `query_desk.plugins` package with a `PluginRegistry`, abstract `Plugin` base, `PluginContext` dataclass, and four built-in plugins:
- **`rest_api`** — calls an arbitrary HTTP endpoint (GET/POST/PUT/PATCH/DELETE), returns JSON preview; list responses also surface columns/rows.
- **`python_transform`** — runs a user-supplied Python snippet against the last result DataFrame (with `pd`/`np` available). DataFrame results replace the last result; other values are returned directly.
- **`notify`** — POSTs a message to any webhook URL (Slack-compatible incoming webhooks included), optionally attaching a preview of the last result.
- **`render_viz`** — accepts a Plotly JSON spec, optionally substitutes column-name references with column arrays, renders, and saves to the chart gallery.

**How it works:** `AgentRouter` now takes an optional `plugin_registry`. `get_tool_definitions()` merges the built-in tools with the registry's tool defs. `execute_tool()` falls through to the registry for any unknown tool name. `python_transform` can replace `agent._last_df` so subsequent queries/charts see the new data.

**User plugins:** Drop `.py` files in `~/.querydesk/plugins/` that define `NAME`, `DESCRIPTION`, `PARAMETERS_SCHEMA`, and an `execute(params, context)` function (or subclass `Plugin`). 

**Why:** Users need to extend QueryDesk with company-specific data sources, custom transforms, and notification channels without forking the codebase.

**Decision:** Plugins run on the same process as the app with full local permissions. This is appropriate for a local-first single-user tool but should NOT be loaded from untrusted sources. A future "plugin marketplace" feature would need sandboxing.

---

## Status

All planned phases are complete. The app now has a robust local-first agentic BI core with safety, persistence, dashboards, charts, saved queries, organization, scheduling, and a plugin system.
