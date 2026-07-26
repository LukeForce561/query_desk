"""Tests for the reasoning-model profiles that drive Groq+Qwen handling.

These are the unit tests for `query_desk.llm.reasoning_profiles`:
- The bug we're fixing: QueryDesk was sending ``reasoning_effort="low"``
  for Qwen 3.6 27B, but Groq only accepts ``none`` or ``default`` for
  that model — every chat request failed with HTTP 400.
- These tests lock down the per-model validation so a future regression
  is caught immediately.
"""

from __future__ import annotations

import pytest

from query_desk.llm.reasoning_profiles import (
    build_reasoning_params,
    profile_for_model,
    strip_think_blocks,
)


class TestProfileLookup:
    def test_qwen_3_6_returns_qwen_profile(self):
        p = profile_for_model("qwen/qwen3.6-27b")
        assert p is not None
        assert "none" in p.accepts_effort
        assert "default" in p.accepts_effort
        # CRITICAL: Groq rejects "low" for Qwen 3.6.
        assert "low" not in p.accepts_effort

    def test_qwen_3_32b_returns_qwen_profile_no_effort(self):
        p = profile_for_model("qwen/qwen3-32b")
        assert p is not None
        # Older Qwen — no reasoning_effort support at all.
        assert p.accepts_effort == ()

    def test_gpt_oss_returns_oss_profile(self):
        p = profile_for_model("openai/gpt-oss-20b")
        assert p is not None
        # GPT-OSS accepts low/medium/high but NOT none/default.
        assert "low" in p.accepts_effort
        assert "medium" in p.accepts_effort
        assert "high" in p.accepts_effort
        assert "none" not in p.accepts_effort

    def test_unknown_model_returns_none(self):
        assert profile_for_model("gpt-4o") is None
        assert profile_for_model("claude-3-5-sonnet") is None
        assert profile_for_model("") is None

    def test_case_insensitive_match(self):
        assert profile_for_model("QWEN/Qwen3.6-27B") is not None


class TestBuildReasoningParams:
    def test_qwen_3_6_default(self):
        """The bug we're fixing: must NOT send reasoning_effort=low."""
        params = build_reasoning_params("qwen/qwen3.6-27b")
        assert "reasoning_format" in params
        # CRITICAL: low is invalid for this model.
        assert params.get("reasoning_effort") != "low"
        # Default is "default" or "none", both valid.
        assert params.get("reasoning_effort") in ("default", "none")

    def test_qwen_3_6_explicit_none(self):
        params = build_reasoning_params("qwen/qwen3.6-27b", requested_effort="none")
        assert params["reasoning_effort"] == "none"

    def test_qwen_3_6_rejects_low_silently(self):
        """If user (or code) requests low for Qwen 3.6, drop the param
        rather than sending an invalid value."""
        params = build_reasoning_params("qwen/qwen3.6-27b", requested_effort="low")
        # Either no effort, or a value that's in accepts_effort.
        effort = params.get("reasoning_effort")
        if effort is not None:
            assert effort in ("none", "default")

    def test_qwen_3_32b_no_effort(self):
        params = build_reasoning_params("qwen/qwen3-32b")
        # Older Qwen — no reasoning_effort should be sent.
        assert "reasoning_effort" not in params

    def test_gpt_oss_low_accepted(self):
        params = build_reasoning_params("openai/gpt-oss-20b", requested_effort="low")
        assert params["reasoning_effort"] == "low"

    def test_gpt_oss_none_rejected_silently(self):
        params = build_reasoning_params("openai/gpt-oss-20b", requested_effort="none")
        # "none" is not in GPT-OSS accepts set, so drop it.
        assert "reasoning_effort" not in params

    def test_unknown_model_returns_empty(self):
        assert build_reasoning_params("gpt-4o") == {}
        assert build_reasoning_params("claude-3-5-sonnet-20240620") == {}

    def test_explicit_format_overrides_default(self):
        """An explicit requested_format replaces the profile default;
        effort still falls back to the profile default."""
        params = build_reasoning_params(
            "qwen/qwen3.6-27b", requested_format="hidden"
        )
        assert params.get("reasoning_format") == "hidden"
        assert params.get("reasoning_effort") == "default"

    def test_explicit_effort_overrides_default(self):
        params = build_reasoning_params(
            "qwen/qwen3.6-27b", requested_effort="none"
        )
        assert params["reasoning_effort"] == "none"


class TestStripThinkBlocks:
    """Reasoning-capable models with reasoning_format=raw wrap their
    thinking in ``<think>...</think>`` tags inside the content field."""

    def test_strips_single_block(self):
        out = strip_think_blocks("<think>internal monologue</think>final answer")
        assert out == "final answer"

    def test_strips_multiline_block(self):
        out = strip_think_blocks("<think>\nstep 1\nstep 2\n</think>the answer is 42")
        assert out == "the answer is 42"

    def test_preserves_content_without_think(self):
        assert strip_think_blocks("just a normal answer") == "just a normal answer"

    def test_strips_then_strips_whitespace(self):
        out = strip_think_blocks("<think>thoughts</think>\n\n  real answer  \n")
        # Surrounding whitespace is removed because a think block was present.
        assert out == "real answer"

    def test_preserves_whitespace_when_no_think_block(self):
        """Without a think block, leading/trailing whitespace must be
        preserved (so streaming chunks like ' done' aren't trimmed)."""
        assert strip_think_blocks(" done") == " done"
        assert strip_think_blocks("hello ") == "hello "

    def test_multiple_think_blocks(self):
        out = strip_think_blocks("<think>one</think>middle<think>two</think>end")
        assert out == "middleend"
