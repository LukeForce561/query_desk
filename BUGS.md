# QueryDesk Bug Log

> Catalog of bugs found during Phase C of the QA harness and verified-fixed
> during Phase F.
> Severity: **S0** data-loss/security · **S1** functional break · **S2** UX/error-path · **S3** cosmetic.

---

## Final Status (post-Phase F)

| ID | Severity | Surface | Title | Status |
|---|---|---|---|---|
| BUG-DB-001 | S0 | db.py | `delete_conversation` does not unlink Parquet result file | **FIXED** |
| BUG-DB-002 | S0 | db.py | DuckDB read+write concurrency race | **FIXED** |
| BUG-SCH-001 | S1 | scheduler/job_manager.py | `JobManager.shutdown` not idempotent | **FIXED** |
| BUG-SCH-002 | S0 | scheduler/job_manager.py | `_dispatch_job` has `NameError` on `ConversationStore` | **FIXED** |
| BUG-APP-001 | S1 | app.py | `_INLINE_TOOL_RE` regex cannot match nested JSON | **FIXED** |
| BUG-APP-002 | S2 | app.py | `_extract_tool_calls` appends empty-params call on malformed JSON | **FIXED** |
| BUG-APP-003 | S2 | app.py | `_extract_tagged_json` loses tool_name on missing close tag | **FIXED** |
| BUG-APP-004 | S0 | app.py | `messages` undefined in cost estimation | **FIXED** |
| BUG-SCHEMA-001 | S1 | tools/schema_discovery.py | `logger` undefined | **FIXED** |
| BUG-LINT-001 | S3 | many files | 110 ruff errors total | **FIXED** |
| BUG-F811-001 | S3 | app.py:877,1178 | Redundant imports | **FIXED** |
| BUG-F541-001 | S3 | app.py:1220 | f-string without placeholders | **FIXED** |
| BUG-W293-001 | S3 | app.py:1728 | Trailing whitespace | **FIXED** |

**13 bugs found · 13 bugs fixed · 0 open.**

---

## BUG-DB-001 (S0) — delete_conversation leaks Parquet file  →  **FIXED**

**Repro:** Save a query result via `save_last_result`, then `delete_conversation`. The DB row in `last_results` is removed but the file `~/.querydesk/results/{conv}.parquet` remained forever.

**Root cause:** `ConversationStore.delete_conversation` (`db.py:355-368`) deleted the DB row but never unlinked the file. The unlink logic existed only in `delete_last_result`.

**Fix:** Extracted `_unlink_last_result_parquet` helper and call it from `delete_conversation` before deleting the row.

**Regression test:** `tests/test_store_regression.py::TestDeleteConversationCascade::test_cascade_deletes_last_results_row`

---

## BUG-DB-002 (S0) — DuckDB read+write concurrency race  →  **FIXED**

**Repro:** Concurrent reader threads (`get_messages`) alongside writer threads (`add_message`) on the same `ConversationStore`. Reader sometimes raised `IndexError: tuple index out of range`.

**Root cause:** `_write_lock` only protected writes; DuckDB does NOT support concurrent reads+writes on a single connection.

**Fix:** Wrapped every read method in `with self._write_lock:`. Serializes all access but keeps the invariant simple.

**Regression test:** `tests/test_store_regression.py::TestMixedReadWriteConcurrency::test_concurrent_mixed_ops_no_corruption`

---

## BUG-SCH-001 (S1) — JobManager.shutdown not idempotent  →  **FIXED**

**Repro:** Call `jm.shutdown()` twice. Second call raises.

**Fix:** Guard with `if self.scheduler.running: self.scheduler.shutdown(...)`.

**Regression test:** `tests/test_scheduler.py::TestJobManagerLifecycle::test_shutdown_idempotent_safe`

---

## BUG-SCH-002 (S0) — _dispatch_job raises NameError  →  **FIXED**

**Repro:** Trigger any scheduled job via APScheduler → background thread calls `_dispatch_job` → `NameError: ConversationStore`.

**Root cause:** `job_manager.py` did not import `ConversationStore` at module top (Ruff F821).

**Fix:** Added `from query_desk.db import ConversationStore` at module top.

**Regression tests:** `tests/test_scheduler.py::TestDispatchJob::*`

---

## BUG-APP-001 (S1) — Inline tool-call regex cannot match nested JSON  →  **FIXED**

**Repro:** A model returns `{"tool": "x", "params": {"y": 1}}` — the regex only matched flat JSON.

**Fix:** Replaced the flat regex with a brace-balanced parser (`_find_balanced_json` + `_iter_inline_tool_objects`). Also fixed the `_extract_tagged_json` close-tag-loss bug at the same time.

**Regression test:** `tests/test_app_helpers.py::TestExtractToolCalls::test_inline_json_format`

---

## BUG-APP-002 (S2) — Malformed JSON in tool tag yielded empty-params call  →  **FIXED**

**Repro:** `<function=run_sql>{bad json}</function>` produced `[{"tool": "run_sql", "params": {}}]` instead of skipping.

**Fix:** Skip the call entirely on `JSONDecodeError`.

**Regression test:** `tests/test_app_helpers.py::TestExtractToolCalls::test_malformed_json_in_tag_skipped`

---

## BUG-APP-003 (S2) — _extract_tagged_json dropped tool_name on missing close tag  →  **FIXED**

**Repro:** `<function=run_sql>{"sql":"SELECT 1"}` returned `(None, None)`.

**Fix:** Return `(tool_name, None)` when no close tag is found.

**Regression test:** `tests/test_app_helpers.py::TestExtractTaggedJson::test_no_close_tag_preserves_tool_name`

---

## BUG-APP-004 (S0) — Cost estimation used undefined `messages`  →  **FIXED**

**Repro:** `_handle_llm_query` cost block iterated `messages` (NameError). Silently masked by surrounding `try/except`.

**Fix:** Renamed to `msgs` and dict-iterated (`m['role']`, `m.get('content')`).

---

## BUG-SCHEMA-001 (S1) — logger undefined in schema_discovery  →  **FIXED**

**Repro:** Schema discovery path raising an exception.

**Root cause:** `tools/schema_discovery.py` called `logger.debug(...)` without importing the module logger.

**Fix:** Added `import logging; logger = logging.getLogger(__name__)`.

---

## BUG-LINT-001 (S3) — 110 ruff errors  →  **FIXED**

Mostly auto-fixable. Breakdown:
- 8 E402 (import-after-code) — moved `logger = ...` after imports
- 15 I001 (imports unsorted) — `ruff check --fix`
- 40 F401 (unused imports) — `ruff check --fix` or manual
- 5 F841 (unused locals) — replaced with `_ = ...`
- 4 F821 (undefined names) — 3 real bugs (above), plus the json-in-debug bug
- 5 F811 (redundant imports) — removed
- 2 F541 (f-string without placeholders) — removed `f`
- W291/W292/W293 (whitespace) — `ruff format`

---

## BUG-F811-001 (S3) — Redundant inner imports  →  **FIXED**

Removed unused `import plotly.io as pio` and re-imports of `infer_types`, `build_chart`, `ChartConfig`.

---

## BUG-F541-001 (S3) — f-string without placeholders  →  **FIXED**

`f"- Query returned 0 rows"` → `"- Query returned 0 rows"`.

---

## BUG-W293-001 (S3) — Trailing whitespace  →  **FIXED**

`ruff format` cleaned up.

---

## Known limitations (deferred)

These were considered but not addressed because they are out of scope:

1. **Streamlit UI tests via `streamlit.testing.v1.AppTest`** (Phase C-7).
   Sidebar/empty-state/commands have behavioral parity via `app_helpers.py`
   unit tests. UI-level tests would need a running Streamlit session.
2. **AnthropicProvider lacks `base_url` parameter** (`openai_compatible.py:138-140`).
   No way to route to private Anthropic-compatible gateways.
3. **`AnthropicProvider` 120s timeout** vs **`OpenAICompatibleProvider` 30s**.
   Inconsistent.
4. **`RateLimitRegistry.set_llm_rpm` race window** (`limits.py:121-122`).
   No lock — small window but documentable.
5. **Per-executor default_row_limit not wired to per-connection QueryCostConfig**.
   The `SQLExecutor(default_row_limit=N)` parameter has no effect on
   per-connection limits — providers use `QueryCostConfig.from_dict(None)`
   which always gives 5000/30. Set explicit per-conn `limits={...}` for now.

These can be filed as separate follow-ups.

---

## Final test count

| Source | Count |
|---|---|
| Original tests | 195 |
| New unit tests | 25 LLM + 28 SQL exec + 25 scheduler + 30 DB + 17 AgentRouter E2E + 18 app helpers + 8 data factory = ~150 |
| **Total passing** | **334** |
| Xfailed | 0 |
| Failing | 0 |

Coverage delta: **47% → 71%** (+24pp). Ruff: **All checks passed**.