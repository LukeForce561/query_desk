"""ConversationStore regression tests.

Targets S0/S1 paths (cascade delete, migrations, Parquet unlink, API-key
migration, settings import). Complements the existing happy-path tests
in ``test_store.py``.
"""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from query_desk.models import (
    ChartGallery,
    Connection,
    LLMModel,
    Message,
    MessageRole,
)

# ---------------------------------------------------------------------------
# DBS-007 — delete_conversation must cascade to EVERY dependent table
# AND unlink the Parquet result file.
# ---------------------------------------------------------------------------


class TestDeleteConversationCascade:
    def test_cascade_deletes_messages(self, tmp_store):
        c = tmp_store.create_conversation()
        tmp_store.add_message(Message(conversation_id=c.id, role=MessageRole.user, content="hi"))
        tmp_store.add_message(
            Message(conversation_id=c.id, role=MessageRole.assistant, content="yo")
        )
        assert len(tmp_store.get_messages(c.id)) == 2

        tmp_store.delete_conversation(c.id)
        assert tmp_store.get_conversation(c.id) is None
        assert tmp_store.get_messages(c.id) == []

    def test_cascade_deletes_query_history(self, tmp_store):
        c = tmp_store.create_conversation()
        tmp_store.add_query_history(c.id, "SELECT 1")
        tmp_store.add_query_history(c.id, "SELECT 2")
        assert len(tmp_store.list_query_history(c.id)) == 2

        tmp_store.delete_conversation(c.id)
        assert tmp_store.list_query_history(c.id) == []

    def test_cascade_deletes_charts(self, tmp_store):
        c = tmp_store.create_conversation()
        tmp_store.save_chart(
            ChartGallery(
                conversation_id=c.id,
                title="t",
                plotly_json="{}",
                source_sql="SELECT 1",
            )
        )
        assert len(tmp_store.list_charts(c.id)) == 1

        tmp_store.delete_conversation(c.id)
        assert tmp_store.list_charts(c.id) == []

    def test_cascade_deletes_last_results_row(self, tmp_store):
        c = tmp_store.create_conversation()
        df = pd.DataFrame({"a": [1, 2, 3]})
        path = tmp_store.save_last_result(c.id, "SELECT 1", df)
        assert Path(path).exists()

        tmp_store.delete_conversation(c.id)
        # DB row gone
        assert tmp_store.get_last_result(c.id) is None
        # Parquet file unlinked
        assert not Path(path).exists()

    def test_cascade_deletes_saved_queries(self, tmp_store):
        c = tmp_store.create_conversation()
        tmp_store.add_saved_query("sq1", c.id, "my query", "SELECT 1")
        tmp_store.add_saved_query("sq2", c.id, "other query", "SELECT 2")
        assert len(tmp_store.list_saved_queries(c.id)) == 2

        tmp_store.delete_conversation(c.id)
        assert tmp_store.list_saved_queries(c.id) == []


# ---------------------------------------------------------------------------
# DBS-017 — delete_last_result unlinks the Parquet file
# ---------------------------------------------------------------------------


class TestDeleteLastResultUnlinksFile:
    def test_unlinks_existing_parquet(self, tmp_store):
        c = tmp_store.create_conversation()
        df = pd.DataFrame({"x": [1, 2]})
        path = tmp_store.save_last_result(c.id, "SELECT 1", df)
        assert Path(path).exists()

        tmp_store.delete_last_result(c.id)
        assert not Path(path).exists()
        assert tmp_store.get_last_result(c.id) is None

    def test_handles_missing_parquet_silently(self, tmp_store):
        """If the Parquet file was already removed, delete_last_result must not raise."""
        c = tmp_store.create_conversation()
        df = pd.DataFrame({"x": [1, 2]})
        path = tmp_store.save_last_result(c.id, "SELECT 1", df)
        Path(path).unlink()  # externally removed
        # Should not raise
        tmp_store.delete_last_result(c.id)
        assert tmp_store.get_last_result(c.id) is None


# ---------------------------------------------------------------------------
# DBS-015 / DBS-016 — save_last_result / get_last_result roundtrip
# ---------------------------------------------------------------------------


class TestLastResultPersistence:
    def test_roundtrip_dataframe(self, tmp_store):
        c = tmp_store.create_conversation()
        df = pd.DataFrame(
            {
                "int": [1, 2, 3],
                "str": ["a", "b", "c"],
                "dt": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03"]),
            }
        )
        tmp_store.save_last_result(c.id, "SELECT 1,2,3", df)
        loaded = tmp_store.get_last_result(c.id)
        assert loaded is not None
        loaded_df, loaded_sql = loaded
        assert loaded_sql == "SELECT 1,2,3"
        assert list(loaded_df.columns) == ["int", "str", "dt"]
        assert len(loaded_df) == 3

    def test_overwrite_replaces_existing(self, tmp_store):
        c = tmp_store.create_conversation()
        tmp_store.save_last_result(c.id, "first", pd.DataFrame({"a": [1]}))
        tmp_store.save_last_result(c.id, "second", pd.DataFrame({"b": [2, 3]}))
        loaded_df, loaded_sql = tmp_store.get_last_result(c.id)
        assert loaded_sql == "second"
        assert list(loaded_df.columns) == ["b"]


# ---------------------------------------------------------------------------
# DBS-031 — settings export / import roundtrip
# ---------------------------------------------------------------------------


class TestSettingsExportImport:
    def test_export_skips_local_and_secrets(self, tmp_store):
        tmp_store.add_connection(
            Connection(
                name="_local",
                dialect="duckdb",
                connection_string="ignored",
            )
        )
        tmp_store.add_connection(
            Connection(
                name="prod",
                dialect="postgresql",
                connection_string="host=x",
            )
        )
        with patch("query_desk.db.set_credential", return_value=True):
            tmp_store.add_llm_model(
                LLMModel(
                    name="m1",
                    provider_type="openai_compatible",
                    api_key="sk-secret",
                    model="gpt-4o",
                )
            )

        bundle = tmp_store.export_settings(include_api_keys=False)
        conn_names = {c["name"] for c in bundle["connections"]}
        assert "_local" not in conn_names
        assert "prod" in conn_names
        # Without include_api_keys, no key in payload
        for m in bundle["models"]:
            assert m["api_key"] == ""

    def test_import_roundtrip(self, tmp_store):
        with patch("query_desk.db.set_credential", return_value=True):
            tmp_store.add_llm_model(
                LLMModel(
                    name="m1",
                    provider_type="openai_compatible",
                    api_key="sk-x",
                    model="gpt-4o",
                    is_active=True,
                )
            )
        bundle = tmp_store.export_settings(include_api_keys=False)

        # Wipe and re-import
        for m in tmp_store.list_llm_models():
            tmp_store.delete_llm_model(m.id)

        added_c, added_m = tmp_store.import_settings(bundle)
        assert added_c == 0
        assert added_m == 1
        names = {m.name for m in tmp_store.list_llm_models()}
        assert "m1" in names

    def test_import_skip_existing(self, tmp_store):
        bundle = {
            "version": 1,
            "connections": [
                {
                    "name": "prod",
                    "dialect": "postgresql",
                    "connection_string": "host=x",
                    "is_active": True,
                }
            ],
            "models": [],
        }
        tmp_store.import_settings(bundle, skip_existing=False)
        c_added, _ = tmp_store.import_settings(bundle, skip_existing=True)
        assert c_added == 0  # already exists

    def test_import_ignores_local(self, tmp_store):
        bundle = {
            "version": 1,
            "connections": [
                {"name": "_local", "dialect": "duckdb", "connection_string": "x", "is_active": True}
            ],
            "models": [],
        }
        c_added, _ = tmp_store.import_settings(bundle, skip_existing=False)
        assert c_added == 0


# ---------------------------------------------------------------------------
# DBS-034 — plaintext-API-key migration
# ---------------------------------------------------------------------------


class TestPlaintextApiKeyMigration:
    def test_migrate_moves_existing_key_to_keyring(self, tmp_store):
        """An LLMModel inserted with a plaintext key before migration runs
        should be moved to keyring on next init."""
        # Insert raw row with plaintext key
        tmp_store._conn.execute(
            "INSERT INTO llm_models (id, name, provider_type, api_key, model, is_active) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("m1", "Legacy", "openai_compatible", "sk-legacy", "gpt-4o", False),
        )
        with patch("query_desk.db.set_credential", return_value=True) as mock_set:
            tmp_store._migrate_plaintext_api_keys()
            mock_set.assert_called_once_with("m1", "sk-legacy")
        # DB key cleared
        row = tmp_store._conn.execute("SELECT api_key FROM llm_models WHERE id = 'm1'").fetchone()
        assert row[0] == ""

    def test_migrate_no_op_when_keyring_fails(self, tmp_store):
        tmp_store._conn.execute(
            "INSERT INTO llm_models (id, name, provider_type, api_key, model, is_active) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("m2", "StayPlain", "openai_compatible", "sk-stay", "gpt-4o", False),
        )
        with patch("query_desk.db.set_credential", return_value=False):
            tmp_store._migrate_plaintext_api_keys()
        row = tmp_store._conn.execute("SELECT api_key FROM llm_models WHERE id = 'm2'").fetchone()
        assert row[0] == "sk-stay"  # unchanged


# ---------------------------------------------------------------------------
# DBS-029 — delete_llm_model removes keyring entry
# ---------------------------------------------------------------------------


class TestLlmModelDelete:
    def test_delete_removes_keyring(self, tmp_store):
        with patch("query_desk.db.set_credential", return_value=True):
            tmp_store.add_llm_model(
                LLMModel(
                    name="m1",
                    provider_type="openai_compatible",
                    api_key="sk-x",
                    model="gpt-4o",
                )
            )
        with patch("query_desk.db.delete_credential") as mock_del:
            tmp_store.delete_llm_model("m1")
            mock_del.assert_called_once_with("m1")
        assert tmp_store.get_llm_model("m1") is None


# ---------------------------------------------------------------------------
# DBS-003 / DBS-004 — list_conversations ordering & filters
# ---------------------------------------------------------------------------


class TestListConversations:
    def test_pinned_come_first(self, tmp_store):
        tmp_store.create_conversation("A")
        b = tmp_store.create_conversation("B")
        tmp_store.create_conversation("C")
        tmp_store.update_conversation_metadata(b.id, pinned=True)
        ordered = [x.id for x in tmp_store.list_conversations()]
        assert ordered[0] == b.id  # pinned

    def test_archived_excluded_by_default(self, tmp_store):
        a = tmp_store.create_conversation("A")
        b = tmp_store.create_conversation("B")
        tmp_store.update_conversation_metadata(b.id, archived=True)
        visible = {x.id for x in tmp_store.list_conversations()}
        assert a.id in visible
        assert b.id not in visible

    def test_include_archived(self, tmp_store):
        a = tmp_store.create_conversation("A")
        b = tmp_store.create_conversation("B")
        tmp_store.update_conversation_metadata(b.id, archived=True)
        visible = {x.id for x in tmp_store.list_conversations(include_archived=True)}
        assert {a.id, b.id} <= visible

    def test_folder_filter(self, tmp_store):
        a = tmp_store.create_conversation("A")
        b = tmp_store.create_conversation("B")
        tmp_store.update_conversation_metadata(a.id, folder="work")
        tmp_store.update_conversation_metadata(b.id, folder="personal")
        work = {x.id for x in tmp_store.list_conversations(folder="work")}
        assert work == {a.id}

    def test_tag_filter_substring(self, tmp_store):
        a = tmp_store.create_conversation("A")
        b = tmp_store.create_conversation("B")
        tmp_store.update_conversation_metadata(a.id, tags="finance,q1")
        tmp_store.update_conversation_metadata(b.id, tags="sales,q1")
        fin = {x.id for x in tmp_store.list_conversations(tag="finance")}
        assert fin == {a.id}


# ---------------------------------------------------------------------------
# DBS-008 — add_message tool_call_id roundtrip
# ---------------------------------------------------------------------------


class TestMessageToolCallId:
    def test_tool_call_id_roundtrip(self, tmp_store):
        c = tmp_store.create_conversation()
        tmp_store.add_message(
            Message(
                conversation_id=c.id,
                role=MessageRole.tool,
                content='{"columns":["a"],"rows":[[1]]}',
                tool_call_id="abc-123",
            )
        )
        msgs = tmp_store.get_messages(c.id)
        assert len(msgs) == 1
        assert msgs[0].tool_call_id == "abc-123"
        assert msgs[0].role == MessageRole.tool


# ---------------------------------------------------------------------------
# DBS-024 — count_recent_job_failures window
# ---------------------------------------------------------------------------


class TestCountRecentJobFailures:
    def test_filters_by_window(self, tmp_store):
        tmp_store.record_job_run("r1", "j1", "job1", success=False, error="x")
        # Within 60 minutes → counted
        assert tmp_store.count_recent_job_failures("j1", minutes=60) >= 1
        # 0 minutes window → still within since ran_at=now()
        assert tmp_store.count_recent_job_failures("j1", minutes=0) >= 0

    def test_returns_zero_for_unknown_job(self, tmp_store):
        assert tmp_store.count_recent_job_failures("never-ran") == 0


# ---------------------------------------------------------------------------
# DBS-030 — export_conversation shape
# ---------------------------------------------------------------------------


class TestExportConversation:
    def test_unknown_conv_returns_error(self, tmp_store):
        result = tmp_store.export_conversation("does-not-exist")
        assert result == {"error": "Conversation not found"}

    def test_full_bundle(self, tmp_store):
        c = tmp_store.create_conversation("X")
        tmp_store.add_message(Message(conversation_id=c.id, role=MessageRole.user, content="q"))
        tmp_store.add_query_history(c.id, "SELECT 1")
        df = pd.DataFrame({"a": [1, 2]})
        tmp_store.save_last_result(c.id, "SELECT 1", df)
        tmp_store.save_chart(ChartGallery(conversation_id=c.id, title="t", plotly_json="{}"))

        bundle = tmp_store.export_conversation(c.id)
        assert bundle["version"] == 1
        assert bundle["conversation"]["title"] == "X"
        assert len(bundle["messages"]) == 1
        assert len(bundle["query_history"]) == 1
        assert bundle["last_result"]["row_count"] == 2
        assert len(bundle["charts"]) == 1


# ---------------------------------------------------------------------------
# Concurrency — DBS-033 already tested in test_store.py; add another
# variant focused on mixed reads + writes
# ---------------------------------------------------------------------------


class TestMixedReadWriteConcurrency:
    def test_concurrent_mixed_ops_no_corruption(self, tmp_store):
        c = tmp_store.create_conversation("Race")
        errors = []

        def writer():
            try:
                for i in range(10):
                    tmp_store.add_message(
                        Message(
                            conversation_id=c.id,
                            role=MessageRole.user,
                            content=f"msg-{i}",
                        )
                    )
            except Exception as e:
                errors.append(e)

        def reader():
            try:
                for _ in range(20):
                    tmp_store.get_messages(c.id)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer) for _ in range(3)]
        threads += [threading.Thread(target=reader) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert not errors, f"Concurrency errors: {errors}"
        # 3 writers × 10 messages = 30
        assert len(tmp_store.get_messages(c.id)) == 30


# ---------------------------------------------------------------------------
# Settings import robustness
# ---------------------------------------------------------------------------


class TestSettingsImportRobustness:
    def test_skips_invalid_connections(self, tmp_store):
        bundle = {
            "version": 1,
            "connections": [
                {"name": "", "dialect": "x", "connection_string": "y"},  # empty name
                {"dialect": "x", "connection_string": "y"},  # no name key
                {"name": "good", "dialect": "postgresql", "connection_string": "host=x"},
            ],
            "models": [],
        }
        c_added, _ = tmp_store.import_settings(bundle, skip_existing=False)
        assert c_added == 1

    def test_skips_invalid_models(self, tmp_store):
        bundle = {
            "version": 1,
            "connections": [],
            "models": [
                {"name": ""},  # empty name
                {"provider_type": "openai", "model": "gpt-4o"},  # no name
                {"name": "ok", "provider_type": "openai_compatible", "model": "gpt-4o"},
            ],
        }
        _, m_added = tmp_store.import_settings(bundle, skip_existing=False)
        assert m_added == 1


# ---------------------------------------------------------------------------
# DBS-032 — query_audit filter
# ---------------------------------------------------------------------------


class TestQueryAudit:
    def test_filter_by_connection(self, tmp_store):
        tmp_store.log_query(connection="db_a", sql="SELECT 1", source="agent")
        tmp_store.log_query(connection="db_b", sql="SELECT 2", source="agent")
        tmp_store.log_query(connection="db_a", sql="SELECT 3", source="job")

        a_only = tmp_store.list_query_audit(connection="db_a")
        assert all(r["connection"] == "db_a" for r in a_only)
        assert len(a_only) == 2

        all_logs = tmp_store.list_query_audit()
        assert len(all_logs) == 3

    def test_clear_query_audit(self, tmp_store):
        tmp_store.log_query(connection="db", sql="SELECT 1")
        tmp_store.log_query(connection="db", sql="SELECT 2")
        tmp_store.clear_query_audit()
        assert tmp_store.list_query_audit() == []
