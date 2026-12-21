"""Regression tests for context helpers."""

from __future__ import annotations

import uuid
from datetime import datetime

from query_desk.models import Message, MessageRole
from query_desk.tools.context import truncate_messages


class TestTruncateMessages:
    def _make(self, role: MessageRole, content: str, conv_id: str = "") -> Message:
        return Message(
            id=str(uuid.uuid4()),
            conversation_id=conv_id or "conv-1",
            role=role,
            content=content,
            created_at=datetime.now(),
        )

    def test_no_truncation_when_under_window(self):
        msgs = [self._make(MessageRole.user, f"msg{i}") for i in range(3)]
        assert truncate_messages(msgs, window=5) is msgs

    def test_truncation_returns_message_objects(self):
        msgs = [self._make(MessageRole.user, f"msg{i}") for i in range(25)]
        result = truncate_messages(msgs, window=5)
        assert len(result) == 6  # 5 kept + 1 summary note
        for m in result:
            assert isinstance(m, Message)
            assert m.role in MessageRole
            assert hasattr(m, "content")

    def test_summary_note_is_user_role(self):
        msgs = [self._make(MessageRole.user, f"msg{i}") for i in range(10)]
        result = truncate_messages(msgs, window=3)
        note = result[0]
        assert note.role == MessageRole.user
        assert "7 previous messages" in note.content
        assert note.conversation_id == "conv-1"

    def test_truncation_preserves_most_recent(self):
        msgs = [self._make(MessageRole.user, f"msg{i}") for i in range(10)]
        result = truncate_messages(msgs, window=3)
        kept_contents = [m.content for m in result[1:]]
        assert kept_contents == ["msg7", "msg8", "msg9"]
