"""Per-model tool-call capability for the Ollama provider.

Different Ollama-hosted models advertise native tool support differently, and
some models that DO support tools in other contexts (CLI, other clients)
return HTTP 400 ``does not support tools`` from ``registry.ollama.ai``
specifically when QueryDesk's OpenAI-shaped tool payload is sent.

For those models the principled fix is to **skip ``tools`` entirely** and
rely on the existing text-tag tool-call fallback in ``app.py``
(``_extract_tool_calls`` parses ``<function=name>{json}</function>`` out of
free-form model output). The model's structured-output ability is good
enough that the text path works in practice; no chat-time error.

Centralizing capability here mirrors the ``reasoning_profiles.py`` pattern
already used by the OpenAI-compatible provider.

Adding new entries:

    1. Add a row to ``PROFILES`` keyed by a substring match against the
       Ollama model id (case-insensitive). First match wins.
    2. Set ``support="text"`` for models that Ollama rejects or where the
       tool payload trips a 400. The default (``"native"``) is for the
       models where QueryDesk's OpenAI-format tools pass through cleanly.
"""

from __future__ import annotations

from dataclasses import dataclass

# Supported tool-call modes. Keep this enum flat and string-valued so
# callers can compare without importing the class.
NATIVE = "native"  # send ``tools`` to Ollama
TEXT = "text"      # skip ``tools``; use text-tag fallback in app.py


@dataclass(frozen=True)
class ToolSupportProfile:
    """Tool-call capability for a class of Ollama models."""

    model_substrings: tuple[str, ...]
    support: str  # one of NATIVE, TEXT


PROFILES: list[ToolSupportProfile] = [
    # Ollama's registry rejects these with ``does not support tools``
    # even though the upstream models are capable. Sending tools gets
    # a 400; the text-tag fallback parses their output reliably.
    ToolSupportProfile(model_substrings=("qwen3.6",), support=TEXT),
    ToolSupportProfile(model_substrings=("qwen3-coder",), support=TEXT),
]


def tool_support_for(model_id: str) -> str:
    """Return ``"native"`` or ``"text"`` for ``model_id``.

    First-matching profile wins. Unknown models default to ``"native"``
    (we assume tools work; Ollama will return 400 if not, which the
    provider surfaces as ``LLMProviderError``).
    """
    m = (model_id or "").lower()
    if not m:
        return NATIVE
    for p in PROFILES:
        for sub in p.model_substrings:
            if sub in m:
                return p.support
    return NATIVE
