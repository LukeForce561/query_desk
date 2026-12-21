# QueryDesk — Spec Cards for Workhorse Execution

Each card is self-contained: exact files, code blocks, test cases, acceptance criteria.
A workhorse model should be able to implement each card without making design decisions.

---

## T1.1 — Runtime Error Containment

### Goal
No uncaught exception in any tool call, LLM stream, or sidebar render should crash the entire page. Errors are logged to a crash file and shown inline as error cards.

### Files to touch
- `/Users/lucasribeiro/projects/query_desk/query_desk/app.py`
- `/Users/lucasribeiro/projects/query_desk/query_desk/tools/agent_router.py`

### Change 1: Crash logger utility

Add this function to `app.py` near the top (after the `logger` definition, around line 38):

```python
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
```

### Change 2: Wrap `main()` render body

In `main()` (currently around line 2030), wrap the entire body after `init_session_state()` in a try/except. The current code is:

```python
def main():
    st.markdown(DARK_CSS, unsafe_allow_html=True)
    init_session_state()

    store = st.session_state.store
    # ... rest of main ...
```

Change to:

```python
def main():
    st.markdown(DARK_CSS, unsafe_allow_html=True)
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
    from query_desk.platforms.store import set_active_store
    set_active_store(store)
    active_model = render_sidebar(store)

    _active_conv = st.session_state.current_conversation_id
    if st.session_state.get("_active_conv_id") != _active_conv:
        _reset_per_conversation_state(_active_conv)
        st.session_state._active_conv_id = _active_conv

    if st.session_state.get("view_mode") == "dashboard":
        _render_dashboard(store)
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
                use_container_width=True,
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

    pending = st.session_state.pop("pending_prompt", None)
    prompt = st.chat_input(
        "Ask about your data or type / to run a command...",
        key=f"chat_input_{conv_id}",
    )
    if pending and not prompt:
        prompt = pending
    if prompt:
        handle_prompt(prompt, conv_id, store, active_model)

    last_df, last_sql, _ = _get_last(conv_id)

    code_log = st.session_state.get("code_executed_log", [])
    if code_log:
        with st.expander(f"⚠️ Code executed ({len(code_log)})", expanded=False):
            st.caption(
                "⚠️ Arbitrary Python was executed by the python_transform plugin. "
                "Review the code below."
            )
            for i, entry in enumerate(code_log, 1):
                st.markdown(f"**Run {i}** — result type: `{entry['result_type']}`")
                st.code(entry["code"], language="python")
                if entry.get("stdout"):
                    st.caption(f"stdout: {entry['stdout']}")

    if last_df is not None and msgs and any(m.role == MessageRole.user for m in msgs):
        with st.expander("📋 Quick reference (latest)", expanded=False):
            st.caption(
                f"{len(last_df):,} rows × {len(last_df.columns)} cols · "
                f"`{last_sql or 'no SQL'}`"
            )
            _render_followup_chips(last_df, last_sql or "", conv_id)
```

Note: Move the entire body of `main()` (from `store = st.session_state.store` through the last `_render_followup_chips` call) into `_render_app()`. The `if __name__ == "__main__": main()` line stays unchanged.

### Change 3: Wrap `handle_prompt` in try/except

Currently (around line 1235):

```python
def handle_prompt(prompt, conv_id, store, active_model):
    add_user_message(conv_id, prompt, store)
    if prompt.startswith("/"):
        _handle_command(prompt, conv_id, store)
    elif not _is_llm_configured(active_model):
        _show_llm_setup_guide(conv_id, store)
    else:
        _handle_llm_query(prompt, conv_id, store, active_model)
    st.rerun()
```

Change to:

```python
def handle_prompt(prompt, conv_id, store, active_model):
    add_user_message(conv_id, prompt, store)
    try:
        if prompt.startswith("/"):
            _handle_command(prompt, conv_id, store)
        elif not _is_llm_configured(active_model):
            _show_llm_setup_guide(conv_id, store)
        else:
            _handle_llm_query(prompt, conv_id, store, active_model)
    except Exception as e:
        _log_crash(e, {"prompt": prompt, "conversation_id": conv_id})
        add_assistant_message(
            conv_id,
            f"⚠️ **Error processing your request:** `{type(e).__name__}: {e}`\n\n"
            "This has been logged. Try rephrasing your question, or use `/clear` to reset.",
            store=store,
        )
    st.rerun()
```

### Change 4: Wrap each tool call in `_execute_native_tool_call`

In `app.py`, find `_execute_native_tool_call` (the function that dispatches to `agent.execute_tool`). Wrap the call:

Currently:
```python
def _execute_native_tool_call(tc, agent, conv_id, store):
    # ... existing setup ...
    result = agent.execute_tool(tc.tool, tc.params)
    # ... existing post-processing ...
```

Change to:
```python
def _execute_native_tool_call(tc, agent, conv_id, store):
    # ... existing setup ...
    try:
        result = agent.execute_tool(tc.tool, tc.params)
    except Exception as e:
        _log_crash(e, {"tool": tc.tool, "params": str(tc.params)[:200], "conversation_id": conv_id})
        result = {
            "success": False,
            "error": f"Tool '{tc.tool}' crashed: {type(e).__name__}: {e}",
        }
    # ... existing post-processing ...
```

### Change 5: Wrap `_export_dataframe` for missing optional deps

The existing code at `_export_dataframe` (around line 895) already has the `_export_dependency_error` helper from our earlier patch. Verify it's still there and covers `openpyxl`, `pyarrow`, and `tabulate`. If any format's import fails, return a clear error dict instead of crashing.

### Test cases

Add to `/Users/lucasribeiro/projects/query_desk/tests/test_error_containment.py`:

```python
"""Tests for T1.1 — Runtime error containment."""
import json
from pathlib import Path
from unittest.mock import MagicMock, patch
from query_desk.app import _log_crash


def test_log_crash_writes_ndjson(tmp_path, monkeypatch):
    """_log_crash appends a JSON line to crashes.ndjson."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    exc = ValueError("test error")
    _log_crash(exc, {"context": "test"})
    crash_file = tmp_path / ".querydesk" / "crashes.ndjson"
    assert crash_file.exists()
    line = crash_file.read_text().strip()
    record = json.loads(line)
    assert record["exception_type"] == "ValueError"
    assert record["message"] == "test error"
    assert record["context"]["context"] == "test"
    assert "traceback" in record


def test_log_crash_never_raises(tmp_path, monkeypatch):
    """_log_crash must not raise even if the filesystem is broken."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    # Make the crashes file unwritable
    crash_dir = tmp_path / ".querydesk"
    crash_dir.mkdir(parents=True)
    crash_file = crash_dir / "crashes.ndjson"
    crash_file.touch()
    crash_file.chmod(0o444)
    _log_crash(ValueError("test"), {})  # should not raise


def test_agent_router_tool_exception_returns_error():
    """When a tool raises an unhandled exception, the result dict has success=False."""
    from query_desk.tools.agent_router import AgentRouter
    router = AgentRouter(MagicMock())
    # Force an exception by passing an invalid connection
    result = router.execute_tool("run_sql", {"connection": "nonexistent", "sql": "SELECT 1"})
    assert result["success"] is False
    assert "error" in result
```

### Acceptance criteria

1. When `openpyxl` is uninstalled, clicking Export → Excel shows a disabled button with a tooltip "Install openpyxl: pip install openpyxl" — the page does not crash
2. When a tool call raises an unexpected exception (e.g., `KeyError`), the LLM receives `{"success": False, "error": "Tool 'X' crashed: KeyError: 'Y'"}` and can reason about the retry
3. When `main()` raises any exception, the user sees an `st.error` card with the exception type and message, plus a "Reset session state" button — no white screen
4. Every crash is appended to `~/.querydesk/crashes.ndjson` as a single JSON line with timestamp, type, message, traceback, and context
5. `_log_crash` never raises, even if the filesystem is read-only
6. All three new tests pass

### Dependencies
None — this is the first task.

---

## T1.2 — Launch Path Unification

### Goal
`python query_desk/app.py` and `querydesk` produce identical behavior. If a user runs the script directly, they get a clear error message instead of a confusing import error.

### Files to touch
- `/Users/lucasribeiro/projects/query_desk/query_desk/app.py`
- `/Users/lucasribeiro/projects/query_desk/query_desk/__main__.py`
- `/Users/lucasribeiro/projects/query_desk/Makefile`

### Change 1: Guard in `app.py`

At the very bottom of `app.py` (currently line 2150), replace:

```python
if __name__ == "__main__":
    main()
```

with:

```python
if __name__ == "__main__" and __package__ is None:
    import sys
    print(
        "Error: Do not run app.py directly.\n\n"
        "Use one of:\n"
        "  querydesk              (if installed via pip/pipx)\n"
        "  python -m streamlit run query_desk/app.py\n"
        "  python -m query_desk\n",
        file=sys.stderr,
    )
    sys.exit(1)
elif __name__ == "__main__":
    main()
```

### Change 2: Improve `__main__.py` error handling

In `__main__.py`, replace the `try/except` block at lines 43-49:

Currently:
```python
    try:
        subprocess.run(cmd, env=env)
    except KeyboardInterrupt:
        print("\nShutting down QueryDesk.")
    except FileNotFoundError:
        print("Error: streamlit not found. Install with: pip install streamlit")
        sys.exit(1)
```

Change to:
```python
    try:
        subprocess.run(cmd, env=env)
    except KeyboardInterrupt:
        print("\nShutting down QueryDesk.")
    except FileNotFoundError:
        print(
            "Error: streamlit not found.\n\n"
            "Install QueryDesk's dependencies:\n"
            "  pip install -e .\n"
            "  # or\n"
            "  pipx install .",
            file=sys.stderr,
        )
        sys.exit(1)
    except Exception as e:
        print(f"Error starting QueryDesk: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
```

### Change 3: Add Makefile targets

Append to the existing `Makefile`:

```makefile
.PHONY: run run-dev install test

run:
	querydesk

run-dev:
	.venv/bin/python -m streamlit run query_desk/app.py --server.headless true --server.port 8501

install:
	pip install -e .

install-pipx:
	pipx install .
```

### Test cases

Add to `/Users/lucasribeiro/projects/query_desk/tests/test_launch_guard.py`:

```python
"""Tests for T1.2 — Launch path unification."""
import subprocess
import sys


def test_direct_script_execution_fails_with_message():
    """Running app.py directly exits with code 1 and prints a helpful message."""
    result = subprocess.run(
        [sys.executable, "query_desk/app.py"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert "Do not run app.py directly" in result.stderr
    assert "querydesk" in result.stderr.lower()


def test_module_entry_point_imports():
    """python -m query_desk should import without error (doesn't launch streamlit)."""
    result = subprocess.run(
        [sys.executable, "-c", "from query_desk.__main__ import main; assert callable(main)"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0
```

### Acceptance criteria

1. `python query_desk/app.py` prints "Error: Do not run app.py directly" to stderr and exits with code 1 — no traceback, no Streamlit launch
2. `querydesk` launches Streamlit on 127.0.0.1:8501 — unchanged behavior
3. `python -m streamlit run query_desk/app.py` launches Streamlit — unchanged behavior
4. `make run` launches the app via the `querydesk` CLI
5. When streamlit is not installed, the error message includes `pip install -e .`
6. Both tests pass

### Dependencies
None — independent of T1.1.

---

## T1.4 — Platform Connector Gap Fixes

### Goal
Fix three bugs that block platform connector usage:
1. Stripe missing from `_PLATFORM_PRESETS` (can't add via UI)
2. `_platform_connector_class()` only returns SalesforceConnector (breaks Test button)
3. Federation only wired for Salesforce (other platforms can't pin results for cross-source joins)

### Files to touch
- `/Users/lucasribeiro/projects/query_desk/query_desk/ui/sidebar.py`
- `/Users/lucasribeiro/projects/query_desk/query_desk/plugins/builtins/hubspot.py`
- `/Users/lucasribeiro/projects/query_desk/query_desk/plugins/builtins/stripe.py`
- `/Users/lucasribeiro/projects/query_desk/query_desk/plugins/builtins/zendesk.py`

### Change 1: Add Stripe to `_PLATFORM_PRESETS`

In `ui/sidebar.py`, after the `zendesk` entry in `_PLATFORM_PRESETS` (around line 153), add:

```python
    "stripe": {
        "label": "Stripe",
        "needs_instance_url": False,
        "needs_api_version": False,
        "default_api_version": None,
        "extra_fields": [],
        "help": "Paste a Stripe restricted key (rk_... or sk_...).",
    },
```

### Change 2: Complete `_platform_connector_class()`

In `ui/sidebar.py`, replace the function at line 1506:

Currently:
```python
def _platform_connector_class(platform: str):
    """Lazy import helper so the sidebar pulls in connector code only on demand."""
    if platform == "salesforce":
        from query_desk.platforms.connectors.salesforce import SalesforceConnector
        return SalesforceConnector
    raise ValueError(f"Unsupported platform: {platform}")
```

Change to:
```python
def _platform_connector_class(platform: str):
    """Lazy import helper so the sidebar pulls in connector code only on demand."""
    if platform == "salesforce":
        from query_desk.platforms.connectors.salesforce import SalesforceConnector
        return SalesforceConnector
    if platform == "hubspot":
        from query_desk.platforms.connectors.hubspot import HubSpotConnector
        return HubSpotConnector
    if platform == "stripe":
        from query_desk.platforms.connectors.stripe import StripeConnector
        return StripeConnector
    if platform == "zendesk":
        from query_desk.platforms.connectors.zendesk import ZendeskConnector
        return ZendeskConnector
    raise ValueError(f"Unsupported platform: {platform}")
```

### Change 3: Add federation to HubSpot plugin

In `plugins/builtins/hubspot.py`, in the `query` action branch (around line 81-97), add federation support mirroring Salesforce. Replace the `query` branch:

Currently:
```python
        if action == "query":
            import json as _json
            try:
                spec = _json.loads(params["soql"]) if isinstance(params["soql"], str) else params["soql"]
            except _json.JSONDecodeError as e:
                return {"success": False, "error": f"Invalid JSON in `soql`: {e}"}
            df = hs.query(spec, max_pages=int(params.get("max_pages") or 10))
            masked_df = hs._mask_pii(df)
            if not df.empty:
                context.last_df = masked_df
            return {
                "success": True,
                "row_count": len(df),
                "columns": list(df.columns),
                "preview": masked_df.head(20).to_dict(orient="records"),
            }
```

Change to:
```python
        if action == "query":
            import json as _json
            try:
                spec = _json.loads(params["soql"]) if isinstance(params["soql"], str) else params["soql"]
            except _json.JSONDecodeError as e:
                return {"success": False, "error": f"Invalid JSON in `soql`: {e}"}
            df = hs.query(spec, max_pages=int(params.get("max_pages") or 10))
            masked_df = hs._mask_pii(df)
            if not df.empty:
                context.last_df = masked_df

                if params.get("pin_to_federation"):
                    from query_desk.platforms.federation import pin_platform_result
                    view = params.get("view_name") or f"{conn.name}_results"
                    pinned_name = pin_platform_result(
                        df,
                        view_name=view,
                        platform="hubspot",
                        source_query=json.dumps(spec),
                        pinned=bool(params.get("pinned", True)),
                    )
                    return {
                        "success": True,
                        "row_count": len(df),
                        "columns": list(df.columns),
                        "preview": masked_df.head(20).to_dict(orient="records"),
                        "federated_view": pinned_name,
                    }
            return {
                "success": True,
                "row_count": len(df),
                "columns": list(df.columns),
                "preview": masked_df.head(20).to_dict(orient="records"),
            }
```

Also add `pin_to_federation`, `view_name`, and `pinned` to `PARAMETERS_SCHEMA`:

```python
        "pin_to_federation": {
            "type": "boolean",
            "description": "Pin results to local DuckDB as a SQL view for cross-source joins.",
        },
        "view_name": {
            "type": "string",
            "description": "Name for the federated view (default: {conn_name}_results).",
        },
        "pinned": {
            "type": "boolean",
            "description": "If true, view persists across conversations. If false, cleared on conv switch.",
        },
```

### Change 4: Add federation to Stripe plugin

In `plugins/builtins/stripe.py`, apply the same pattern. In the `query` action branch, after `context.last_df = masked_df`, add the same `pin_to_federation` block with `platform="stripe"` and `source_query=params.get("soql", "")`.

Add the same three fields to the Stripe plugin's `PARAMETERS_SCHEMA`.

### Change 5: Add federation to Zendesk plugin

In `plugins/builtins/zendesk.py`, apply the same pattern with `platform="zendesk"` and `source_query=params.get("soql", "")`.

Add the same three fields to the Zendesk plugin's `PARAMETERS_SCHEMA`.

### Test cases

Add to `/Users/lucasribeiro/projects/query_desk/tests/test_platform_gaps.py`:

```python
"""Tests for T1.4 — Platform connector gap fixes."""
from query_desk.ui.sidebar import _PLATFORM_PRESETS, _platform_connector_class


def test_stripe_in_presets():
    assert "stripe" in _PLATFORM_PRESETS
    assert _PLATFORM_PRESETS["stripe"]["label"] == "Stripe"


def test_all_four_platforms_have_connector_classes():
    for platform in ("salesforce", "hubspot", "stripe", "zendesk"):
        cls = _platform_connector_class(platform)
        assert cls is not None


def test_unknown_platform_raises():
    import pytest
    with pytest.raises(ValueError, match="Unsupported platform"):
        _platform_connector_class("twitter")


def test_hubspot_plugin_has_federation_params():
    from query_desk.plugins.builtins import hubspot
    props = hubspot.PARAMETERS_SCHEMA["properties"]
    assert "pin_to_federation" in props
    assert "view_name" in props
    assert "pinned" in props


def test_stripe_plugin_has_federation_params():
    from query_desk.plugins.builtins import stripe
    props = stripe.PARAMETERS_SCHEMA["properties"]
    assert "pin_to_federation" in props
    assert "view_name" in props
    assert "pinned" in props


def test_zendesk_plugin_has_federation_params():
    from query_desk.plugins.builtins import zendesk
    props = zendesk.PARAMETERS_SCHEMA["properties"]
    assert "pin_to_federation" in props
    assert "view_name" in props
    assert "pinned" in props
```

### Acceptance criteria

1. The Data tab sidebar shows four platform options: Salesforce, HubSpot, Zendesk, Stripe
2. The "Test connection" (whoami) button works for all four platforms — no `ValueError`
3. When calling any platform plugin's `query` action with `pin_to_federation: true`, the result is materialized as a SQL view in `_local` DuckDB and the response includes `federated_view: "<name>"`
4. Without `pin_to_federation`, all four plugins return the same response shape as before
5. All six tests pass

### Dependencies
None — independent of T1.1 and T1.2.

---

## T2.1 — Kaggle Dataset Plugin

### Goal
User pastes a Kaggle dataset URL or slug. QueryDesk downloads it, loads each file into local DuckDB as a table, runs PII detection, and makes the data immediately queryable by the LLM.

### Files to touch (new files)
- `/Users/lucasribeiro/projects/query_desk/query_desk/plugins/builtins/kaggle_dataset.py` (new)

### Files to touch (existing)
- `/Users/lucasribeiro/projects/query_desk/pyproject.toml` (add optional dep)
- `/Users/lucasribeiro/projects/query_desk/query_desk/app.py` (empty-state CTA + /kaggle command)

### Change 1: Create the plugin

Create `/Users/lucasribeiro/projects/query_desk/query_desk/plugins/builtins/kaggle_dataset.py`:

```python
"""Plugin: Download and load a Kaggle dataset into local DuckDB.

Requires the `kaggle` package and credentials at ~/.kaggle/kaggle.json
(or env vars KAGGLE_USERNAME + KAGGLE_KEY).
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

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


def _parse_slug(raw: str) -> str:
    """Extract 'owner/dataset-name' from a URL or accept it directly."""
    raw = raw.strip()
    # Match https://www.kaggle.com/datasets/owner/name
    m = re.search(r"kaggle\.com/datasets/([\w\-]+/[\w\-]+)", raw)
    if m:
        return m.group(1)
    # Already a slug: owner/name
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
    """Load a single file into DuckDB. Returns row count."""
    ext = file_path.suffix.lower()
    if ext == ".csv":
        df = pd.read_csv(file_path)
    elif ext in (".parquet", ".pq"):
        df = pd.read_parquet(file_path)
    elif ext == ".json":
        df = pd.read_json(file_path, lines=file_path.suffix == ".jsonl")
    elif ext in (".xlsx", ".xls"):
        df = pd.read_excel(file_path)
    elif ext == ".tsv":
        df = pd.read_csv(file_path, sep="\t")
    else:
        return 0  # skip unknown formats

    df.to_sql(table_name, engine, if_exists="replace", index=False)
    return len(df)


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

    # Derive table name prefix from dataset slug
    prefix = params.get("table_name") or _safe_table_name(parsed_slug.split("/")[-1])

    # Get the local DuckDB engine from the SQL executor
    store = context.store
    if store is None:
        return {"success": False, "error": "No store available"}

    # Access the SQL executor's _local engine via session state
    import streamlit as st
    sql_executor = st.session_state.get("sql_executor")
    if sql_executor is None:
        return {"success": False, "error": "No SQL executor available"}
    engine = sql_executor._engines.get("_local")
    if engine is None:
        return {"success": False, "error": "No local DuckDB engine available"}

    # Download to a temp directory
    with tempfile.TemporaryDirectory(prefix="querydesk_kaggle_") as tmpdir:
        tmp_path = Path(tmpdir)

        try:
            from kaggle.api.kaggle_api import KaggleApi
            api = KaggleApi()
            api.authenticate()
            api.dataset_download_files(parsed_slug, path=str(tmp_path), unzip=True)
        except Exception as e:
            return {"success": False, "error": f"Kaggle download failed: {e}"}

        # Find all loadable files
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
            # Table name: prefix + filename stem
            file_table = f"{prefix}_{_safe_table_name(f.stem)}"
            try:
                rows = _load_file_to_duckdb(f, file_table, engine)
                if rows > 0:
                    loaded_tables.append({
                        "table": file_table,
                        "rows": rows,
                        "columns": len(pd.read_sql(f"SELECT * FROM {file_table} LIMIT 1", engine).columns),
                        "source_file": f.name,
                    })
                    total_rows += rows
            except Exception as e:
                # Skip files that fail to load, but continue
                loaded_tables.append({
                    "table": file_table,
                    "error": str(e),
                    "source_file": f.name,
                })

        if not loaded_tables:
            return {"success": False, "error": "No files could be loaded"}

        # Set context.last_df to the first successfully loaded table
        first_table = next(
            (t for t in loaded_tables if "rows" in t and t["rows"] > 0), None
        )
        if first_table:
            try:
                df = pd.read_sql(f"SELECT * FROM {first_table['table']} LIMIT 5000", engine)
                context.last_df = df
                context.last_sql = f"SELECT * FROM {first_table['table']}"

                # PII detection
                from query_desk.data.suggestions import has_pii
                pii_cols = has_pii([{"name": c} for c in df.columns])
            except Exception:
                pii_cols = []

        # Refresh the local schema so the LLM knows about new tables
        try:
            from query_desk.app import _refresh_local_schema
            _refresh_local_schema()
        except Exception:
            pass

        return {
            "success": True,
            "dataset": parsed_slug,
            "tables": loaded_tables,
            "total_rows": total_rows,
            "total_tables": len(loaded_tables),
            "pii_columns": pii_cols if first_table else [],
            "preview": (
                context.last_df.head(10).to_dict(orient="records")
                if context.last_df is not None
                else []
            ),
        }
```

### Change 2: Add optional dependency to pyproject.toml

In `pyproject.toml`, add a new optional dependency group:

```toml
[project.optional-dependencies]
kaggle = ["kaggle>=1.6"]
```

Also add `"kaggle>=1.6"` to the `all` group:

```toml
all = ["psycopg2-binary>=2.9", "pymysql>=1.1", "kaggle>=1.6"]
```

### Change 3: Add `/kaggle` command

In `app.py`, in `_handle_command()` (around line 1346, after the `load` command block), add:

```python
    elif cmd == "kaggle":
        slug = args.strip()
        if not slug:
            add_assistant_message(
                conv_id,
                "**Usage:** `/kaggle <dataset-slug-or-url>`\n\n"
                "Example: `/kaggle ruchi798/taylor-swift-all-lyrics`\n"
                "Or: `/kaggle https://www.kaggle.com/datasets/ruchi798/taylor-swift-all-lyrics`",
                store=store,
            )
            return
        agent = st.session_state.agent_router
        agent.conversation_id = conv_id
        result = agent.execute_tool("kaggle_dataset", {"dataset_slug": slug})
        if result.get("success"):
            tables = result.get("tables", [])
            table_str = "\n".join(
                f"- `{t['table']}` ({t.get('rows', 0):,} rows)"
                + (f" ⚠️ {t.get('error')}" if "error" in t else "")
                for t in tables
            )
            pii_warn = ""
            if result.get("pii_columns"):
                pii_warn = (
                    f"\n\n⚠️ **PII detected:** "
                    f"{', '.join(f'`{c}`' for c in result['pii_columns'])}"
                )
            add_assistant_message(
                conv_id,
                f"📦 Loaded **{result['total_tables']}** table(s) from Kaggle "
                f"(`{result['dataset']}`) — {result['total_rows']:,} total rows{pii_warn}\n\n"
                f"**Tables:**\n{table_str}\n\n"
                f"Ask a question about any of these tables to start exploring.",
                store=store,
            )
        else:
            add_assistant_message(
                conv_id,
                f"❌ **Kaggle load failed:** {result.get('error', 'unknown error')}",
                store=store,
            )
```

Also update the `/help` command output to include:

```python
| `/kaggle <slug>` | Download & load a Kaggle dataset |
```

### Change 4: Add Kaggle option to empty-state CTA

In `_render_empty_state()` (around line 1855, after the sample-data expander), add a third option in the primary CTA row. Currently:

```python
    primary_cols = st.columns(2)
    with primary_cols[0]:
        if primary("🔌 Connect a database", key="empty_state_connect_btn"):
            ...
    with primary_cols[1]:
        with st.popover("📤 Upload a file", use_container_width=True):
            ...
```

Change to `st.columns(3)` and add:

```python
    primary_cols = st.columns(3)
    with primary_cols[0]:
        if primary("🔌 Connect a database", key="empty_state_connect_btn"):
            st.session_state["sidebar_tab"] = "data"
            st.session_state["open_connections_panel"] = True
            st.toast("Open the Data tab → Connections to add a database", icon="🔌")
            st.rerun()
    with primary_cols[1]:
        with st.popover("📤 Upload a file", use_container_width=True):
            # ... existing file uploader code ...
    with primary_cols[2]:
        kaggle_slug = st.text_input(
            "Kaggle dataset slug or URL",
            placeholder="owner/dataset-name",
            key="empty_state_kaggle_slug",
        )
        if primary("📦 Load Kaggle dataset", key="empty_state_kaggle_btn"):
            if kaggle_slug.strip():
                st.session_state["pending_prompt"] = f"/kaggle {kaggle_slug.strip()}"
                st.rerun()
```

### Test cases

Add to `/Users/lucasribeiro/projects/query_desk/tests/test_kaggle_plugin.py`:

```python
"""Tests for T2.1 — Kaggle dataset plugin."""
import pytest
from query_desk.plugins.builtins.kaggle_dataset import (
    _parse_slug,
    _check_credentials,
    _check_kaggle_installed,
    _safe_table_name,
)


def test_parse_slug_from_url():
    assert _parse_slug("https://www.kaggle.com/datasets/ruchi798/taylor-swift-all-lyrics") == "ruchi798/taylor-swift-all-lyrics"


def test_parse_slug_direct():
    assert _parse_slug("ruchi798/taylor-swift-all-lyrics") == "ruchi798/taylor-swift-all-lyrics"


def test_parse_slug_invalid():
    with pytest.raises(ValueError, match="Could not parse"):
        _parse_slug("just-a-name")


def test_safe_table_name():
    assert _safe_table_name("Taylor Swift All Lyrics!") == "taylor_swift_all_lyrics"
    assert _safe_table_name("data-2024") == "data_2024"
    assert _safe_table_name("") == "kaggle_data"


def test_check_credentials_no_env(monkeypatch):
    monkeypatch.delenv("KAGGLE_USERNAME", raising=False)
    monkeypatch.delenv("KAGGLE_KEY", raising=False)
    monkeypatch.setattr("pathlib.Path.home", lambda: __import__("pathlib").Path("/tmp/nonexistent"))
    assert _check_credentials() is False


def test_check_credentials_with_env(monkeypatch):
    monkeypatch.setenv("KAGGLE_USERNAME", "testuser")
    monkeypatch.setenv("KAGGLE_KEY", "testkey")
    assert _check_credentials() is True


def test_plugin_schema_has_required_fields():
    from query_desk.plugins.builtins import kaggle_dataset
    assert "dataset_slug" in kaggle_dataset.PARAMETERS_SCHEMA["required"]
    assert "dataset_slug" in kaggle_dataset.PARAMETERS_SCHEMA["properties"]
    assert "table_name" in kaggle_dataset.PARAMETERS_SCHEMA["properties"]


def test_plugin_execute_without_slug_returns_error():
    from query_desk.plugins.builtins.kaggle_dataset
    from query_desk.plugins import PluginContext
    ctx = PluginContext(last_df=None, last_sql=None, conversation_id=None, store=None)
    result = kaggle_dataset.execute({}, ctx)
    assert result["success"] is False
    assert "dataset_slug" in result["error"]


def test_plugin_execute_without_kaggle_installed(monkeypatch):
    from query_desk.plugins.builtins import kaggle_dataset
    from query_desk.plugins import PluginContext
    monkeypatch.setattr(kaggle_dataset, "_check_kaggle_installed", lambda: False)
    ctx = PluginContext(last_df=None, last_sql=None, conversation_id=None, store=None)
    result = kaggle_dataset.execute({"dataset_slug": "owner/name"}, ctx)
    assert result["success"] is False
    assert "kaggle" in result["error"].lower()
```

### Acceptance criteria

1. User types `/kaggle ruchi798/taylor-swift-all-lyrics` → the dataset downloads, each CSV file becomes a table in `_local` DuckDB, and the assistant message lists the loaded tables with row counts
2. User pastes a full URL `https://www.kaggle.com/datasets/ruchi798/taylor-swift-all-lyrics` → same behavior as the slug
3. If the `kaggle` package is not installed, the error message says "Install it with: pip install kaggle" — no crash
4. If Kaggle credentials are not configured, the error message points to `~/.kaggle/kaggle.json` — no crash
5. If the dataset contains no loadable files (only images, etc.), the error message says "No CSV/Parquet/JSON/Excel files found"
6. After loading, the LLM can immediately query the loaded tables via `run_sql` with connection `_local`
7. PII columns are detected and reported in the assistant message
8. The empty-state CTA shows three options: Connect, Upload, Kaggle
9. `/help` includes the `/kaggle` command
10. All nine tests pass

### Dependencies
- T1.1 (error containment) should land first — the Kaggle plugin has many failure modes (network, auth, ZIP parsing) that benefit from the crash wrapper
- T1.2 (launch path) is not a hard dependency but should land first for cleaner testing

---

## Execution order

```
T1.2 (launch path)      ──── independent, fast
T1.4 (platform bugs)    ──── independent, fast
T1.1 (error containment) ──── independent, medium
T2.1 (Kaggle plugin)    ──── depends on T1.1 for safe error handling
```

T1.2 and T1.4 can be done in parallel. T1.1 should be done before T2.1.
All four can be done by a workhorse model following these specs without further design input.
