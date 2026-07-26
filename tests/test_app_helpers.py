"""Tests for the helper functions extracted from app.py.

These tests exercise the pure logic without instantiating Streamlit.
"""

from __future__ import annotations

import json

from query_desk.app import (
    _extract_tagged_json,
    _extract_tool_calls,
    _safe_json,
    get_llm_provider,
)
from query_desk.models import LLMProviderConfig

# ---------------------------------------------------------------------------
# _extract_tool_calls — three parsers + dedup
# ---------------------------------------------------------------------------


class TestExtractTaggedJson:
    def test_basic(self):
        text = '<function=run_sql>{"sql":"SELECT 1"}</function>'
        name, body = _extract_tagged_json(text, 0)
        assert name == "run_sql"
        assert body == '{"sql":"SELECT 1"}'

    def test_no_close_tag_preserves_tool_name(self):
        text = '<function=run_sql>{"sql":"SELECT 1"}'
        name, body = _extract_tagged_json(text, 0)
        assert name == "run_sql"
        assert body is None

    def test_non_json_body(self):
        text = "<function=run_sql>not json</function>"
        name, body = _extract_tagged_json(text, 0)
        assert name == "run_sql"
        assert body is None

    def test_nested_braces(self):
        text = '<function=f>{"a":{"b":1}}</function>'
        _, body = _extract_tagged_json(text, 0)
        assert json.loads(body) == {"a": {"b": 1}}


class TestExtractToolCalls:
    def test_tagged_format(self):
        text = '<function=run_sql>{"connection":"_local","sql":"SELECT 1"}</function>'
        calls = _extract_tool_calls(text)
        assert len(calls) == 1
        assert calls[0]["tool"] == "run_sql"
        assert calls[0]["params"]["connection"] == "_local"

    def test_codeblock_format(self):
        text = 'Here is a tool call:\n```json\n{"tool": "list_tables", "params": {"connection": "_local"}}\n```'
        calls = _extract_tool_calls(text)
        assert len(calls) == 1
        assert calls[0]["tool"] == "list_tables"
        assert calls[0]["params"]["connection"] == "_local"

    def test_inline_json_format(self):
        text = (
            'Tool call: {"tool": "run_sql", "params": {"connection": "_local", "sql": "SELECT 2"}}'
        )
        calls = _extract_tool_calls(text)
        assert len(calls) == 1
        assert calls[0]["tool"] == "run_sql"
        assert calls[0]["params"]["sql"] == "SELECT 2"

    def test_dedup_by_tool_and_params(self):
        text = (
            '<function=run_sql>{"sql":"SELECT 1"}</function>'
            '<function=run_sql>{"sql":"SELECT 1"}</function>'
        )
        calls = _extract_tool_calls(text)
        assert len(calls) == 1

    def test_multiple_distinct_calls(self):
        text = (
            '<function=run_sql>{"sql":"SELECT 1"}</function>'
            '<function=list_tables>{"connection":"_local"}</function>'
        )
        calls = _extract_tool_calls(text)
        assert len(calls) == 2
        tools = {c["tool"] for c in calls}
        assert tools == {"run_sql", "list_tables"}

    def test_no_tool_calls(self):
        text = "Just a regular answer with no tool tags."
        assert _extract_tool_calls(text) == []

    def test_malformed_json_in_tag_skipped(self):
        text = "<function=run_sql>{bad json}</function>"
        calls = _extract_tool_calls(text)
        assert calls == []


# ---------------------------------------------------------------------------
# _safe_json / _SafeEncoder
# ---------------------------------------------------------------------------


class TestSafeJson:
    def test_basic(self):
        assert json.loads(_safe_json({"a": 1})) == {"a": 1}

    def test_handles_set(self):
        # sets aren't JSON-serializable by default
        out = _safe_json({"items": {1, 2, 3}})
        loaded = json.loads(out)
        assert "items" in loaded  # stringified

    def test_maxlen_truncates(self):
        s = _safe_json({"a": "x" * 1000}, maxlen=10)
        assert len(s) == 10


# ---------------------------------------------------------------------------
# get_llm_provider factory
# ---------------------------------------------------------------------------


class TestGetLlmProvider:
    def test_ollama(self):
        cfg = LLMProviderConfig(provider_type="ollama", model="llama3.2")
        from query_desk.llm.ollama_provider import OllamaProvider

        p = get_llm_provider(cfg)
        assert isinstance(p, OllamaProvider)

    def test_anthropic(self):
        cfg = LLMProviderConfig(
            provider_type="anthropic", model="claude-3-5-sonnet", api_key="sk-x"
        )
        from query_desk.llm.openai_compatible import AnthropicProvider

        p = get_llm_provider(cfg)
        assert isinstance(p, AnthropicProvider)

    def test_openai_compatible_default(self):
        cfg = LLMProviderConfig(provider_type="openai_compatible", api_key="sk-x", model="gpt-4o")
        from query_desk.llm.openai_compatible import OpenAICompatibleProvider

        p = get_llm_provider(cfg)
        assert isinstance(p, OpenAICompatibleProvider)
        assert p.base_url == "https://api.openai.com/v1"

    def test_openai_compatible_custom_url(self):
        cfg = LLMProviderConfig(
            provider_type="openai_compatible",
            api_key="sk-x",
            model="llama",
            base_url="https://api.groq.com/openai/v1",
        )
        p = get_llm_provider(cfg)
        assert p.base_url == "https://api.groq.com/openai/v1"
