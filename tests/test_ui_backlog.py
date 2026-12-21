"""Tests for the deferred UI backlog items:

- P1 #8: SQLExecutor public API (get_engine, list_engines, get_local_engine,
  list_local_tables, remove_engine)
- P1 #9: OAuth state CSRF (generate_state, verify_state, round-trip
  verification, expiry, mismatch)
- P2 #10: Recent files refactor uses _resource_row (smoke test)
"""

from __future__ import annotations

import time

import pandas as pd
import pytest
from sqlalchemy import create_engine

from query_desk.platforms.oauth import generate_state, verify_state
from query_desk.tools.sql_executor import SQLExecutor


# ─────────────────────────────────────────────────────────────────────────────
# SQLExecutor public API
# ─────────────────────────────────────────────────────────────────────────────


class TestSQLExecutorPublicAPI:
    def test_get_engine_returns_registered(self):
        exe = SQLExecutor()
        exe.register_engine("test_a", "sqlite:///:memory:", dialect="sqlite")
        engine = exe.get_engine("test_a")
        assert engine is not None

    def test_get_engine_returns_none_for_unknown(self):
        exe = SQLExecutor()
        assert exe.get_engine("nonexistent") is None

    def test_list_engines_lists_all(self):
        exe = SQLExecutor()
        exe.register_engine("a", "sqlite:///:memory:", dialect="sqlite")
        exe.register_engine("b", "sqlite:///:memory:", dialect="sqlite")
        names = exe.list_engines()
        assert set(names) == {"a", "b"}

    def test_get_local_engine_returns_none_when_unregistered(self):
        exe = SQLExecutor()
        assert exe.get_local_engine() is None

    def test_get_local_engine_returns_when_registered(self, tmp_path):
        db = tmp_path / "local.duckdb"
        exe = SQLExecutor()
        exe.register_engine("_local", f"duckdb:///{db}", dialect="duckdb")
        engine = exe.get_local_engine()
        assert engine is not None
        # Dispose so the file handle is released.
        exe.remove_engine("_local")

    def test_remove_engine_returns_true_for_known(self):
        exe = SQLExecutor()
        exe.register_engine("x", "sqlite:///:memory:", dialect="sqlite")
        assert exe.remove_engine("x") is True
        assert exe.get_engine("x") is None

    def test_remove_engine_returns_false_for_unknown(self):
        exe = SQLExecutor()
        assert exe.remove_engine("never") is False

    def test_remove_engine_clears_dialect_and_limits(self):
        exe = SQLExecutor()
        exe.register_engine("y", "sqlite:///:memory:", dialect="sqlite")
        assert exe._dialects.get("y") == "sqlite"
        assert "y" in exe._limits
        exe.remove_engine("y")
        assert exe._dialects.get("y") is None
        assert "y" not in exe._limits


class TestSQLExecutorListLocalTables:
    def test_returns_empty_when_no_local_engine(self):
        exe = SQLExecutor()
        assert exe.list_local_tables() == []

    def test_returns_empty_when_no_tables(self, tmp_path):
        db = tmp_path / "local.duckdb"
        exe = SQLExecutor()
        exe.register_engine("_local", f"duckdb:///{db}", dialect="duckdb")
        try:
            assert exe.list_local_tables() == []
        finally:
            exe.remove_engine("_local")

    def test_lists_user_tables_with_row_count(self, tmp_path):
        db = tmp_path / "local.duckdb"
        exe = SQLExecutor()
        exe.register_engine("_local", f"duckdb:///{db}", dialect="duckdb")
        try:
            engine = exe.get_local_engine()
            df = pd.DataFrame({"id": [1, 2, 3], "name": ["a", "b", "c"]})
            df.to_sql("users", engine, if_exists="replace", index=False)
            df2 = pd.DataFrame({"k": [10, 20]})
            df2.to_sql("events", engine, if_exists="replace", index=False)

            tables = exe.list_local_tables()
            assert {"name": "users", "rows": 3} in tables
            assert {"name": "events", "rows": 2} in tables
        finally:
            exe.remove_engine("_local")

    def test_skips_internal_underscore_tables(self, tmp_path):
        db = tmp_path / "local.duckdb"
        exe = SQLExecutor()
        exe.register_engine("_local", f"duckdb:///{db}", dialect="duckdb")
        try:
            engine = exe.get_local_engine()
            df = pd.DataFrame({"x": [1]})
            df.to_sql("visible", engine, if_exists="replace", index=False)
            df.to_sql("_internal_stuff", engine, if_exists="replace", index=False)
            tables = exe.list_local_tables()
            names = {t["name"] for t in tables}
            assert "visible" in names
            assert "_internal_stuff" not in names
        finally:
            exe.remove_engine("_local")


# ─────────────────────────────────────────────────────────────────────────────
# OAuth state CSRF
# ─────────────────────────────────────────────────────────────────────────────


class TestGenerateState:
    def test_returns_nonempty_string(self):
        s = generate_state(platform="salesforce")
        assert s
        assert isinstance(s, str)

    def test_unique_per_call(self):
        # Each generation uses fresh randomness — must never repeat.
        seen = set()
        for _ in range(50):
            seen.add(generate_state(platform="salesforce"))
        assert len(seen) == 50

    def test_url_safe_no_padding(self):
        s = generate_state(platform="salesforce")
        assert "=" not in s, "b64 padding should be stripped for URL safety"
        # Must only contain base64url-safe characters.
        for ch in s:
            assert ch.isalnum() or ch in "-_"


class TestVerifyState:
    def test_round_trip_succeeds(self):
        s = generate_state(platform="salesforce", connection_id="conn-1")
        assert verify_state(
            received=s, expected_platform="salesforce", expected_connection_id="conn-1"
        )

    def test_round_trip_ignores_conn_when_not_specified(self):
        s = generate_state(platform="salesforce", connection_id="conn-1")
        # Caller may omit connection_id from verification if they're
        # authorizing a fresh connection.
        assert verify_state(received=s, expected_platform="salesforce")

    def test_wrong_platform_rejected(self):
        s = generate_state(platform="salesforce")
        assert not verify_state(received=s, expected_platform="hubspot")

    def test_wrong_connection_rejected(self):
        s = generate_state(platform="salesforce", connection_id="conn-1")
        assert not verify_state(
            received=s, expected_platform="salesforce", expected_connection_id="conn-2"
        )

    def test_empty_state_rejected(self):
        assert not verify_state(received="", expected_platform="salesforce")

    def test_tampered_state_rejected(self):
        s = generate_state(platform="salesforce", connection_id="conn-1")
        # Tamper with one character (must remain URL-safe).
        tampered = s[:-1] + ("A" if s[-1] != "A" else "B")
        assert not verify_state(
            received=tampered,
            expected_platform="salesforce",
            expected_connection_id="conn-1",
        )

    def test_garbage_state_rejected(self):
        assert not verify_state(
            received="not-a-valid-state-token", expected_platform="salesforce"
        )

    def test_expired_state_rejected(self, monkeypatch):
        """States older than TTL should be rejected."""
        s = generate_state(platform="salesforce")
        # Move "now" past the TTL window.
        real_time = time.time
        future = real_time() + 999  # > 600s TTL
        monkeypatch.setattr(
            "query_desk.platforms.oauth.time.time",
            lambda: future,
        )
        # The state was issued at real_time() but verify_state() reads the
        # mocked time.time which is in the future relative to the token's
        # issued_at. That means (now - issued) > TTL → expired.
        assert not verify_state(received=s, expected_platform="salesforce")

    def test_state_includes_platform_after_round_trip(self):
        """Decoded state still carries the platform binding — useful for
        the sidebar to display 'OAuth flow: sf-prod' even if the user
        reloads the page mid-flow."""
        import base64
        import json

        s = generate_state(platform="salesforce", connection_id="abc")
        padded = s + "=" * (-len(s) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
        assert payload["p"] == "salesforce"
        assert payload["c"] == "abc"
        assert isinstance(payload["t"], int)


# ─────────────────────────────────────────────────────────────────────────────
# Recent files refactor — smoke test via AppTest
# ─────────────────────────────────────────────────────────────────────────────


import os
from streamlit.testing.v1 import AppTest


PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


_RECENT_FILES_SCRIPT = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _render_recent_files

def main():
    st.session_state["recent_files"] = [
        "/tmp/sales_2024.csv",
        "/tmp/customers.parquet",
        "/tmp/web_events.jsonl",
    ]
    _render_recent_files()

main()
"""


class TestRecentFilesRefactor:
    def test_uses_resource_row_widgets(self):
        at = AppTest.from_string(
            _RECENT_FILES_SCRIPT.format(P=repr(PROJECT_ROOT)),
            default_timeout=10,
        )
        at.run()
        # No exception raised during render.
        assert not list(at.exception), list(at.exception)
        # All 3 files should appear in the markdown output via the unified row.
        markdown_blob = "\n".join(m.value for m in at.markdown)
        assert "sales_2024.csv" in markdown_blob
        assert "customers.parquet" in markdown_blob
        assert "web_events.jsonl" in markdown_blob

    def test_empty_recent_files_doesnt_crash(self):
        script = """
import sys
sys.path.insert(0, {P})
import streamlit as st
from query_desk.ui.sidebar import _render_recent_files

def main():
    st.session_state["recent_files"] = []
    _render_recent_files()
    st.text("rendered_ok")

main()
""".format(P=repr(PROJECT_ROOT))
        at = AppTest.from_string(script, default_timeout=10)
        at.run()
        assert not list(at.exception)
        # The "rendered_ok" text confirms the function returned.
        assert any("rendered_ok" in t.value for t in at.text)
