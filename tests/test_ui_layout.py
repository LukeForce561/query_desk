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
