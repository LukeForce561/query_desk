"""Characterization tests for OpenAICompatibleProvider URL construction.

These tests lock in the behavior of how the provider builds the request URL
from `base_url`. After R5, the provider normalizes the URL to strip
`/chat/completions` and other endpoint suffixes, so users can paste either
a host root or a full endpoint URL.
"""

from __future__ import annotations

from query_desk.llm.openai_compatible import OpenAICompatibleProvider, _normalize_base_url


class TestNormalizeBaseUrl:
    """Tests for the _normalize_base_url function (the R5 fix)."""

    def test_strips_whitespace(self):
        assert _normalize_base_url("  https://api.openai.com/v1  ") == "https://api.openai.com/v1"

    def test_strips_trailing_slash(self):
        assert _normalize_base_url("https://api.openai.com/v1/") == "https://api.openai.com/v1"

    def test_strips_chat_completions(self):
        assert (
            _normalize_base_url("https://api.groq.com/openai/v1/chat/completions")
            == "https://api.groq.com/openai/v1"
        )

    def test_strips_completions_only(self):
        assert (
            _normalize_base_url("https://api.example.com/v1/completions")
            == "https://api.example.com/v1"
        )

    def test_strips_chat_only(self):
        assert (
            _normalize_base_url("https://api.example.com/v1/chat") == "https://api.example.com/v1"
        )

    def test_preserves_v1(self):
        assert _normalize_base_url("https://api.openai.com/v1") == "https://api.openai.com/v1"

    def test_bare_host(self):
        assert _normalize_base_url("https://api.openai.com") == "https://api.openai.com"

    def test_empty_string(self):
        assert _normalize_base_url("") == ""

    def test_groq_full_endpoint(self):
        """The original bug: pasting https://api.groq.com/openai/v1/chat/completions
        would double-append. After R5, it normalizes cleanly."""
        assert (
            _normalize_base_url("https://api.groq.com/openai/v1/chat/completions")
            == "https://api.groq.com/openai/v1"
        )

    def test_deepseek_full_endpoint(self):
        assert (
            _normalize_base_url("https://api.deepseek.com/v1/chat/completions")
            == "https://api.deepseek.com/v1"
        )

    def test_v1_chat_completions_double_stripped(self):
        """A URL ending in /v1/chat/completions should end up as just the base."""
        # The suffix /v1/chat/completions is in our strip list (longest first).
        # After stripping, result is base.
        url = "https://api.example.com/openai/v1/chat/completions"
        normalized = _normalize_base_url(url)
        # We then append /chat/completions in stream_chat to get the request URL
        request_url = f"{normalized}/chat/completions"
        assert request_url == "https://api.example.com/openai/v1/chat/completions"


class TestProviderIntegration:
    def test_provider_normalizes_on_init(self):
        """Pasting a full endpoint URL into the provider normalizes it."""
        provider = OpenAICompatibleProvider(
            model="gpt-4o",
            api_key="sk-test",
            base_url="https://api.groq.com/openai/v1/chat/completions",
        )
        # The stored base_url should be normalized (no endpoint suffix)
        assert provider.base_url == "https://api.groq.com/openai/v1"

    def test_provider_preserves_v1(self):
        provider = OpenAICompatibleProvider(
            model="gpt-4o",
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        )
        assert provider.base_url == "https://api.openai.com/v1"
