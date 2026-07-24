"""Tests for the per-model tool support profile.

Mirrors the existing pattern in ``test_reasoning_models.py`` for the
``reasoning_profiles.py`` module: pure-function lookup, no I/O.
"""

from __future__ import annotations

import pytest

from query_desk.llm.tool_support import NATIVE, TEXT, tool_support_for


class TestToolSupportLookup:
    def test_qwen3_6_uses_text(self):
        assert tool_support_for("qwen3.6:latest") == TEXT

    def test_qwen3_6_registry_path_uses_text(self):
        assert (
            tool_support_for("registry.ollama.ai/library/qwen3.6:latest") == TEXT
        )

    def test_qwen3_coder_uses_text(self):
        assert tool_support_for("qwen3-coder:30b") == TEXT

    def test_default_unknown_model_uses_native(self):
        assert tool_support_for("llama3.2:latest") == NATIVE

    def test_mistral_defaults_native(self):
        assert tool_support_for("mistral-nemo:latest") == NATIVE

    def test_codestral_defaults_native(self):
        assert tool_support_for("codestral:latest") == NATIVE

    def test_empty_model_defaults_native(self):
        assert tool_support_for("") == NATIVE

    def test_none_defaults_native(self):
        assert tool_support_for(None) == NATIVE

    def test_case_insensitive(self):
        assert tool_support_for("QWEN3.6:latest") == TEXT

    @pytest.mark.parametrize(
        "model_id",
        [
            "qwen3.6:latest",
            "qwen3-coder:30b",
            "qwen3.6:7b",
            "qwen3-coder:7b",
        ],
    )
    def test_text_tagged_models(self, model_id):
        assert tool_support_for(model_id) == TEXT
