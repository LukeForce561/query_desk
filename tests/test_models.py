"""Task ⑤ (light): defaults sanity for query_desk.models — id factories,
MessageRole values, LLMModel defaults.

Kept intentionally small (8 tests): models are pydantic schemas, most of
their behavior is framework-enforced. These tests pin the values that
other subsystems read (db.py, sidebar.py, app.py).
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime

from query_desk.models import (
    Connection,
    LLMModel,
    LLMProviderConfig,
    Message,
    MessageRole,
    ToolCall,
)

UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


# ---------------------------------------------------------------------------
# id default factories → unique uuid4 strings
# ---------------------------------------------------------------------------


def test_toolcall_ids_are_unique_uuid4_strings():
    ids = [ToolCall(tool="run_sql").id for _ in range(50)]
    assert len(set(ids)) == 50
    assert all(UUID4_RE.match(i) for i in ids)
    # str(uuid.UUID(id)) round-trips — it really is a uuid4
    assert uuid.UUID(ids[0]).version == 4


def test_message_ids_are_unique_uuid4_strings():
    ids = [
        Message(conversation_id="c1", role=MessageRole.user).id
        for _ in range(50)
    ]
    assert len(set(ids)) == 50
    assert all(UUID4_RE.match(i) for i in ids)


def test_connection_ids_are_unique():
    def make(i: int) -> Connection:
        return Connection(
            name=f"conn{i}", dialect="sqlite", connection_string="sqlite:///:memory:"
        )

    ids = [make(i).id for i in range(50)]
    assert len(set(ids)) == 50
    assert all(UUID4_RE.match(i) for i in ids)


def test_llmmodel_ids_are_unique():
    ids = [LLMModel(name=f"m{i}").id for i in range(50)]
    assert len(set(ids)) == 50
    assert all(UUID4_RE.match(i) for i in ids)


# ---------------------------------------------------------------------------
# MessageRole
# ---------------------------------------------------------------------------


def test_message_role_values():
    assert [r.value for r in MessageRole] == ["user", "assistant", "tool"]
    # str-enum: compares equal to its plain-string value (wire format)
    assert MessageRole.user == "user"
    assert MessageRole.assistant == "assistant"
    assert MessageRole.tool == "tool"


# ---------------------------------------------------------------------------
# LLMModel / LLMProviderConfig defaults
# ---------------------------------------------------------------------------


def test_llmmodel_defaults():
    m = LLMModel(name="local llama")
    assert m.temperature == 0.3
    assert m.max_tokens == 4096
    assert m.provider_type == "ollama"
    assert m.model == ""          # no implicit model choice
    assert m.is_active is False
    assert m.api_key is None
    assert m.base_url is None
    assert m.last_used_at is None
    assert isinstance(m.created_at, datetime)


def test_llmproviderconfig_max_tokens_matches_llmmodel():
    """Task ⑦ fix 6 (previously `test_llmproviderconfig_defaults_differ_
    in_max_tokens`, which pinned the 2048-vs-4096 mismatch): both classes
    default to 4096 — the value the multi-model registry uses everywhere:
    db.py `llm_models.max_tokens INTEGER DEFAULT 4096`, the row fallback
    `row[7] or 4096`, and the sidebar's new-model default of 4096.
    LLMProviderConfig is legacy type-hint compat (never instantiated in
    production), so it was aligned UP to 4096. Defaults only affect NEW
    objects — stored rows keep their own values (db.py reads the column)."""
    c = LLMProviderConfig()
    m = LLMModel(name="x")
    assert c.max_tokens == 4096
    assert c.max_tokens == m.max_tokens   # one consistent default
    assert c.temperature == 0.3
    assert c.provider_type == "ollama"
    assert c.model == "llama3.2"   # LLMProviderConfig DOES pick a default model


def test_message_and_connection_field_defaults():
    msg = Message(conversation_id="conv1", role=MessageRole.assistant)
    assert msg.content is None
    assert msg.tool_calls is None
    assert isinstance(msg.created_at, datetime)

    conn = Connection(
        name="local", dialect="sqlite", connection_string="sqlite:///:memory:"
    )
    assert conn.is_active is True
    assert conn.schema_snapshot is None
    assert conn.last_connected_at is None
