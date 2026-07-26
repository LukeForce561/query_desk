# QueryDesk UX Overhaul — Implementation Plan

> Handoff-ready task breakdown for a workhorse agent. Each task is a vertical slice:
> independently shippable, with concrete code examples grounded in the current codebase,
> explicit acceptance criteria, and verification steps.
>
> **Baseline at handoff:** 592 tests passing · ruff has 56 pre-existing errors (your changes
> must add zero new ones) · coverage config omits `app.py`/`ui/*`, so manual verification is
> mandatory for every task.

---

## PREAMBLE (paste verbatim into the workhorse prompt)

```
PROJECT: QueryDesk — local-first agentic BI harness. Streamlit UI + DuckDB + LLM tools.
Run from repo root. Virtualenv at .venv/.

VERIFY AFTER EVERY TASK (do not skip):
  .venv/bin/ruff check .     # baseline: 56 errors exist pre-work; your changes must add ZERO new ones
  .venv/bin/pytest -q        # baseline: 592 passing; must stay >=592 passing

CONVENTIONS (non-negotiable):
- DO NOT add comments unless the task explicitly asks. The codebase is comment-light.
- DO NOT add emojis to code unless mirroring an existing UI string that already uses them.
- Follow existing patterns: look at neighboring functions before inventing new style.
- Parameterize ALL SQL with text(":param") binds — NEVER f-string interpolation into SQL.
- Touch ONLY the files each task lists. Note out-of-scope improvements, don't fix them.
- After each task: run ruff + pytest, then commit with a message matching repo style
  (look at `git log --oneline -5`: lowercase verb-first, e.g. "feat: ...", "fix: ...").
- Keep the app runnable at all times — never leave it broken between tasks.

KEY FILES & CURRENT LINE REFS (verify with Read before editing):
- query_desk/app.py
    _handle_llm_query      ~1667  (LLM entry; streams + first tool round)
    _reflect_and_continue  1569   (ReAct loop: `for _round in range(5)`, status.update at 1622)
    render_dataframe_toolbar 993  (Copy/Export/Chart/Actions columns; Edit SQL buried at 1079)
    _render_empty_state    1829   (Overwrite uses danger() button at 1881)
- query_desk/ui/chat.py
    render_message         13     (tool-call-badge html at line 23; JSON parse at 47)
- query_desk/ui/sidebar.py
    render_sidebar         351    (3 tabs; Chat tab puts _render_llm_settings FIRST at 363)
    _render_command_palette 468   (selectbox-based, inside expander — NOT keyboard-driven)
- query_desk/ui/styles.py         (indigo/violet gradients at lines 30, 96, 119, 289)
- query_desk/tools/agent_router.py  (AgentRouter._last_df / _last_sql)

DO NOT: create new markdown docs, add dependencies, refactor unrelated code, or commit secrets.
```

---

## PHASE 1 — Agentic loop visibility (highest impact, do first)

### Task 1 — Round stepper + live tool-call status
**Goal:** While the ReAct loop runs, show users a visible progress indicator instead of silent badges.
**Files:** `query_desk/app.py` (`_reflect_and_continue`), `query_desk/ui/chat.py`
**Current:** `status.update(label=f"Reflecting — round {_round + 1}", state="running")` (app.py:1622). Tool calls render as static badges (chat.py:23) with no round/cost context.
**Target shape:**
```python
# app.py — enrich the status label with what's actually happening
status.update(
    label=f"Round {_round + 1}/5 · reflecting on {len(tool_results)} result(s)",
    state="running",
)
# Before each _execute_native_tool_call, surface intent:
status.update(label=f"Round {_round + 1}/5 · running {tc.tool}…", state="running")
```
```python
# chat.py — extend the tool-call-badge to carry round + row count
def render_message(msg, store, round_num: int | None = None):
    ...
    # badge html gains: round number + row_count when present
    meta = f" · r{round_num}" if round_num else ""
```
**Acceptance:**
- [ ] Status shows `Round N/5 · <action>` throughout the loop
- [ ] Tool badges indicate which round produced them
- [ ] Cancel still breaks the loop cleanly
**Verify:** `ruff` + `pytest`; manually run a 2-tool prompt ("list tables then chart the biggest") and confirm the stepper updates.
**Dependencies:** None. **Size:** S.

### Task 2 — SQL diff between reflection rounds
**Goal:** When the model retries a failed `run_sql`, show what changed vs the previous attempt.
**Files:** `query_desk/app.py` (`_reflect_and_continue`, `_execute_native_tool_call` ~1502)
**Current:** Each `run_sql` tool call executes independently; retries show as separate badges with no link to the prior attempt.
**Target shape:**
```python
# Track last attempted SQL per (tool) within the loop
last_sql: dict[str, str] = {}  # keyed by tool name
for _round in range(5):
    for tc in result.tool_calls:
        if tc.tool == "run_sql" and tc.tool in last_sql:
            new_sql = tc.params.get("sql", "")
            if new_sql != last_sql[tc.tool]:
                # surface a compact diff via difflib.unified_diff, rendered as st.code
                response_placeholder.code(_sql_diff(last_sql[tc.tool], new_sql), language="diff")
        res = _execute_native_tool_call(tc, ...)
        if tc.tool == "run_sql":
            last_sql[tc.tool] = tc.params.get("sql", "")
```
**Acceptance:**
- [ ] A retried SQL with edits shows a unified diff above the new result
- [ ] Identical retries don't render a diff
- [ ] No diff on first attempt of a tool
**Verify:** `pytest`; manually trigger a retry (give a prompt that initially misses a column).
**Dependencies:** Task 1 (shares the round context). **Size:** S.

---

## PHASE 2 — Toolbar & button fixes (safe, mechanical)

### Task 3 — Promote "Edit SQL" out of the Actions popover
**Goal:** Hand-editing generated SQL is a primary analyst action; reach it in one click.
**Files:** `query_desk/app.py` (`render_dataframe_toolbar` 993)
**Current:** 4 columns = Copy / Export / Chart / Actions; "Edit SQL" is inside the Actions popover (app.py:1079).
**Target shape:**
```python
cols = st.columns(5)   # was 4
# [0] Copy  [1] Export  [2] Chart  [3] Edit SQL (promoted)  [4] Actions (Save Query only)
with cols[3]:
    if secondary("✏️ Edit SQL", key="edit_sql_btn", disabled=not sql):
        st.session_state.sql_editor_open = not st.session_state.get("sql_editor_open", False)
        st.session_state.sql_editor_text = sql
        st.session_state.sql_editor_conn = connection or "_local"
        st.rerun()
# Actions popover now only contains Save Query
```
**Acceptance:**
- [ ] Edit SQL is a top-level toolbar button, visible only when `sql` is present
- [ ] Save Query remains accessible under Actions
- [ ] SQL editor still opens and runs
**Verify:** `pytest`; manual. **Dependencies:** None. **Size:** XS.

### Task 4 — Fix Overwrite confirm button role
**Goal:** A green-checkmark confirm should not use the `danger` styling.
**Files:** `query_desk/app.py` (`_render_empty_state` 1881)
**Current:** `if danger("✅ Overwrite", ...)` (app.py:1881) — `danger()` is for destructive actions; the checkmark contradicts it.
**Target:** replace `danger(...)` with `primary("✅ Overwrite", key="confirm_overwrite")`. Keep the actual destructive DROP elsewhere on `danger()`.
**Acceptance:**
- [ ] Overwrite confirm uses primary styling; the genuinely destructive "Drop all tables" still uses danger
**Verify:** `ruff` + manual. **Dependencies:** None. **Size:** XS.

---

## PHASE 3 — Keyboard command palette

### Task 5 — Real Cmd+K / Ctrl+K palette
**Goal:** Make the palette keyboard-accessible (its entire value prop), not a scrolled-to selectbox.
**Files:** `query_desk/ui/sidebar.py` (`_render_command_palette` 468), `query_desk/app.py` (inject keyboard hook in `_render_app` ~2122), `query_desk/ui/styles.py` (palette overlay CSS)
**Current:** selectbox inside an expander (sidebar.py:477).
**Target shape:**
```python
# sidebar.py — keep the command list, add a modal triggered by session flag
def _render_command_palette(store):
    if not st.session_state.get("palette_open"):
        return
    # modal: text input + filtered list; Escape closes
    with st.container():
        q = st.text_input("Run command…", key="palette_q", placeholder="Type a command…")
        matches = [c for c in _PALETTE_COMMANDS if q.lower() in c["label"].lower()]
        for cmd in matches[:8]:
            if st.button(cmd["label"], key=f"pal_{cmd['id']}"):
                cmd["run"](store)
                st.session_state["palette_open"] = False
                st.rerun()
```
```python
# app.py — register a Cmd+K listener via a tiny st.components.v1.html snippet
def _inject_cmdk_listener():
    st.components.v1.html(
        "<script>window.addEventListener('keydown',e=>{"
        "if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();"
        "window.parent.postMessage({type:'qd_cmdk'},'*')}})</script>",
        height=0,
    )
# In _render_app, capture the postMessage via a hidden query param or streamlit bridge;
# flip session_state['palette_open']=True.
```
**Note for workhorse:** Streamlit has no native global hotkey. The `components.v1.html` + `postMessage` bridge is the established pattern; if postMessage->session_state proves brittle, fall back to a fixed `?cmdk=1` URL query param read at the top of `_render_app`. Pick whichever keeps tests green.
**Acceptance:**
- [ ] Cmd/Ctrl+K opens a focused palette; typing filters; Enter/Escape behave
- [ ] Existing 5 commands still work
- [ ] Old selectbox expander removed (or left as a no-op fallback — decide and note it)
**Verify:** `pytest` (add a unit test on the filter function `_match_commands(q)`); manual in browser. **Dependencies:** None. **Size:** M.

---

## PHASE 4 — Sidebar information architecture

### Task 6 — Move model management out of the Chat tab
**Goal:** Stop forcing users to scroll past full LLM config to reach conversations.
**Files:** `query_desk/ui/sidebar.py` (`render_sidebar` 351, `_render_llm_settings` 594)
**Current:** Chat tab renders `_render_llm_settings(store)` FIRST (sidebar.py:363), then conversations.
**Target shape:**
```python
# render_sidebar: 4th tab "Settings", Chat tab keeps only a compact active-model switcher
tab_chat, tab_data, tab_tools, tab_settings = st.tabs(["💬 Chat", "📊 Data", "⚙️ Tools", "🔧 Settings"])
with tab_chat:
    _render_active_model_switcher(store)   # NEW compact: just active model + "manage…"
    _render_conversations(store)
    _render_saved_queries(store)
    _render_command_palette(store)
with tab_settings:
    _render_llm_settings(store)            # full add/edit/test/delete lives here
```
**Acceptance:**
- [ ] Chat tab no longer shows full model add/edit/test/delete forms
- [ ] A compact active-model selector remains at top of Chat tab
- [ ] Full management reachable under Settings; returns the active `LLMModel` as before
**Verify:** `pytest`; confirm `render_sidebar` still returns the active model. **Dependencies:** None. **Size:** M.

---

## PHASE 5 — Visual identity (de-genericize)

### Task 7 — Token-ize the palette + add light theme; kill competing gradients
**Goal:** Remove the "every AI app looks identical" indigo-violet-everywhere look; add a theme toggle.
**Files:** `query_desk/ui/styles.py`, `query_desk/app.py` (theme state in `init_session_state` 327 + a toggle in nav)
**Current:** Six gradient surfaces (brand :96, user bubble :30, primary btn :119, focus :289, links, chart-toggle). Inline `unsafe_allow_html` styles in `_render_empty_state` (app.py:1856) duplicate colors.
**Target shape:**
```css
/* styles.py — CSS custom properties driven by a body[data-theme] attribute */
:root, [data-theme="dark"] {
  --bg:#020617; --surface:#0f172a; --surface-2:#1e293b; --border:#334155;
  --text:#f8fafc; --muted:#94a3b8; --accent:#6366f1; --accent-contrast:#fff;
}
[data-theme="light"] {
  --bg:#f8fafc; --surface:#ffffff; --surface-2:#f1f5f9; --border:#e2e8f0;
  --text:#0f172a; --muted:#64748b; --accent:#4f46e5; --accent-contrast:#fff;
}
.stApp { background:var(--bg); }
.stButton button[kind="primary"] { background:var(--accent); color:var(--accent-contrast); }
/* user bubble: solid accent, NOT gradient; brand mark: solid, NOT gradient text */
```
**Decision rule for the workhorse:** Reduce gradients to AT MOST ONE surface (the primary button). Everything else (brand text, user bubble, focus ring, links) becomes a flat `var(--accent)`. Move the empty-state inline styles into classes (`.qd-card`, `.qd-hero`) in styles.py and reference them.
**Acceptance:**
- [ ] <=1 gradient surface remains in the rendered app
- [ ] A theme toggle flips dark/light; persists in session_state
- [ ] No hardcoded hex in `app.py` render functions (all via classes)
- [ ] Focus ring + contrast still meet WCAG AA in both themes
**Verify:** `ruff`; manual dark+light; eyeball contrast on user bubble, buttons, links. **Dependencies:** None (can run in parallel with earlier phases). **Size:** M.

---

## PHASE 6 — Polish

### Task 8 — Empty-state focus + responsive
**Goal:** One clear primary CTA for first-timers; usable on tablets.
**Files:** `query_desk/app.py` (`_render_empty_state` 1829), `query_desk/ui/styles.py` (responsive block :277)
**Current:** Hero + 4 cards + Get Started + 2 CTAs + 4 prompt chips + sample expander — too many competing CTAs.
**Target shape:**
```python
# Lead with ONE primary ("Load sample data" if no tables, else "Connect a database").
# Demote the rest under a single "More options" expander.
if not _has_local_tables():
    if primary("Load sample data", key="empty_primary"): ...
else:
    if primary("Connect a database", key="empty_primary"): ...
with st.expander("More options"):
    # upload, single sample, example prompts
```
```css
/* styles.py — stack columns under 900px, under 600px go single-column */
@media (max-width:900px){ .qd-cards{grid-template-columns:repeat(2,1fr)!important;} }
@media (max-width:600px){ .qd-cards{grid-template-columns:1fr!important;}
                         .qd-toolbar{flex-wrap:wrap!important;} }
```
**Acceptance:**
- [ ] Empty state shows exactly one primary CTA above the fold
- [ ] 4-card row reflows to 2->1 columns at 900/600px
- [ ] Toolbar wraps instead of overflowing on narrow viewports
**Verify:** manual at 1440/900/600 widths. **Dependencies:** Task 7 (shares the new card classes). **Size:** S.

---

## CHECKPOINTS

**After Phase 1 (Tasks 1–2):** app still launches, a multi-tool prompt shows the stepper + diff. Commit.
**After Phase 2 (Tasks 3–4):** toolbar + overwrite fixed; `pytest` green. Commit.
**After Phase 3 (Task 5):** Cmd+K works in browser. Commit.
**After Phase 4 (Task 6):** sidebar IA restructured; `render_sidebar` still returns active model. Commit.
**After Phase 5 (Task 7):** both themes render; contrast checked. Commit.
**After Phase 6 (Task 8):** responsive + empty-state sign-off. Final `ruff` + `pytest`.

## RISKS

| Risk | Impact | Mitigation |
|---|---|---|
| Streamlit has no native global hotkey -> Cmd+K bridge is brittle | Med | Fallback to `?cmdk=1` URL param (noted in Task 5); keep a unit test on the pure filter fn |
| Theme toggle changes many surfaces -> visual regressions | Med | Tokenize FIRST (Task 7 step 1), flip theme SECOND; manually eyeball each major screen |
| Chat rendering changes (Tasks 1–2) break the tool-message JSON path | Low | Don't alter `msg.content` JSON shape; only add rendering around it; existing `test_*` cover it |
| Coverage omits `app.py`/`ui/*` — regressions may be silent | Med | The workhorse MUST manually verify each task in the running app, not rely on tests alone |

## DEFERRED (larger new features — spec separately, do NOT include in this batch)
- Browsable schema tree (surface `schema_discovery.py` output as click-expand UI)
- "Explain / drill-down" actions on Plotly charts
- Shareable read-only result link (encode SQL+connection)
