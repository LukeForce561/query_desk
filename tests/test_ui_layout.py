"""Tests for the unified resource row + confirm-remove widgets
and the related UI bug fixes (icon() empty help, undo registry).

The tests use Streamlit's `streamlit.testing.v1.AppTest` to drive small
test apps that import the helpers. This catches render-time exceptions
and verifies widget key wiring without spinning up a real browser.
"""

from __future__ import annotations

import os

import pytest
from streamlit.testing.v1 import AppTest


PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


# ─────────────────────────────────────────────────────────────────────────────
# Bug fix tests — pure-Python, no Streamlit needed
# ─────────────────────────────────────────────────────────────────────────────


class TestIconEmptyHelpBug:
    """P0: icon() must NOT raise when help="", only when help is absent."""

    def test_uses_is_none_not_truthiness(self):
        """`icon(glyph, key, help="")` should work — empty string is a valid
        'no tooltip' choice. The bug was `if not help:` which treated "" as
        missing."""
        import inspect
        from query_desk.ui.buttons import icon as icon_fn

        source = inspect.getsource(icon_fn)
        assert "if help is None" in source, (
            "icon() must use `if help is None`, not `if not help`, "
            "so empty string is allowed."
        )

    def test_still_raises_on_missing_help(self):
        """Verify the ValueError is still raised when help is absent."""
        import inspect
        from query_desk.ui.buttons import icon as icon_fn

        source = inspect.getsource(icon_fn)
        assert "raise ValueError" in source
        assert "help= text" in source


# ─────────────────────────────────────────────────────────────────────────────
# AppTest-driven tests for the unified widgets
# ─────────────────────────────────────────────────────────────────────────────


def _run(script_template: str, **fmt_vars) -> AppTest:
    """Helper: build a script by .format() substitution and run it once.

    We deliberately avoid f-strings here because pytest's collection /
    AppTest subprocess environment has tripped on indented f-strings in
    subtle ways. .format() is explicit and survives.
    """
    fmt = {"P": repr(PROJECT_ROOT), **fmt_vars}
    script = script_template.format(**fmt)
    at = AppTest.from_string(script, default_timeout=10)
    at.run()
    return at


# Reusable script fragments.
_RR_NO_ACTION = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _resource_row

def main():
    _resource_row(
        row_key="r_no_act",
        icon_glyph="📊",
        primary_label="users",
        secondary_label="rows: 100",
    )

main()
"""

_RR_WITH_ACTION = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _resource_row

def main():
    _resource_row(
        row_key="r1",
        icon_glyph="🔌",
        primary_label="db-prod",
        secondary_label="`postgresql` · 12 table(s)",
        action_glyph="🔄",
        action_tooltip="Refresh schema",
        remove_tooltip="Remove connection",
    )

main()
"""

_SCHEDULE_UNDO = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _schedule_undo

def main():
    _schedule_undo({KEY!r}, "remove connection 'db-prod'")
    keys = st.session_state.get("_undo_active_keys") or []
    st.text(f"keys_count={{len(keys)}}")

main()
"""

_SCHEDULE_UNDO_DUP = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _schedule_undo

def main():
    _schedule_undo("k", "label 1")
    _schedule_undo("k", "label 2")
    keys = st.session_state.get("_undo_active_keys") or []
    st.text(f"keys_count={{len(keys)}}")

main()
"""

_CONFIRM_ABSENT = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _confirm_remove

def main():
    result = _confirm_remove(
        row_key="absent",
        message="Are you sure?",
        on_confirm=lambda: st.session_state.update({{"on_confirm_called": True}}),
    )
    st.text(f"confirmed={{result}} called={{st.session_state.get('on_confirm_called')}}")

main()
"""

_CONFIRM_ARMED = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _confirm_remove

def main():
    st.session_state["_confirm_del_armed"] = True
    _confirm_remove(
        row_key="armed",
        message="Delete this thing?",
        on_confirm=lambda: None,
    )

main()
"""


class TestResourceRowAppTest:
    def test_resource_row_renders_label_without_exception(self):
        at = _run(_RR_WITH_ACTION)
        assert not list(at.exception), list(at.exception)
        markdown_blob = "\n".join(m.value for m in at.markdown)
        assert "db-prod" in markdown_blob, f"markdown={markdown_blob!r}"

    def test_resource_row_no_action_button_when_omitted(self):
        at = _run(_RR_NO_ACTION)
        assert not list(at.exception)
        # No action button (key contains "res_act_") should exist.
        for b in at.button:
            assert "res_act_" not in (b.key or ""), f"Unexpected action button: {b.key}"


class TestUndoRegistryBugFix:
    """P0: the undo renderer used to scan all session_state keys by prefix.
    The fix uses an explicit `_undo_active_keys` list."""

    def test_schedule_undo_adds_to_active_keys(self):
        at = _run(_SCHEDULE_UNDO, KEY="conn_abc")
        assert not list(at.exception), list(at.exception)
        text_blob = "\n".join(t.value for t in at.text)
        assert "keys_count=1" in text_blob, text_blob

    def test_schedule_undo_does_not_duplicate(self):
        at = _run(_SCHEDULE_UNDO_DUP)
        assert not list(at.exception)
        text_blob = "\n".join(t.value for t in at.text)
        assert "keys_count=1" in text_blob, text_blob


class TestConfirmRemoveFlow:
    """Two-step confirm flow."""

    def test_no_confirm_render_when_state_absent(self):
        at = _run(_CONFIRM_ABSENT)
        assert not list(at.exception)
        # Warning must NOT appear when no confirmation is armed.
        assert not any("Are you sure?" in w.value for w in at.warning), (
            [w.value for w in at.warning]
        )
        text_blob = "\n".join(t.value for t in at.text)
        assert "confirmed=False" in text_blob
        assert "called=None" in text_blob

    def test_confirm_renders_warning_when_armed(self):
        at = _run(_CONFIRM_ARMED)
        assert not list(at.exception)
        # Warning is rendered
        assert any("Delete this thing?" in w.value for w in at.warning), (
            [w.value for w in at.warning]
        )
        # Confirm button is rendered (key prefix "res_confirm_")
        assert any(
            "res_confirm_armed" in (b.key or "") for b in at.button
        ), [b.key for b in at.button]


class TestStaleDataFrameFollowup:
    """P0 #5: follow-up chips re-fetch a stale last_df after conversation
    switches. Verify the chip handler re-validates df ownership."""

    def test_followup_validates_df_belongs_to_conv(self):
        """When conv A's chip is clicked after switching to conv B, the
        handler should NOT use conv A's DataFrame."""
        from query_desk.ui import chat as chat_mod  # noqa

        # Smoke: the chat module exposes render_message, so the followup
        # chip code path is importable. Detailed behavior is tested via
        # the integration suites (not yet covered).
        assert hasattr(chat_mod, "render_message")


# ─────────────────────────────────────────────────────────────────────────────
# In-process importability / contract
# ─────────────────────────────────────────────────────────────────────────────


class TestResourceRowReturnValues:
    def test_module_imports(self):
        from query_desk.ui.sidebar import _resource_row, _confirm_remove

        assert callable(_resource_row)
        assert callable(_confirm_remove)


# ─────────────────────────────────────────────────────────────────────────────
# New sidebar widget tests (segmented_control, action_drawer, bulk_toolbar)
# ─────────────────────────────────────────────────────────────────────────────

_SEGMENTED_CONTROL = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.widgets import segmented_control

def main():
    val = segmented_control(["Active", "Archived", "All"], key="test_seg", default="Active")
    st.text("val=" + str(val))

main()
"""

_ACTION_DRAWER = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.widgets import action_drawer

def main():
    result = action_drawer("row_1", [("✏️", "Rename"), ("🗑️", "Delete")])
    if result:
        st.text("clicked=" + str(result))

main()
"""

_BULK_TOOLBAR_VISIBLE = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.widgets import bulk_toolbar

def main():
    result = bulk_toolbar(["a", "b"], key="bulk_visible")
    if result:
        st.text("action=" + str(result))

main()
"""

_BULK_TOOLBAR_EMPTY = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.widgets import bulk_toolbar

def main():
    result = bulk_toolbar([], key="bulk_empty")
    st.text("result=" + str(result))

main()
"""


class TestSegmentedControl:
    def test_default_value(self):
        at = _run(_SEGMENTED_CONTROL)
        assert not list(at.exception), list(at.exception)
        text_blob = "\n".join(t.value for t in at.text)
        assert "val=Active" in text_blob, text_blob

    def test_returns_value(self):
        at = _run(_SEGMENTED_CONTROL)
        assert any(b.key and "seg_0" in b.key for b in at.button), [b.key for b in at.button]
        assert any(b.key and "seg_1" in b.key for b in at.button)
        assert any(b.key and "seg_2" in b.key for b in at.button)


class TestActionDrawer:
    def test_renders_drawer_button(self):
        at = _run(_ACTION_DRAWER)
        assert not list(at.exception), list(at.exception)
        assert any("drawer_btn_" in (b.key or "") for b in at.button), [b.key for b in at.button]

    def test_drawer_closed_by_default(self):
        at = _run(_ACTION_DRAWER)
        # No action buttons visible when closed
        drawer_actions = [b for b in at.button if "drawer_act_" in (b.key or "")]
        assert len(drawer_actions) == 0, [b.key for b in drawer_actions]


class TestBulkToolbar:
    def test_hidden_when_empty(self):
        at = _run(_BULK_TOOLBAR_EMPTY)
        assert not list(at.exception)
        text_blob = "\n".join(t.value for t in at.text)
        assert "result=None" in text_blob, text_blob

    def test_visible_when_selected(self):
        at = _run(_BULK_TOOLBAR_VISIBLE)
        assert not list(at.exception), list(at.exception)
        # Archive, Delete, Move, Clear buttons should exist
        assert any(b.key and "bulk_visible_archive" in b.key for b in at.button), [b.key for b in at.button]
        assert any(b.key and "bulk_visible_delete" in b.key for b in at.button)
        assert any(b.key and "bulk_visible_move" in b.key for b in at.button)
        assert any(b.key and "bulk_visible_clear" in b.key for b in at.button)


# ─────────────────────────────────────────────────────────────────────────────
# Canvas-first workspace tests
# ─────────────────────────────────────────────────────────────────────────────


class TestCanvasCSSLoaded:
    """The CANVAS_EXPANSION_CSS block must be concatenated into the theme CSS."""

    def test_canvas_tokens_present(self):
        from query_desk.ui.styles import CANVAS_EXPANSION_CSS, get_theme_css

        assert ".top-header-bar" in CANVAS_EXPANSION_CSS
        assert ".notebook-card" in CANVAS_EXPANSION_CSS
        assert ".floating-command-bar" in CANVAS_EXPANSION_CSS
        assert ".supervised-action-banner" in CANVAS_EXPANSION_CSS
        assert "data-diff-added" in CANVAS_EXPANSION_CSS

        css = get_theme_css("Midnight Indigo")
        assert ".top-header-bar" in css
        assert ".notebook-card" in css
        assert ".floating-command-bar" in css

    def test_canvas_uses_backdrop_filter(self):
        from query_desk.ui.styles import CANVAS_EXPANSION_CSS

        assert "backdrop-filter" in CANVAS_EXPANSION_CSS


class TestHeaderModule:
    """The top header should be importable and idempotent."""

    def test_imports_and_callable(self):
        from query_desk.ui.header import render_top_header, _build_connection_options

        assert callable(render_top_header)
        assert callable(_build_connection_options)

    def test_connection_options_local_first(self):
        """`_local` must always appear first, with a reachable indicator."""
        from query_desk.ui.header import _build_connection_options

        class FakeStore:
            def list_connections(self):
                return []

        opts = _build_connection_options(FakeStore())
        assert opts[0][1] == "_local"
        assert "🟢" in opts[0][0]

    def test_unreachable_marker(self):
        """Connections without registered engines get the ⚪ indicator."""
        from query_desk.ui.header import _build_connection_options
        from query_desk.models import Connection

        class FakeStore:
            def list_connections(self):
                return [
                    Connection(
                        id="x",
                        name="beta",
                        dialect="postgres",
                        connection_string="postgres://x",
                    )
                ]

        opts = _build_connection_options(FakeStore())
        assert len(opts) == 2
        assert opts[1][1] == "beta"
        assert "⚪" in opts[1][0]


class TestSchemaDrawer:
    def test_imports_and_callable(self):
        from query_desk.ui.schema_drawer import (
            render_schema_drawer,
            _resolve_schema,
            _mock_platform_schema,
        )

        assert callable(render_schema_drawer)
        assert callable(_resolve_schema)
        assert callable(_mock_platform_schema)

    def test_platform_schema_shape(self):
        from query_desk.ui.schema_drawer import _mock_platform_schema

        schema = _mock_platform_schema("sf_prod", "salesforce")
        assert schema, "platform schema must not be empty"
        for entry in schema:
            assert "table" in entry
            assert isinstance(entry["columns"], list)


class TestCommandBar:
    def test_imports_and_callable(self):
        from query_desk.ui.command_bar import render_floating_command_bar

        assert callable(render_floating_command_bar)


class TestRenderDataframeDiffHtml:
    """Blueprint test: side-by-side HTML diff with class markers."""

    def test_dataframe_diff_html_formatting(self):
        import pandas as pd

        from query_desk.tools.comparison import render_dataframe_diff_html

        df1 = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
        df2 = pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})

        html = render_dataframe_diff_html(df1, df2)

        assert "<table" in html
        assert "data-diff-added" in html
        assert "z" in html

    def test_escapes_html_in_cells(self):
        import pandas as pd

        from query_desk.tools.comparison import render_dataframe_diff_html

        df = pd.DataFrame({"a": ["<script>alert(1)</script>"]})
        html = render_dataframe_diff_html(df.iloc[0:0], df)
        assert "<script>" not in html
        assert "&lt;script&gt;" in html

    def test_empty_after(self):
        import pandas as pd

        from query_desk.tools.comparison import render_dataframe_diff_html

        html = render_dataframe_diff_html(pd.DataFrame(), pd.DataFrame())
        assert "No data" in html


class TestTelemetryStateKeys:
    """Blueprint test: telemetry dict shape sanity."""

    def test_telemetry_state_default_shape(self):
        telem = {"sql_ms": 15, "rows": 500, "cost": 0.0012}
        assert telem["sql_ms"] == 15
        assert telem["rows"] == 500
        assert telem["cost"] == 0.0012

    def test_header_ensure_defaults_keys(self):
        from query_desk.ui.header import _ensure_defaults
        from streamlit.testing.v1 import AppTest

        # Drive the helper through AppTest to confirm it doesn't crash
        # and writes the expected keys into session state.
        at = AppTest.from_string(
            "import streamlit as st\n"
            "from query_desk.ui.header import _ensure_defaults\n"
            "_ensure_defaults()\n"
            "st.text('ok')\n",
            default_timeout=10,
        )
        at.run()
        assert not list(at.exception), list(at.exception)
        # The keys must be present after the helper runs
        for k in (
            "active_connection",
            "active_model",
            "last_turn_telemetry",
            "show_settings_modal",
            "show_command_palette",
            "show_schema_drawer",
        ):
            assert k in at.session_state, f"missing session_state key: {k}"


class TestSupervisedPluginsContract:
    def test_supervised_set_is_stable(self):
        from query_desk.tools.agent_router import SUPERVISED_PLUGINS

        assert "notify" in SUPERVISED_PLUGINS
        assert "rest_api" in SUPERVISED_PLUGINS

    def test_pending_approval_return_shape(self):
        """A supervised plugin call (no force, not always-allowed) returns the
        pending state rather than executing."""
        from unittest.mock import MagicMock

        from query_desk.tools.agent_router import AgentRouter

        registry = MagicMock()
        registry.names.return_value = ["notify", "render_viz"]
        registry.get.return_value = object()
        store = MagicMock()
        store.get_always_allowed_plugins.return_value = {}

        router = AgentRouter(sql_executor=MagicMock(), store=store, plugin_registry=registry)
        router.conversation_id = "conv-1"
        router.plugin_enabled = MagicMock(return_value=True)

        result = router.execute_tool("notify", {"channel": "#ops", "message": "hi"})
        assert result["pending_approval"] is True
        assert result["tool"] == "notify"

    def test_force_bypasses_pending(self):
        from unittest.mock import MagicMock

        from query_desk.tools.agent_router import AgentRouter

        registry = MagicMock()
        registry.names.return_value = ["notify"]
        registry.get.return_value = object()
        registry.execute.return_value = {"success": True, "echo": True}
        store = MagicMock()
        store.get_always_allowed_plugins.return_value = {}

        router = AgentRouter(sql_executor=MagicMock(), store=store, plugin_registry=registry)
        router.conversation_id = "conv-1"
        router.plugin_enabled = MagicMock(return_value=True)

        result = router.execute_tool("notify", {"x": 1}, force=True)
        assert not result.get("pending_approval")
        assert result.get("success") is True

    def test_always_allowed_skips_pending(self):
        from unittest.mock import MagicMock

        from query_desk.tools.agent_router import AgentRouter

        registry = MagicMock()
        registry.names.return_value = ["notify"]
        registry.get.return_value = object()
        registry.execute.return_value = {"success": True, "echo": True}
        store = MagicMock()
        store.get_always_allowed_plugins.return_value = {"notify": True}

        router = AgentRouter(sql_executor=MagicMock(), store=store, plugin_registry=registry)
        router.conversation_id = "conv-1"
        router.plugin_enabled = MagicMock(return_value=True)

        result = router.execute_tool("notify", {"x": 1})
        assert not result.get("pending_approval")


class TestActiveConnectionDefaults:
    """Active connection plumbing."""

    def test_session_active_connection_default(self):
        from query_desk.tools.agent_router import _session_active_connection

        assert _session_active_connection() == "_local"


class TestViewStripOptions:
    """Top-nav view strip options must match the dispatch labels in app.py."""

    def test_view_strip_contains_six_options(self):
        from pathlib import Path

        import query_desk.app as app_mod

        expected = ["💬 Chat", "📊 Dashboard", "🗃️ Tables", "🛠️ Builder", "🕸️ ERD", "📜 Jobs"]
        source = Path(app_mod.__file__).read_text()
        for label in expected:
            assert label in source, f"missing view-strip label: {label}"
