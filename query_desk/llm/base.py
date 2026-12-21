from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncGenerator


class LLMProviderError(Exception):
    """Raised by an LLM provider when a request fails.

    Distinct from generic exceptions so the UI can surface it as an error
    (with a retry button) rather than streaming it into the assistant message.
    """


@dataclass
class TextChunk:
    """A fragment of natural-language content from the model."""

    content: str


@dataclass
class ReasoningChunk:
    """A fragment of the model's internal reasoning ("thinking") content.

    Returned by reasoning-capable providers (e.g. Qwen 3.6 27B on Groq when
    ``reasoning_format=parsed``) so the UI can render the chain-of-thought
    separately from the final answer. Providers must not include reasoning
    in ``TextChunk`` content when this is yielded — the two streams are
    kept distinct.
    """

    content: str


@dataclass
class ToolCallChunk:
    """A complete tool call emitted by the model via native function calling.

    `arguments` is a JSON-encoded string matching the tool's parameter schema.
    Providers must accumulate streaming deltas internally and only yield a
    ToolCallChunk once the full tool call is available.
    """

    id: str
    name: str
    arguments: str


StreamChunk = TextChunk | ReasoningChunk | ToolCallChunk


class LLMProvider(ABC):
    @abstractmethod
    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncGenerator[StreamChunk, None]: ...

    @abstractmethod
    def list_models(self) -> list[str]: ...
