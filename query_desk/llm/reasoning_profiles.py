"""Reasoning-model profiles for OpenAI-compatible providers.

A "reasoning profile" tells the LLM client:

    - whether the model supports ``reasoning_format`` / ``reasoning_effort``
    - which values are accepted (Groq rejects invalid values with HTTP 400)
    - the default format/effort to use when reasoning is desired

Centralizing this here means ``openai_compatible.py`` doesn't have to
hard-code per-model magic strings (which were the source of the Qwen-3.6
HTTP 400 in production — ``reasoning_effort=low`` is invalid for that
model).

Adding new providers or models:

    1. Add an entry to ``PROFILES`` keyed by a substring match against
       the model id (case-insensitive). The first matching profile wins.
    2. The ``accepts`` set must list every value the provider accepts for
       ``reasoning_effort`` so the ``best_effort_for()`` helper can pick a
       safe default instead of relying on the model name alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ReasoningProfile:
    """Capability / behavior hints for a specific reasoning-capable model."""

    # The substring(s) that match the model id (case-insensitive). First match wins.
    model_substrings: tuple[str, ...]
    # Accepted `reasoning_format` values, in preference order (most → least preferred).
    preferred_format: str = "parsed"
    # Accepted `reasoning_effort` values for this model.
    accepts_effort: tuple[str, ...] = field(default_factory=tuple)
    # Default effort when caller doesn't specify.
    default_effort: str = "default"


# Profiles in order of preference (first match wins).
PROFILES: list[ReasoningProfile] = [
    # Qwen 3.6 27B on Groq — only "none" or "default" are valid for
    # reasoning_effort. Using "low" returns HTTP 400.
    ReasoningProfile(
        model_substrings=("qwen3.6", "qwen-3.6"),
        accepts_effort=("none", "default"),
        default_effort="default",
    ),
    # Older Qwen models (e.g. qwen3-32b on providers that hosted it before
    # Groq renamed/replaced it with qwen3.6-27b) — no reasoning params accepted.
    # We don't send reasoning_effort at all for them.
    ReasoningProfile(
        model_substrings=("qwen",),
        accepts_effort=(),
        default_effort="",
    ),
    # OpenAI GPT-OSS on Groq — accepts low/medium/high but NOT none/default.
    ReasoningProfile(
        model_substrings=("gpt-oss",),
        accepts_effort=("low", "medium", "high"),
        default_effort="low",
    ),
    # DeepSeek reasoning.
    ReasoningProfile(
        model_substrings=("deepseek-reasoner",),
        accepts_effort=(),
        default_effort="",
    ),
]


def profile_for_model(model_id: str) -> ReasoningProfile | None:
    """Find the first profile whose substring matches the model id.

    Returns None if no profile matches (i.e. model is not known to be a
    reasoning-capable model). The caller may then opt to send NO
    reasoning-format parameters at all.
    """
    m = (model_id or "").lower()
    if not m:
        return None
    for p in PROFILES:
        for sub in p.model_substrings:
            if sub in m:
                return p
    return None


def build_reasoning_params(
    model_id: str,
    *,
    requested_effort: str | None = None,
    requested_format: str | None = None,
) -> dict:
    """Return only the reasoning params that are valid for this model.

    Returns an empty dict when the model doesn't support reasoning params
    OR when a value was requested that the model doesn't accept
    (we drop the param rather than send an invalid value and trigger
    an HTTP 400).

    A model that supports ``reasoning_format`` but NOT ``reasoning_effort``
    (e.g. older Qwen 3 32B on Groq) yields an empty dict — sending
    ``reasoning_format=parsed`` without an effort would also 400 since
    that combination isn't supported.
    """
    p = profile_for_model(model_id)
    if p is None:
        return {}

    # Models without accepts_effort are not safe to send any reasoning
    # format (the pair is mandatory on some providers).
    if not p.accepts_effort:
        return {}

    fmt = requested_format if requested_format is not None else p.preferred_format
    # `None` means "use the profile default"; an explicit string overrides.
    effort = requested_effort if requested_effort is not None else p.default_effort

    out: dict = {}
    if fmt:
        out["reasoning_format"] = fmt
    if effort and effort in p.accepts_effort:
        out["reasoning_effort"] = effort
    return out


_THINK_BLOCK_RE = None  # lazy-compiled


def strip_think_blocks(content: str) -> str:
    """Remove ``<think>...</think>`` blocks from raw text content.

    Used when the provider returns ``reasoning_format=raw`` and the model
    embeds its thinking inside ``<think>`` tags within the main content
    field. Without stripping, the user sees the model's internal monologue
    in the chat output.

    Returns the content with think blocks removed. Only strips leading/
    trailing whitespace when a think block was actually found — to
    preserve leading spaces in normal content (e.g. a single " " chunk).
    """
    import re

    global _THINK_BLOCK_RE
    if _THINK_BLOCK_RE is None:
        _THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
    cleaned = _THINK_BLOCK_RE.sub("", content)
    if cleaned != content:
        # A block was present; safe to strip surrounding whitespace.
        return cleaned.strip()
    return cleaned
