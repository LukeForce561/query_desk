"""End-to-end tests for reasoning-model handling in OpenAICompatibleProvider.

These tests use respx to mock Groq's HTTP responses, then verify:

1. The provider sends the CORRECT reasoning_effort for each model family
   (the bug fix — Qwen 3.6 must NOT receive "low").
2. delta.reasoning chunks are yielded as ReasoningChunk (not TextChunk).
3. delta.content with <think>...</think> blocks is cleaned before yielding
   TextChunk — the user never sees the model's internal monologue.
4. The "Say exactly: connected" connection-test prompt would succeed for
   a reasoning model (we verify the parsed-mode response shape works
   when reasoning_format=parsed).
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from query_desk.llm.base import ReasoningChunk, TextChunk, ToolCallChunk
from query_desk.llm.openai_compatible import OpenAICompatibleProvider


def _sse_line(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def _sse_done() -> str:
    return "data: [DONE]\n\n"


def _reasoning_delta(reasoning: str = "") -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"reasoning": reasoning}}],
    }


def _content_delta(content: str) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": content}}],
    }


def _finish_chunk() -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }


# ── Body-shape tests (the regression check for the HTTP 400 bug) ─────────


class TestRequestBodyReasoningParams:
    """The original bug: QueryDesk sent reasoning_effort='low' for Qwen 3.6
    27B, which Groq rejected with HTTP 400. Lock the body shape down."""

    def test_qwen_3_6_sends_valid_effort(self):
        """Qwen 3.6 must send reasoning_effort in {none, default}, never 'low'."""
        captured = {}

        def capture(request):
            captured["body"] = json.loads(request.content)
            # Return a minimal valid SSE response
            return httpx.Response(
                200,
                text=_sse_line(_content_delta("ok")) + _sse_done(),
                headers={"content-type": "text/event-stream"},
            )

        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").mock(side_effect=capture)
            provider = OpenAICompatibleProvider(
                model="qwen/qwen3.6-27b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            asyncio.run(_consume(provider.stream_chat([{"role": "user", "content": "hi"}])))

        body = captured["body"]
        assert body.get("reasoning_format") == "parsed"
        assert body.get("reasoning_effort") in ("none", "default")
        assert body.get("reasoning_effort") != "low"  # The original bug.

    def test_qwen_3_32b_sends_no_reasoning_params(self):
        """Older Qwen models don't accept reasoning params at all."""
        captured = {}

        def capture(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                text=_sse_line(_content_delta("ok")) + _sse_done(),
                headers={"content-type": "text/event-stream"},
            )

        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").mock(side_effect=capture)
            provider = OpenAICompatibleProvider(
                model="qwen/qwen3-32b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            asyncio.run(_consume(provider.stream_chat([{"role": "user", "content": "hi"}])))

        body = captured["body"]
        assert "reasoning_format" not in body
        assert "reasoning_effort" not in body

    def test_gpt_oss_sends_low_by_default(self):
        """GPT-OSS models default to 'low' effort."""
        captured = {}

        def capture(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                text=_sse_line(_content_delta("ok")) + _sse_done(),
                headers={"content-type": "text/event-stream"},
            )

        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").mock(side_effect=capture)
            provider = OpenAICompatibleProvider(
                model="openai/gpt-oss-20b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            asyncio.run(_consume(provider.stream_chat([{"role": "user", "content": "hi"}])))

        body = captured["body"]
        assert body.get("reasoning_effort") == "low"

    def test_unknown_model_sends_no_reasoning_params(self):
        """Plain OpenAI / Anthropic / Ollama — don't leak reasoning fields."""
        captured = {}

        def capture(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                text=_sse_line(_content_delta("ok")) + _sse_done(),
                headers={"content-type": "text/event-stream"},
            )

        with respx.mock(base_url="https://api.openai.com/v1") as mock:
            mock.post("/chat/completions").mock(side_effect=capture)
            provider = OpenAICompatibleProvider(
                model="gpt-4o",
                api_key="sk_test",
                base_url="https://api.openai.com/v1",
            )
            asyncio.run(_consume(provider.stream_chat([{"role": "user", "content": "hi"}])))

        body = captured["body"]
        assert "reasoning_format" not in body
        assert "reasoning_effort" not in body


# ── Stream parsing tests (delta.reasoning + <think> stripping) ─────────


class TestReasoningStreamParsing:
    """Verify the streaming parser separates reasoning from content and
    strips ``<think>`` blocks from raw-mode responses."""

    def test_delta_reasoning_yields_reasoning_chunk(self):
        """With reasoning_format=parsed, Groq puts the chain-of-thought
        in delta.reasoning. The provider must yield ReasoningChunk."""
        body = (
            _sse_line(_reasoning_delta("Here is a thinking process.\n"))
            + _sse_line(_reasoning_delta("\n1. Recognize user request.\n"))
            + _sse_line(_content_delta("connected"))
            + _sse_line(_finish_chunk())
            + _sse_done()
        )
        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").respond(200, text=body)
            provider = OpenAICompatibleProvider(
                model="qwen/qwen3.6-27b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            chunks = asyncio.run(_collect(provider.stream_chat(
                [{"role": "user", "content": "Say exactly: connected"}],
                max_tokens=32,
            )))

        reasonings = [c for c in chunks if isinstance(c, ReasoningChunk)]
        texts = [c for c in chunks if isinstance(c, TextChunk)]
        assert len(reasonings) >= 1
        assert any("thinking" in c.content for c in reasonings)
        # Final answer is just "connected" — no think-block leakage.
        assert "".join(c.content for c in texts) == "connected"

    def test_delta_think_block_in_content_is_stripped(self):
        """With reasoning_format=raw, models embed <think>...</think> in
        delta.content. The provider must strip those blocks before yielding."""
        body = (
            _sse_line(_content_delta("<think>step 1\nstep 2</think>"))
            + _sse_line(_content_delta("the answer is 42"))
            + _sse_done()
        )
        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").respond(200, text=body)
            provider = OpenAICompatibleProvider(
                model="qwen/qwen3.6-27b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            chunks = asyncio.run(_collect(provider.stream_chat(
                [{"role": "user", "content": "hi"}], max_tokens=32
            )))

        texts = [c.content for c in chunks if isinstance(c, TextChunk)]
        joined = "".join(texts)
        # The user never sees "<think>...</think>".
        assert "<think>" not in joined
        assert "step 1" not in joined
        assert "step 2" not in joined
        assert joined == "the answer is 42"

    def test_delta_reasoning_content_yields_both_streams(self):
        """A response with both reasoning and content should produce
        ReasoningChunk + TextChunk in that order."""
        body = (
            _sse_line(_reasoning_delta("reasoning part"))
            + _sse_line(_content_delta("final part"))
            + _sse_done()
        )
        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").respond(200, text=body)
            provider = OpenAICompatibleProvider(
                model="qwen/qwen3.6-27b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            chunks = asyncio.run(_collect(provider.stream_chat(
                [{"role": "user", "content": "hi"}], max_tokens=32
            )))

        kinds = [type(c).__name__ for c in chunks]
        # Order: reasoning first, then content.
        assert "ReasoningChunk" in kinds
        assert "TextChunk" in kinds
        assert kinds.index("ReasoningChunk") < kinds.index("TextChunk")


# ── Connection-test regression (max_tokens budget) ──────────────────────


class TestConnectionTestScenario:
    """The 'Say exactly: connected' prompt that the sidebar uses as a
    smoke test must work end-to-end with a reasoning model."""

    def test_parsed_response_yields_answer_eventually(self):
        """Simulate a real Groq parsed response: many reasoning chunks,
        then the final 'connected' in content. The test verifies that
        the user eventually sees 'connected' in the TextChunk stream
        (the connection-test logic strips <think> and combines text)."""
        body = (
            # Many reasoning chunks (simulating Qwen thinking)
            "".join(_sse_line(_reasoning_delta(f"thinking step {i}\n"))
                    for i in range(20))
            + _sse_line(_content_delta("connected"))
            + _sse_done()
        )
        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").respond(200, text=body)
            provider = OpenAICompatibleProvider(
                model="qwen/qwen3.6-27b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            chunks = asyncio.run(_collect(provider.stream_chat(
                [{"role": "user", "content": "Say exactly: connected"}],
                max_tokens=32,
            )))

        text = "".join(c.content for c in chunks if isinstance(c, TextChunk))
        assert "connected" in text
        # The connection test concatenates only TextChunks; reasoning
        # is separate. The result string contains the answer.
        assert text.strip() == "connected"


# ── Error surfacing (HTTP 400 must include actionable message) ──────────


class TestErrorSurfacing:
    def test_400_surfaces_server_message(self):
        from query_desk.llm.base import LLMProviderError

        body = json.dumps({
            "error": {
                "message": "`reasoning_effort` must be one of `none` or `default`",
                "type": "invalid_request_error",
            }
        })
        with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
            mock.post("/chat/completions").respond(400, text=body)
            provider = OpenAICompatibleProvider(
                model="qwen/qwen3.6-27b",
                api_key="gsk_test",
                base_url="https://api.groq.com/openai/v1",
            )
            with pytest.raises(LLMProviderError) as exc:
                asyncio.run(_collect(provider.stream_chat(
                    [{"role": "user", "content": "hi"}], max_tokens=32
                )))

        msg = str(exc.value)
        assert "400" in msg
        assert "reasoning_effort" in msg
        assert "none" in msg and "default" in msg


# ── Helpers ─────────────────────────────────────────────────────────────


async def _consume(gen):
    """Drain an async generator to completion. Errors propagate."""
    async for _ in gen:
        pass


async def _collect(gen):
    """Drain an async generator and return all chunks in a list."""
    out = []
    async for c in gen:
        out.append(c)
    return out
