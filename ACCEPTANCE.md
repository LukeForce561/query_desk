# QueryDesk Acceptance Catalog

> Per-feature acceptance criteria + finite edge cases + risk rating.
> Each entry has a stable ID (`{GROUP}-{NNN}`) and a pointer to the test
> (or to the test to be written in Phase C).

**Severity legend**: **S0** data-loss / security · **S1** functional break ·
**S2** UX / error-path · **S3** cosmetic.

---

## Group 1 — SQL safety (`safety`)

| ID | Feature | Acceptance | Edge cases (finite) | Risk | Test |
|---|---|---|---|---|---|
| SAF-001 | `validate_read_only("SELECT 1")` | `(True, "")` | trailing `;`, mixed case, leading whitespace | S1 | `test_safety.py::TestValidateReadOnly` |
| SAF-002 | `validate_read_only("WITH x AS (...) SELECT 1")` | `(True, "")` | trailing `;` | S1 | existing |
| SAF-003 | `validate_read_only("VALUES (1)")` | `(True, "")` | — | S1 | existing |
| SAF-004 | `validate_read_only("SHOW TABLES")` | `(True, "")` | dialect variants | S1 | existing |
| SAF-005 | `validate_read_only("DESCRIBE t")` | `(True, "")` | lowercase `desc` | S1 | existing |
| SAF-006 | `validate_read_only("EXPLAIN SELECT 1")` | `(True, "")` | — | S1 | existing |
| SAF-007 | `validate_read_only("PRAGMA query_only")` | `(True, "")` | — | S1 | existing |
| SAF-008 | `validate_read_only("INSERT INTO ...")` | `(False, blocked)` | — | S0 | existing |
| SAF-009 | `validate_read_only("UPDATE ...")` | `(False, blocked)` | — | S0 | existing |
| SAF-010 | `validate_read_only("DELETE ...")` | `(False, blocked)` | — | S0 | existing |
| SAF-011 | `validate_read_only("CREATE ...")` | `(False, blocked)` | — | S0 | existing |
| SAF-012 | `validate_read_only("ALTER ...")` | `(False, blocked)` | — | S0 | existing |
| SAF-013 | `validate_read_only("DROP TABLE x")` | `(False, blocked)` | — | S0 | existing |
| SAF-014 | `validate_read_only("GRANT ...")` | `(False, blocked)` | — | S0 | existing |
| SAF-015 | `validate_read_only("SELECT 1; DROP TABLE x")` | `(False, multi-statement)` | — | S0 | existing |
| SAF-016 | `validate_read_only("/* comment */ DROP TABLE x")` | `(False, blocked)` | — | S0 | existing |
| SAF-017 | `validate_read_only("-- foo\nDROP TABLE x")` | `(False, blocked)` | — | S0 | existing |
| SAF-018 | `validate_read_only("")` | `(False, empty)` | whitespace only | S1 | existing |
| SAF-019 | `is_safe_identifier("foo_bar")` | True | — | S1 | existing |
| SAF-020 | `is_safe_identifier("123abc")` | False | empty, quotes, spaces, dots, dashes | S1 | existing |

---

## Group 2 — Row limit enforcement (`enforce_row_limit`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| RLM-001 | `enforce_row_limit("SELECT * FROM t")` | appends `LIMIT 5000` | — | S1 | existing |
| RLM-002 | existing `LIMIT N` | preserved | LIMIT 0, LIMIT 1, OFFSET | S1 | existing |
| RLM-003 | DDL/DML | untouched | INSERT/UPDATE/DELETE/CREATE | S1 | existing |
| RLM-004 | case-insensitive | works | `select`, `Select`, `WITH` | S1 | existing |
| RLM-005 | trailing `;` | stripped | `;`, `;;`, whitespace after | S1 | existing |
| RLM-006 | custom `limit=` kwarg | honoured | limit=1, limit=100000 | S1 | existing |
| RLM-007 | `enforce_row_limit("SELECT * FROM (SELECT * FROM t LIMIT 5)")` | documents current behavior (top-level only) | — | S2 | existing |

---

## Group 3 — Rate limits (`limits`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| LIM-001 | `QueryCostConfig()` defaults | 5000 rows / 30s | — | S1 | existing |
| LIM-002 | hard ceiling clamps `max_rows` | `min(value, 50000)` | value=99999 | S0 | existing |
| LIM-003 | hard ceiling clamps `max_seconds` | `min(value, 120)` | value=9999 | S0 | existing |
| LIM-004 | `from_dict({})` / `from_dict(None)` | defaults | partial dict | S1 | existing |
| LIM-005 | `RateLimiter.acquire()` under cap | True | — | S1 | existing |
| LIM-006 | `RateLimiter.acquire()` at cap | False with retry_in | — | S1 | existing |
| LIM-007 | `RateLimiter.peek()` | does not consume | — | S1 | existing |
| LIM-008 | `RateLimitRegistry` per-connection bucket | lazy create | two different conns | S1 | existing |
| LIM-009 | `set_db_rpm` clears per-conn buckets | all reset | — | S1 | existing |
| LIM-010 | `set_llm_rpm` updates global | new bucket | — | S1 | existing |
| LIM-011 | `check_llm` global | single bucket | — | S1 | existing |

---

## Group 4 — PII / suggestions (`data/suggestions`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| PII-001 | `has_pii({"name":"email"})` | detected | case-insensitive | S0 | existing |
| PII-002 | `has_pii({"name":"phone_number"})` | detected | phone/mobile/cell/tel | S0 | existing |
| PII-003 | `has_pii({"name":"ssn"})` | detected | ssn, social_security | S0 | existing |
| PII-004 | `has_pii({"name":"credit_card"})` | detected | cc_number, card_no | S0 | existing |
| PII-005 | `has_pii({"name":"address"})` | detected | street, zip, postal | S0 | existing |
| PII-006 | `has_pii({"name":"dob"})` | detected | date_of_birth, birthday | S0 | existing |
| PII-007 | `has_pii({"name":"latitude"})` | detected | longitude, geo, gps | S0 | existing |
| PII-008 | `has_pii({"name":"id"})` | False | benign names | S1 | existing |
| PII-009 | `has_pii({"name":"created_at"})` | False | — | S1 | existing |
| PII-010 | `has_pii([])` | empty | `None` | S1 | existing |
| PII-011 | `_`/`.`/`-` normalized | treated as spaces | — | S1 | existing |
| PII-012 | `suggest_followups(None)` | `[]` | empty df | S2 | existing |
| PII-013 | `suggest_followups(df)` | ≤4 suggestions | — | S2 | existing |
| PII-014 | `explain_error("table not found: foo")` | suggests tables or `list_tables` | — | S2 | existing |
| PII-015 | `explain_error("permission denied")` | permission guidance | — | S2 | existing |
| PII-016 | `explain_error("auth failed")` | credential guidance | — | S2 | existing |

---

## Group 5 — Plugin registry & builtins (`plugins`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| PLG-001 | `PluginRegistry.register(plugin)` | stored | — | S1 | existing |
| PLG-002 | empty NAME | raises `ValueError` | — | S1 | existing |
| PLG-003 | `tool_definitions()` shape | OpenAI-compatible | — | S1 | existing |
| PLG-004 | `execute()` dispatches | plugin runs | — | S1 | existing |
| PLG-005 | unknown plugin | returns success:false | — | S2 | existing |
| PLG-006 | plugin exception | returns success:false with error | — | S2 | existing |
| PLG-007 | `load_builtin_plugins()` | 4 loaded | `rest_api`, `python_transform`, `notify`, `render_viz` | S1 | existing |
| PLG-008 | `load_user_plugins()` empty dir | `[]` | nonexistent dir | S2 | existing |
| PLG-009 | `load_user_plugins()` skips `_*.py` | ignored | — | S2 | existing |
| PLG-010 | `python_transform` runs pandas code | result returned | — | S1 | existing |
| PLG-011 | `python_transform` syntax error | error returned | — | S2 | existing |
| PLG-012 | `python_transform` `replace_last=False` | last_df preserved | — | S1 | existing |
| PLG-013 | `notify` PII masking | columns masked | preview opt-in | S0 | existing |
| PLG-014 | `notify` missing webhook | error | missing message | S2 | existing |
| PLG-015 | `notify` HTTP 500 | surfaces status_code | — | S2 | existing |
| PLG-016 | `render_viz` valid spec | chart_json | — | S1 | existing |
| PLG-017 | `render_viz` missing `data` key | error | — | S2 | existing |
| PLG-018 | `rest_api` GET JSON list | row_count | — | S1 | existing |
| PLG-019 | `rest_api` missing url | error | — | S2 | existing |
| PLG-020 | `rest_api` 4xx | error with status | — | S2 | existing |

---

## Group 6 — Agent router (`tools/agent_router`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| AGT-001 | `run_sql` SELECT | success + columns/rows | — | S1 | existing |
| AGT-002 | `run_sql` DROP | blocked by safety | — | S0 | existing |
| AGT-003 | `run_sql` sets `_last_df`/`_last_sql` | cached | — | S1 | existing |
| AGT-004 | `run_sql` exception | error returned | — | S2 | existing |
| AGT-005 | `list_tables` unknown conn | error | — | S2 | existing |
| AGT-006 | `list_tables` empty | message | — | S2 | existing |
| AGT-007 | `summarize` no data | empty-state message | — | S2 | existing |
| AGT-008 | `summarize` with data | `"{n} rows × {c} columns..."` | — | S2 | existing |
| AGT-009 | `generate_chart` no data | error | — | S2 | existing |
| AGT-010 | `generate_chart` with data | chart_json | — | S1 | existing |
| AGT-011 | unknown tool | error | — | S2 | existing |
| AGT-012 | plugin dispatch via router | plugin runs | — | S1 | existing |
| AGT-013 | plugin may replace last_df | new df visible | — | S1 | existing |
| AGT-014 | tool definitions include built-ins | 4 names present | — | S1 | existing |
| AGT-015 | tool definitions include plugin tools | merged | — | S1 | existing |

---

## Group 7 — LLM providers (`llm/`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| LLM-001 | `OpenAICompatibleProvider` happy path | streams text + tool | — | S1 | **NEW** |
| LLM-002 | HTTP 4xx | raises `LLMProviderError` | — | S1 | **NEW** |
| LLM-003 | tool-call accumulation | complete chunks at end | partial deltas | S1 | **NEW** |
| LLM-004 | URL normalization double-strip | roundtrip-safe | Groq, DeepSeek | S1 | existing |
| LLM-005 | `AnthropicProvider` happy path | streams | — | S1 | **NEW** |
| LLM-006 | `AnthropicProvider` system msg extraction | top-level `system` | — | S1 | **NEW** |
| LLM-007 | `AnthropicProvider` tool messages wrapped | `<tool_result>` | — | S1 | **NEW** |
| LLM-008 | `OllamaProvider` happy path | streams | — | S1 | **NEW** |
| LLM-009 | `OllamaProvider` message fix (dict args) | translated | — | S1 | **NEW** |
| LLM-010 | `_normalize_base_url` empty | `""` | whitespace | S2 | existing |

---

## Group 8 — Scheduler (`scheduler/job_manager`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| SCH-001 | `JobManager` constructs | BackgroundScheduler started | — | S1 | **NEW** |
| SCH-002 | `add_sql_job` registers cron job | fires on schedule | — | S1 | **NEW** |
| SCH-003 | `add_rest_job` registers cron job | fires on schedule | — | S1 | **NEW** |
| SCH-004 | `_dispatch_job` routes by `job_type` | SQL or REST | unknown type | S1 | **NEW** |
| SCH-005 | `run_sql_job` success path | rows, preview, audit row | — | S1 | **NEW** |
| SCH-006 | `run_sql_job` safety check rejects DDL | `ValueError` | — | S0 | **NEW** |
| SCH-007 | `run_sql_job` write-back to `target_table` | appended | — | S1 | **NEW** |
| SCH-008 | `run_rest_job` GET JSON | rows, preview | non-JSON | S1 | **NEW** |
| SCH-009 | retry backoff sequence | `[60, 300, 900]`s | max 3 retries | S1 | **NEW** |
| SCH-010 | `record_job_run` persists to DB | row visible | — | S1 | **NEW** |
| SCH-011 | `count_recent_job_failures` | filters by window | — | S1 | **NEW** |
| SCH-012 | `pause_job` / `resume_job` | toggles | unknown job_id | S1 | **NEW** |
| SCH-013 | `remove_job` | unregisters | unknown job_id | S1 | **NEW** |
| SCH-014 | `shutdown()` | stops scheduler | double-shutdown | S1 | **NEW** |

---

## Group 9 — DB persistence (`db.ConversationStore`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| DBS-001 | `create_conversation()` | row + uuid | — | S1 | existing |
| DBS-002 | `get_conversation(id)` | returns obj | unknown id | S1 | existing |
| DBS-003 | `list_conversations()` ordering | pinned desc, updated desc | archived filter | S2 | existing |
| DBS-004 | `list_conversations(folder=..., tag=...)` | filtered | missing filters | S2 | existing |
| DBS-005 | `update_conversation_title(id, t)` | updated | — | S1 | existing |
| DBS-006 | `update_conversation_metadata(...)` | partial update | empty kwargs | S2 | existing |
| DBS-007 | `delete_conversation(id)` cascades to messages/history/charts/last_results/saved_queries | all gone | — | S0 | **NEW** |
| DBS-008 | `add_message()` persists | readable | tool_call_id roundtrip | S1 | existing |
| DBS-009 | `delete_messages(conv_id)` | gone | — | S1 | existing |
| DBS-010 | `add_connection()` upsert by name | replaces on conflict | — | S1 | existing |
| DBS-011 | `get_connection(name)` | returned | unknown name | S1 | existing |
| DBS-012 | `delete_connection(name)` | gone | — | S1 | existing |
| DBS-013 | `save_chart()` / `list_charts()` / `delete_chart()` | roundtrip | — | S1 | existing |
| DBS-014 | `list_all_charts(limit=50)` | top N | limit=1, limit=0 | S2 | existing |
| DBS-015 | `save_last_result()` writes Parquet + row | reloadable | empty df | S1 | existing |
| DBS-016 | `get_last_result()` returns (df, sql) | None if missing | — | S1 | existing |
| DBS-017 | `delete_last_result()` unlinks Parquet | file gone + row gone | missing file | S0 | **NEW** |
| DBS-018 | `add_saved_query()` / `list_saved_queries()` / `delete_saved_query()` | roundtrip | — | S1 | existing |
| DBS-019 | `save_job_config()` INSERT OR REPLACE | — | — | S1 | existing |
| DBS-020 | `list_job_configs()` | ordered by name | empty | S2 | existing |
| DBS-021 | `delete_job_config()` | gone | — | S1 | existing |
| DBS-022 | `record_job_run()` | roundtrip | — | S1 | existing |
| DBS-023 | `list_job_runs(job_id=...)` | filtered | — | S1 | existing |
| DBS-024 | `count_recent_job_failures(minutes=N)` | window-filtered | no failures | S1 | existing |
| DBS-025 | `add_llm_model()` | active flag preserved | keyring fallback | S0 | existing |
| DBS-026 | `update_llm_model()` | active preserved | keyring update | S0 | existing |
| DBS-027 | `get_active_llm_model()` | one or None | no active | S2 | existing |
| DBS-028 | `set_active_llm_model(id)` | deactivates others | unknown id | S1 | existing |
| DBS-029 | `delete_llm_model(id)` | keyring deleted | — | S0 | existing |
| DBS-030 | `export_conversation()` | full bundle | unknown id | S1 | existing |
| DBS-031 | `export_settings()` / `import_settings()` | roundtrip | skip_existing | S0 | existing |
| DBS-032 | `log_query()` / `list_query_audit()` / `clear_query_audit()` | roundtrip | connection filter | S1 | existing |
| DBS-033 | 20-thread concurrent writes | all persisted, no corruption | — | S0 | existing |
| DBS-034 | `_migrate_plaintext_api_keys()` | moves to keyring | already migrated | S0 | **NEW** |

---

## Group 10 — Sidebar UI (`ui/sidebar`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| SB-001 | `_render_nav` toggles `view_mode` | rerun | — | S2 | **STREAM-LIT** |
| SB-002 | conv select button | switches `current_conversation_id` | — | S1 | **STREAM-LIT** |
| SB-003 | conv delete confirm 2-step | inline warning | — | S0 | **STREAM-LIT** |
| SB-004 | conv edit form (folder/tags) | persists | empty values | S2 | **STREAM-LIT** |
| SB-005 | conv filter (archived/folder/tag/search) | filtered | empty | S2 | **STREAM-LIT** |
| SB-006 | pin toggle | updates db | — | S2 | **STREAM-LIT** |
| SB-007 | Ollama section: edit form | updates model | — | S1 | **STREAM-LIT** |
| SB-008 | Ollama section: not running | manual add | — | S2 | **STREAM-LIT** |
| SB-009 | Ollama section: add all detected | batch insert | — | S2 | **STREAM-LIT** |
| SB-010 | Cloud section: add form | adds model | validation (name, key) | S1 | **STREAM-LIT** |
| SB-011 | Cloud section: edit form | updates | — | S1 | **STREAM-LIT** |
| SB-012 | Model row: select → active | updates db | — | S1 | **STREAM-LIT** |
| SB-013 | Model row: test connection | toasts result | — | S1 | **STREAM-LIT** |
| SB-014 | Model row: delete confirm 2-step | — | — | S0 | **STREAM-LIT** |
| SB-015 | Show key checkbox | toggles type | — | S2 | **STREAM-LIT** |
| SB-016 | Saved Queries ▶ run | sets pending_prompt | — | S1 | **STREAM-LIT** |
| SB-017 | Saved Queries 🗑 delete | removes | — | S2 | **STREAM-LIT** |
| SB-018 | Saved Queries compare 2 | diff output | empty | S2 | **STREAM-LIT** |
| SB-019 | Connections add form | registers engine | test fail | S0 | **STREAM-LIT** |
| SB-020 | Connections refresh | rediscovers schema | — | S1 | **STREAM-LIT** |
| SB-021 | Connections delete confirm 2-step | — | — | S0 | **STREAM-LIT** |
| SB-022 | Quick upload (CSV/Parquet) | loads to _local | PII warn | S1 | **STREAM-LIT** |
| SB-023 | Drop all _local tables confirm | runs DROP | — | S0 | **STREAM-LIT** |
| SB-024 | Pinned Charts gallery render | shows Plotly | corrupt json | S2 | **STREAM-LIT** |
| SB-025 | Pinned Charts delete | removes | — | S2 | **STREAM-LIT** |
| SB-026 | Audit Log entries | markdown list | clear | S2 | **STREAM-LIT** |
| SB-027 | Audit Log clear (danger) | wipe | — | S0 | **STREAM-LIT** |
| SB-028 | Jobs panel: list + actions | per-job icons | unknown job | S1 | **STREAM-LIT** |
| SB-029 | Jobs panel: create form | persists + registers | cron validation | S1 | **STREAM-LIT** |
| SB-030 | Jobs panel: result popover | shows last result | — | S2 | **STREAM-LIT** |
| SB-031 | Plugins panel listing | names + badge | unknown source | S2 | **STREAM-LIT** |
| SB-032 | Settings backup export | download JSON | include_keys | S0 | **STREAM-LIT** |
| SB-033 | Settings backup import | persists | skip_existing | S0 | **STREAM-LIT** |
| SB-034 | Command palette | runs callback | — | S2 | **STREAM-LIT** |
| SB-035 | Recent files | top 5 | — | S2 | **STREAM-LIT** |

---

## Group 11 — Commands (`_handle_command` in app.py)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| CMD-001 | `/clear` | wipes messages + resets state | alias `/c` | S0 | **STREAM-LIT** |
| CMD-002 | `/help` | renders help table | aliases `/h`, `/?` | S2 | **STREAM-LIT** |
| CMD-003 | `/new` | new conversation + reset | alias `/n` | S1 | **STREAM-LIT** |
| CMD-004 | `/sql SELECT 1` | executes via agent | no conn → error | S1 | **STREAM-LIT** |
| CMD-005 | `/sql conn: SELECT 1` | uses named conn | unknown conn | S2 | **STREAM-LIT** |
| CMD-006 | `/sql` (empty) | usage message | — | S2 | **STREAM-LIT** |
| CMD-007 | `/load /abs/path.csv` | loads into _local | missing file, bad ext | S1 | **STREAM-LIT** |
| CMD-008 | `/load ./relative.csv` | expands `~`, resolves | — | S2 | **STREAM-LIT** |
| CMD-009 | `/load` (empty) | usage message | — | S2 | **STREAM-LIT** |
| CMD-010 | `/export` | writes CSV | no results | S2 | **STREAM-LIT** |
| CMD-011 | unknown `/foo` | silently no-op | — | S2 | **STREAM-LIT** |

---

## Group 12 — Empty state (`_render_empty_state`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| EMP-001 | "Load All Samples" | loads 3 tables | collision warn | S1 | **STREAM-LIT** |
| EMP-002 | "Load Single" | loads 1 | collision warn | S1 | **STREAM-LIT** |
| EMP-003 | File uploader | loads CSV/Parquet | bad ext | S2 | **STREAM-LIT** |
| EMP-004 | Example prompt chips | sets pending_prompt | — | S2 | **STREAM-LIT** |
| EMP-005 | Sample collision Overwrite | replaces | — | S0 | **STREAM-LIT** |
| EMP-006 | Sample collision Skip | closes warning | — | S2 | **STREAM-LIT** |

---

## Group 13 — ReAct loop (`_handle_llm_query`, `_reflect_and_continue`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| RCT-001 | rate-limit blocked | early return | — | S1 | **NEW** |
| RCT-002 | successful stream | adds assistant msg | — | S1 | **NEW** |
| RCT-003 | native tool calls | executed sequentially | — | S1 | **NEW** |
| RCT-004 | text-tag tool calls (fallback) | extracted + executed | — | S1 | **NEW** |
| RCT-005 | empty response | hint message | — | S2 | **NEW** |
| RCT-006 | `LLMProviderError` | retry button | — | S2 | **NEW** |
| RCT-007 | cancel during stream | stops cleanly | — | S2 | **NEW** |
| RCT-008 | reflection loop 5 rounds max | exits after cap | no new tools → exit | S1 | **NEW** |
| RCT-009 | cancel during reflection | breaks | — | S2 | **NEW** |
| RCT-010 | reflection produces no tools | exits loop | — | S1 | **NEW** |

---

## Group 14 — State & session (`init_session_state`, `_reset_per_conversation_state`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| STT-001 | `init_session_state()` idempotent | same keys on re-run | — | S1 | **NEW** |
| STT-002 | conv switch resets per-conv keys | all reset | — | S1 | **NEW** |
| STT-003 | `/new` resets per-conv keys | all reset | — | S1 | **NEW** |
| STT-004 | `/clear` resets per-conv keys | all reset | — | S1 | **NEW** |
| STT-005 | stream_state cleared on completion | None after rerun | exception | S1 | **NEW** |

---

## Group 15 — Chart / viz (`viz/`)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| VIZ-001 | `recommend_chart` temporal + numeric | line | — | S2 | **NEW** |
| VIZ-002 | `recommend_chart` categorical ≤6 + numeric | pie | — | S2 | **NEW** |
| VIZ-003 | `recommend_chart` categorical 7+ + numeric | bar | — | S2 | **NEW** |
| VIZ-004 | `recommend_chart` 2+ numeric | scatter | — | S2 | **NEW** |
| VIZ-005 | `recommend_chart` 1 numeric | histogram | — | S2 | **NEW** |
| VIZ-006 | `build_chart` type/columns/agg/title | fig | — | S1 | **NEW** |
| VIZ-007 | `render_dataframe_toolbar` export formats | CSV/Parquet/Excel/JSON/Markdown | empty df | S1 | **STREAM-LIT** |
| VIZ-008 | SQL editor run | executes + persists | — | S1 | **STREAM-LIT** |

---

## Group 16 — Stress (1M-row tables)

| ID | Feature | Acceptance | Edge cases | Risk | Test |
|---|---|---|---|---|---|
| STR-001 | `SELECT COUNT(*)` on 1M table | returns 1000000 | — | S1 | **NEW** |
| STR-002 | `SELECT *` (no LIMIT) | truncated to HARD cap | — | S0 | **NEW** |
| STR-003 | `SELECT * LIMIT 10` | preserved | — | S1 | **NEW** |
| STR-004 | large-cardinality `suggest_followups` | ≤4, completes <2s | — | S2 | **NEW** |
| STR-005 | `diff_dataframes` two 1M tables | completes <30s | — | S2 | **NEW** |
| STR-006 | query timeout simulation | raises `TimeoutError` | — | S1 | **NEW** |

---

## Summary

| Group | Items | Existing | NEW |
|---|---|---|---|
| 1 — SQL safety | 20 | 20 | 0 |
| 2 — Row limit | 7 | 7 | 0 |
| 3 — Rate limits | 11 | 11 | 0 |
| 4 — PII | 16 | 16 | 0 |
| 5 — Plugins | 20 | 20 | 0 |
| 6 — Agent router | 15 | 15 | 0 |
| 7 — LLM | 10 | 4 | 6 |
| 8 — Scheduler | 14 | 0 | 14 |
| 9 — DB | 34 | 28 | 6 |
| 10 — Sidebar UI | 35 | 0 | 35 (Streamlit AppTest or skip) |
| 11 — Commands | 11 | 0 | 11 (Streamlit AppTest or skip) |
| 12 — Empty state | 6 | 0 | 6 (Streamlit AppTest or skip) |
| 13 — ReAct | 10 | 0 | 10 |
| 14 — State | 5 | 0 | 5 |
| 15 — Chart / viz | 8 | 0 | 8 |
| 16 — Stress | 6 | 0 | 6 |
| **Total** | **228** | **121** | **107** |

**Streamlit-AppTest tests** (51 items in groups 10-12) are flagged `STREAM-LIT`; if the AppTest harness is brittle or unavailable in Phase C-7 they will be implemented via function-level tests where possible or skipped with explicit rationale.