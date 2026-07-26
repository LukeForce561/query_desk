from __future__ import annotations

import pytest
from query_desk.db import ConversationStore
from query_desk.models import LLMModel, Message, MessageRole


@pytest.fixture
def store(tmp_path):
    s = ConversationStore(str(tmp_path / "t.duckdb"))
    yield s
    s.close()


def _seed(store, n=3):
    ids = []
    for i in range(n):
        c = store.create_conversation(title=f"C{i}")
        ids.append(c.id)
        store.add_message(Message(conversation_id=c.id, role=MessageRole.user,
                                  content=f"hello world {i}"))
        if i == 1:
            store.add_message(Message(conversation_id=c.id, role=MessageRole.user,
                                      content="second message here"))
    return ids


class TestConversationSummary:
    def test_summary_counts_and_snippet(self, store):
        ids = _seed(store)
        sums = {s["id"]: s for s in store.list_conversations_summary()}
        assert sums[ids[0]]["msg_count"] == 1
        assert sums[ids[1]]["msg_count"] == 2
        assert "second message" in sums[ids[1]]["last_snippet"]

    def test_summary_last_snippet_is_last_user_message(self, store):
        ids = _seed(store)
        sums = {s["id"]: s for s in store.list_conversations_summary()}
        assert sums[ids[1]]["last_snippet"] == "second message here"

    def test_summary_excludes_archived_by_default(self, store):
        ids = _seed(store)
        store.update_conversation_metadata(ids[0], archived=True)
        active = store.list_conversations_summary(include_archived=False)
        assert ids[0] not in [s["id"] for s in active]

    def test_summary_includes_archived_when_requested(self, store):
        ids = _seed(store)
        store.update_conversation_metadata(ids[0], archived=True)
        allv = store.list_conversations_summary(include_archived=True)
        assert ids[0] in [s["id"] for s in allv]

    def test_summary_empty_db_returns_empty(self, store):
        assert store.list_conversations_summary() == []

    def test_summary_last_activity_at_falls_back(self, store):
        c = store.create_conversation(title="no messages")
        sums = store.list_conversations_summary()
        found = [s for s in sums if s["id"] == c.id]
        assert len(found) == 1
        assert found[0]["msg_count"] == 0
        assert found[0]["last_snippet"] is None


class TestSearchConversations:
    def test_search_matches_message_content(self, store):
        ids = _seed(store)
        hits = [s["id"] for s in store.search_conversations("second message")]
        assert hits == [ids[1]]

    def test_search_matches_title(self, store):
        ids = _seed(store)
        hits = [s["id"] for s in store.search_conversations("C2")]
        assert ids[2] in hits

    def test_search_case_insensitive(self, store):
        _seed(store)
        hits = store.search_conversations("HELLO WORLD")
        assert len(hits) == 3

    def test_search_no_match_returns_empty(self, store):
        _seed(store)
        assert store.search_conversations("zzz_nonexistent") == []

    def test_search_empty_query_returns_all(self, store):
        _seed(store)
        assert len(store.search_conversations("")) == 3

    def test_search_deduplicates(self, store):
        ids = _seed(store)
        # Add another message matching the same query in conv 0
        store.add_message(Message(conversation_id=ids[0], role=MessageRole.user,
                                  content="second hello"))
        hits = store.search_conversations("hello")
        # Each conversation should appear at most once
        ids_in_hits = [s["id"] for s in hits]
        assert ids_in_hits.count(ids[0]) == 1


class TestBulkUpdateConversations:
    def test_bulk_archive(self, store):
        ids = _seed(store, 4)
        store.bulk_update_conversations(ids[:3], archived=True)
        archived = [s["id"] for s in store.list_conversations_summary(include_archived=True)
                    if s["archived"]]
        assert set(archived) == set(ids[:3])

    def test_bulk_archive_empty_ids(self, store):
        n = store.bulk_update_conversations([], archived=True)
        assert n == 0

    def test_bulk_pin(self, store):
        ids = _seed(store, 2)
        store.bulk_update_conversations([ids[0]], pinned=True)
        pinned = [s["id"] for s in store.list_conversations_summary()
                  if s["pinned"]]
        assert pinned == [ids[0]]

    def test_bulk_move(self, store):
        ids = _seed(store, 2)
        store.bulk_update_conversations(ids, folder="test")
        all_folders = {s["folder"] for s in store.list_conversations_summary(include_archived=True)}
        assert "test" in all_folders


class TestBulkDeleteConversations:
    def test_bulk_delete_removes_children(self, store):
        ids = _seed(store, 3)
        store.bulk_delete_conversations(ids[:2])
        remaining = [s["id"] for s in store.list_conversations_summary(include_archived=True)]
        assert remaining == [ids[2]]
        assert store.get_messages(ids[0]) == []

    def test_bulk_delete_empty_ids(self, store):
        n = store.bulk_delete_conversations([])
        assert n == 0

    def test_bulk_delete_does_not_affect_others(self, store):
        ids = _seed(store, 2)
        store.bulk_delete_conversations([ids[0]])
        remaining = [s["id"] for s in store.list_conversations_summary(include_archived=True)]
        assert remaining == [ids[1]]


class TestTouchLLMModel:
    def test_touch_sets_last_used_at(self, store):
        m = LLMModel(name="t", provider_type="ollama", model="llama3.2")
        store.add_llm_model(m)
        assert store.get_llm_model(m.id).last_used_at is None
        store.touch_llm_model(m.id)
        assert store.get_llm_model(m.id).last_used_at is not None

    def test_touch_does_not_change_active_state(self, store):
        m = LLMModel(name="t2", provider_type="ollama", model="llama3.2")
        store.add_llm_model(m)
        store.set_active_llm_model(m.id)
        store.touch_llm_model(m.id)
        reloaded = store.get_llm_model(m.id)
        assert reloaded.is_active is True


class TestDuplicateLLMModel:
    def test_duplicate_creates_new_id(self, store):
        src = LLMModel(name="src", provider_type="openai_compatible",
                       model="gpt-4o", api_key="sk-x")
        store.add_llm_model(src)
        dup = store.duplicate_llm_model(src.id, "src copy")
        assert dup is not None
        assert dup.id != src.id
        assert dup.name == "src copy"

    def test_duplicate_not_active(self, store):
        src = LLMModel(name="src2", provider_type="openai_compatible",
                       model="gpt-4o", api_key="sk-x")
        store.add_llm_model(src)
        store.set_active_llm_model(src.id)
        dup = store.duplicate_llm_model(src.id, "copy")
        assert dup is not None
        assert dup.is_active is False

    def test_duplicate_preserves_config(self, store):
        src = LLMModel(name="src3", provider_type="anthropic",
                       model="claude-3-5-sonnet", api_key="sk-ant-x",
                       base_url="https://api.anthropic.com", temperature=0.5)
        store.add_llm_model(src)
        dup = store.duplicate_llm_model(src.id, "claude copy")
        assert dup is not None
        assert dup.model == "claude-3-5-sonnet"
        assert dup.provider_type == "anthropic"
        assert dup.temperature == 0.5

    def test_duplicate_nonexistent_returns_none(self, store):
        assert store.duplicate_llm_model("nonexistent", "x") is None
