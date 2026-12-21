"""Tests for query_desk.utils.costs — token estimation and pricing."""

from __future__ import annotations

from query_desk.utils.costs import estimate_cost


class TestEstimateCost:
    def test_known_model_priced(self):
        result = estimate_cost("gpt-4o", "Hello", "Hi there")
        assert result["priced"] is True
        assert result["input_tokens"] > 0
        assert result["output_tokens"] > 0
        assert result["total_cost_usd"] > 0

    def test_unknown_model_unpriced(self):
        result = estimate_cost("some-unknown-model-xyz", "Hello", "Hi")
        assert result["priced"] is False
        assert result["total_cost_usd"] == 0

    def test_none_model_unpriced(self):
        result = estimate_cost(None, "Hello", "Hi")
        assert result["priced"] is False

    def test_tokens_approximated_from_chars(self):
        """Token count is chars // 4 (approximation)."""
        result = estimate_cost(None, "a" * 400, "b" * 200)
        assert result["input_tokens"] == 100
        assert result["output_tokens"] == 50

    def test_empty_strings(self):
        """Empty text returns minimum 1 token (avoids div-by-zero in cost math)."""
        result = estimate_cost("gpt-4o", "", "")
        assert result["input_tokens"] >= 1
        assert result["output_tokens"] >= 1
        # Even 1 token at gpt-4o rates is a tiny non-zero cost.
        assert result["total_cost_usd"] > 0

    def test_minimum_one_token(self):
        """Even a 1-char string should count as ≥1 token (avoid div-by-zero edge cases)."""
        result = estimate_cost(None, "x", "y")
        assert result["input_tokens"] >= 1
        assert result["output_tokens"] >= 1

    def test_model_prefix_matching(self):
        """gpt-4o-mini should match the gpt-4o-mini price tier, not gpt-4o."""
        mini = estimate_cost("gpt-4o-mini", "x", "x")
        full = estimate_cost("gpt-4o", "x", "x")
        # mini is cheaper than full
        assert mini["total_cost_usd"] < full["total_cost_usd"]

    def test_anthropic_pricing(self):
        result = estimate_cost("claude-3-5-sonnet", "x", "x")
        assert result["priced"] is True
        assert result["total_cost_usd"] > 0

    def test_input_more_expensive_than_output_for_gpt4o(self):
        """OpenAI charges more for output than input on most models — sanity check."""
        # gpt-4o: $5/1M input, $15/1M output
        result = estimate_cost("gpt-4o", "x", "x")
        assert result["output_cost_usd"] > result["input_cost_usd"]
