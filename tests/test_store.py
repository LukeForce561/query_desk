"""Tests for query_desk.db.ConversationStore — DuckDB-backed persistence.

Uses a temp DuckDB file via the `tmp_store` fixture. Keyring calls are
monkeypatched so tests don't touch the real OS keychain.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pandas as pd

from query_desk.models import (
    Connection,
    LLMModel,
    Message,
    MessageRole,
    ToolCall,
)


class TestConversationCRUD:
    def test_create(self, tmp_store):
        c = tmp_store.create_conversation("Test", folder="work", tags="a,b")
        assert c.title == "Test"
        assert c.folder == "work"
        assert c.tags == "a,b"
        assert c.pinned is False
        assert c.archived is False

    def test_get(self, tmp_store):
        c = tmp_store.create_conversation("X")
        loaded = tmp_store.get_conversation(c.id)
        assert loaded is not None
        assert loaded.id == c.id
        assert loaded.title == "X"

    def test_get_missing_returns_none(self, tmp_store):
        assert tmp_store.get_conversation("nonexistent") is None

    def test_list(self, tmp_store):
        tmp_store.create_conversation("A")
        tmp_store.create_conversation("B")
        convs = tmp_store.list_conversations()
        assert len(convs) == 2

    def test_list_excludes_archived_by_default(self, tmp_store):
        a = tmp_store.create_conversation("active")
        z = tmp_store.create_conversation("archived", archived=True)
        assert {c.id for c in tmp_store.list_conversations()} == {a.id}
        assert {c.id for c in tmp_store.list_conversations(include_archived=True)} == {a.id, z.id}

    def test_list_filter_by_folder(self, tmp_store):
        tmp_store.create_conversation("A", folder="work")
        tmp_store.create_conversation("B", folder="personal")
        work = tmp_store.list_conversations(folder="work")
        assert len(work) == 1
        assert work[0].title == "A"

    def test_list_filter_by_tag(self, tmp_store):
        tmp_store.create_conversation("A", tags="sprint,urgent")
        tmp_store.create_conversation("B", tags="backlog")
        urgent = tmp_store.list_conversations(tag="urgent")
        assert len(urgent) == 1

    def test_update_title(self, tmp_store):
        c = tmp_store.create_conversation("old")
        tmp_store.update_conversation_title(c.id, "new")
        assert tmp_store.get_conversation(c.id).title == "new"

    def test_update_metadata(self, tmp_store):
        c = tmp_store.create_conversation("X")
        tmp_store.update_conversation_metadata(c.id, pinned=True, folder="new")
        loaded = tmp_store.get_conversation(c.id)
        assert loaded.pinned is True
        assert loaded.folder == "new"

    def test_delete_cascades(self, tmp_store):
        c = tmp_store.create_conversation("X")
        tmp_store.add_message(Message(conversation_id=c.id, role=MessageRole.user, content="hi"))
        tmp_store.delete_conversation(c.id)
        assert tmp_store.get_conversation(c.id) is None
        assert tmp_store.get_messages(c.id) == []


class TestMessageCRUD:
    def test_add_user_message(self, tmp_store):
        c = tmp_store.create_conversation("X")
        msg = Message(conversation_id=c.id, role=MessageRole.user, content="hi")
        # add_message returns None; the message is persisted
        tmp_store.add_message(msg)
        loaded = tmp_store.get_messages(c.id)
        assert len(loaded) == 1
        assert loaded[0].role == MessageRole.user
        assert loaded[0].content == "hi"

    def test_add_assistant_with_tool_calls(self, tmp_store):
        c = tmp_store.create_conversation("X")
        tmp_store.add_message(
            Message(
                conversation_id=c.id,
                role=MessageRole.assistant,
                content="",
                tool_calls=[ToolCall(tool="run_sql", params={"connection": "_local"})],
            )
        )
        loaded = tmp_store.get_messages(c.id)
        assert len(loaded) == 1
        assert loaded[0].tool_calls[0].tool == "run_sql"

    def test_get_messages_ordered(self, tmp_store):
        c = tmp_store.create_conversation("X")
        for i in range(3):
            tmp_store.add_message(
                Message(conversation_id=c.id, role=MessageRole.user, content=f"msg{i}")
            )
        msgs = tmp_store.get_messages(c.id)
        assert [m.content for m in msgs] == ["msg0", "msg1", "msg2"]


class TestConnectionCRUD:
    def test_roundtrip_with_date_schema(self, tmp_store):
        """The bug we hit: date objects in schema_snapshot must serialize cleanly."""
        conn = Connection(
            name="test_db",
            dialect="duckdb",
            connection_string="duckdb:///tmp/test.db",
            schema_snapshot=[
                {
                    "table": "users",
                    "columns": [{"name": "birthday", "type": "DATE"}],
                    "samples": [{"id": 1, "birthday": date(2024, 1, 15)}],
                }
            ],
        )
        tmp_store.add_connection(conn)
        loaded = tmp_store.get_connection("test_db")
        assert loaded is not None
        sample_date = loaded.schema_snapshot[0]["samples"][0]["birthday"]
        assert sample_date == "2024-01-15"

    def test_list_connections_includes_local(self, tmp_store):
        tmp_store.add_connection(Connection(name="_local", dialect="duckdb", connection_string="x"))
        tmp_store.add_connection(
            Connection(name="prod", dialect="postgresql", connection_string="y")
        )
        names = {c.name for c in tmp_store.list_connections()}
        assert "_local" in names
        assert "prod" in names

    def test_update_existing_connection(self, tmp_store):
        """add_connection is upsert: re-adding with same name should update."""
        conn = Connection(name="x", dialect="duckdb", connection_string="a")
        tmp_store.add_connection(conn)
        conn.connection_string = "b"
        tmp_store.add_connection(conn)
        assert tmp_store.get_connection("x").connection_string == "b"


class TestSavedQueries:
    def test_add_and_list(self, tmp_store):
        tmp_store.add_saved_query("q1", "conv1", "Top customers", "SELECT * FROM c")
        queries = tmp_store.list_saved_queries()
        assert len(queries) == 1
        assert queries[0]["name"] == "Top customers"

    def test_delete(self, tmp_store):
        tmp_store.add_saved_query("q1", None, "X", "SELECT 1")
        tmp_store.delete_saved_query("q1")
        assert tmp_store.list_saved_queries() == []


class TestJobRuns:
    def test_record_and_list(self, tmp_store):
        tmp_store.record_job_run(
            "run1",
            "job1",
            "test job",
            success=True,
            rows=100,
            duration_ms=50,
        )
        runs = tmp_store.list_job_runs()
        assert len(runs) == 1
        assert runs[0]["job_id"] == "job1"
        assert runs[0]["success"] is True

    def test_count_recent_failures(self, tmp_store):
        for i in range(3):
            tmp_store.record_job_run(f"r{i}", "job1", "x", success=False)
        assert tmp_store.count_recent_job_failures("job1", minutes=60) == 3


class TestLastResult:
    def test_save_and_get(self, tmp_store):
        c = tmp_store.create_conversation("X")
        df = pd.DataFrame({"a": [1, 2, 3]})
        path = tmp_store.save_last_result(c.id, "SELECT 1", df)
        assert path is not None
        loaded = tmp_store.get_last_result(c.id)
        assert loaded is not None
        df_loaded, sql = loaded
        assert sql == "SELECT 1"
        assert df_loaded["a"].tolist() == [1, 2, 3]

    def test_empty_df_is_persisted(self, tmp_store):
        """An empty DataFrame is still saved (returns a path), and loaded back as empty."""
        c = tmp_store.create_conversation("X")
        path = tmp_store.save_last_result(c.id, "SELECT 1", pd.DataFrame())
        assert path is not None
        loaded = tmp_store.get_last_result(c.id)
        assert loaded is not None
        df_loaded, sql = loaded
        assert sql == "SELECT 1"
        assert len(df_loaded) == 0


class TestLLMModels:
    def test_add_and_list(self, tmp_store):
        with patch("query_desk.db.set_credential", return_value=True):
            m = LLMModel(
                name="gpt-4o",
                provider_type="openai_compatible",
                model="gpt-4o",
                api_key="sk-test",
                base_url="https://api.openai.com/v1",
            )
            tmp_store.add_llm_model(m)
        models = tmp_store.list_llm_models()
        assert len(models) == 1
        assert models[0].name == "gpt-4o"

    def test_fallback_to_db_when_keyring_fails(self, tmp_store):
        """If set_credential returns False (keyring unavailable), the key stays in DB."""
        with patch("query_desk.db.set_credential", return_value=False):
            m = LLMModel(
                name="gpt-4o",
                provider_type="openai_compatible",
                model="gpt-4o",
                api_key="sk-plaintext",
            )
            tmp_store.add_llm_model(m)
        with patch("query_desk.db.get_credential", return_value=None):
            models = tmp_store.list_llm_models()
        assert models[0].api_key == "sk-plaintext"


class TestQueryAudit:
    def test_log_and_list(self, tmp_store):
        tmp_store.log_query(connection="_local", sql="SELECT 1", source="test")
        entries = tmp_store.list_query_audit()
        assert len(entries) == 1
        assert entries[0]["sql"] == "SELECT 1"

    def test_filter_by_connection(self, tmp_store):
        tmp_store.log_query(connection="a", sql="SELECT 1")
        tmp_store.log_query(connection="b", sql="SELECT 2")
        only_a = tmp_store.list_query_audit(connection="a")
        assert len(only_a) == 1
        assert only_a[0]["connection"] == "a"

    def test_clear(self, tmp_store):
        tmp_store.log_query(connection="_local", sql="SELECT 1")
        tmp_store.clear_query_audit()
        assert tmp_store.list_query_audit() == []


class TestWriteLock:
    def test_concurrent_writes_dont_corrupt(self, tmp_store):
        """Multiple threads writing simultaneously should not corrupt the DB."""
        import threading

        c = tmp_store.create_conversation("Concurrent")
        errors = []

        def writer(i):
            try:
                tmp_store.add_message(
                    Message(conversation_id=c.id, role=MessageRole.user, content=f"msg{i}")
                )
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert len(tmp_store.get_messages(c.id)) == 20
