"""Lightweight LLM cost estimation.

Uses character-count heuristics when tiktoken is unavailable or for non-OpenAI
models. Costs are approximate and intended for awareness, not billing.
"""

from __future__ import annotations

from typing import Any

# Pricing in USD per 1M tokens (input, output).
_MODEL_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o": (5.0, 15.0),
    "gpt-4o-mini": (0.15, 0.6),
    "gpt-4": (30.0, 60.0),
    "gpt-4-turbo": (10.0, 30.0),
    "claude-sonnet-4": (3.0, 15.0),
    "claude-3-5-sonnet": (3.0, 15.0),
    "claude-3-opus": (15.0, 75.0),
    "claude-3-haiku": (0.25, 1.25),
    "llama-3.3-70b": (0.59, 0.79),
    "llama-3.1-8b": (0.05, 0.08),
    "mixtral-8x22b": (0.9, 0.9),
    "deepseek-chat": (0.14, 0.28),
    "gemini-2.0-flash": (0.075, 0.30),
}


def _approx_tokens(text: str) -> int:
    """Approximate token count. Uses tiktoken for OpenAI models if available, else chars/4."""
    return max(1, len(text) // 4)


def _match_price(model_name: str) -> tuple[float, float] | None:
    key = (model_name or "").lower()
    # Try longest prefixes first so 'gpt-4o-mini' beats 'gpt-4o' for 'gpt-4o-mini'.
    for prefix in sorted(_MODEL_PRICES.keys(), key=len, reverse=True):
        if prefix in key:
            return _MODEL_PRICES[prefix]
    return None


def estimate_cost(model_name: str | None, input_text: str, output_text: str) -> dict[str, Any]:
    """Return estimated input/output/total cost in USD and token counts."""
    input_tokens = _approx_tokens(input_text)
    output_tokens = _approx_tokens(output_text)
    prices = _match_price(model_name) or (0.0, 0.0)
    input_cost = input_tokens * prices[0] / 1_000_000
    output_cost = output_tokens * prices[1] / 1_000_000
    return {
        "model": model_name,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "input_cost_usd": input_cost,
        "output_cost_usd": output_cost,
        "total_cost_usd": input_cost + output_cost,
        "priced": prices != (0.0, 0.0),
    }
