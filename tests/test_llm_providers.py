"""LLM provider integration tests using respx to mock HTTP.

Covers:
- OpenAICompatibleProvider (streaming text, streaming tool calls, HTTP errors,
  URL normalization in flight, timeout wrap).
- AnthropicProvider (streaming text, system-message extraction, tool-result
  wrapping, content_block event flow).
- OllamaProvider (sync adapter, message-fix for stringified args, dedup).
- Base LLMProviderError contract.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from query_desk.llm.base import LLMProviderError, TextChunk, ToolCallChunk
from query_desk.llm.ollama_provider import OllamaProvider
from query_desk.llm.openai_compatible import (
    AnthropicProvider,
    OpenAICompatibleProvider,
)

# ---------------------------------------------------------------------------
# OpenAICompatibleProvider
# ---------------------------------------------------------------------------


def _sse_line(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def _sse_done() -> str:
    return "data: [DONE]\n\n"


def _openai_text_chunk(content: str, finish_reason: str | None = None) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "choices": [
            {
                "index": 0,
                "delta": {"content": content},
                "finish_reason": finish_reason,
            }
        ],
    }


def _openai_tool_chunk(name: str = "", args: str = "", idx: int = 0) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [{"index": idx, "function": {"name": name, "arguments": args}}]
                },
            }
        ],
    }


@pytest.mark.asyncio
async def test_openai_stream_text_only():
    body = (
        _sse_line(_openai_text_chunk("Hello "))
        + _sse_line(_openai_text_chunk("world"))
        + _sse_done()
    )

    with respx.mock(base_url="https://api.openai.com/v1") as mock:
        mock.post("/chat/completions").respond(200, text=body)
        provider = OpenAICompatibleProvider(
            model="gpt-4o",
            api_key="sk-test1234567890",
            base_url="https://api.openai.com/v1",
        )
        chunks = []
        async for c in provider.stream_chat([{"role": "user", "content": "hi"}]):
            chunks.append(c)

    assert all(isinstance(c, TextChunk) for c in chunks)
    assert "".join(c.content for c in chunks) == "Hello world"


@pytest.mark.asyncio
async def test_openai_stream_tool_calls_accumulate():
    body = (
        _sse_line(_openai_tool_chunk(name="run_sql", args='{"a"', idx=0))
        + _sse_line(_openai_tool_chunk(args=": 1}", idx=0))
        + _sse_line(_openai_text_chunk(" done"))
        + _sse_done()
    )

    with respx.mock(base_url="https://api.example.com/v1") as mock:
        mock.post("/chat/completions").respond(200, text=body)
        provider = OpenAICompatibleProvider(
            model="x",
            api_key="k",
            base_url="https://api.example.com/v1",
        )
        chunks = []
        async for c in provider.stream_chat([{"role": "user", "content": "q"}]):
            chunks.append(c)

    tool_chunks = [c for c in chunks if isinstance(c, ToolCallChunk)]
    text_chunks = [c for c in chunks if isinstance(c, TextChunk)]
    assert len(tool_chunks) == 1
    assert tool_chunks[0].name == "run_sql"
    assert json.loads(tool_chunks[0].arguments) == {"a": 1}
    assert "".join(c.content for c in text_chunks) == " done"


@pytest.mark.asyncio
async def test_openai_http_error_raises_provider_error():
    with respx.mock(base_url="https://api.openai.com/v1") as mock:
        mock.post("/chat/completions").respond(401, text="Unauthorized")
        provider = OpenAICompatibleProvider(
            model="gpt-4o",
            api_key="bad",
            base_url="https://api.openai.com/v1",
        )
        with pytest.raises(LLMProviderError) as exc_info:
            async for _ in provider.stream_chat([{"role": "user", "content": "x"}]):
                pass
    assert "401" in str(exc_info.value)


@pytest.mark.asyncio
async def test_openai_model_not_found_surfaces_clean_message():
    """When the provider returns a structured error like Groq's
    `model_not_found`, the user should see a clean message — not raw JSON."""
    err_body = json.dumps({
        "error": {
            "message": (
                'model "qwen/qwen3.6-27b" not found, try one of: '
                "qwen/qwen3-32b, llama-3.1-8b-instant"
            ),
            "type": "invalid_request_error",
            "code": "model_not_found",
        }
    })
    with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
        mock.post("/chat/completions").respond(400, text=err_body)
        provider = OpenAICompatibleProvider(
            model="qwen/qwen3.6-27b",
            api_key="gsk-x",
            base_url="https://api.groq.com/openai/v1",
        )
        with pytest.raises(LLMProviderError) as exc_info:
            async for _ in provider.stream_chat([{"role": "user", "content": "hi"}]):
                pass
    msg = str(exc_info.value)
    # Should include the human-readable provider message
    assert "not found" in msg
    # Should mention an alternative the server offered
    assert "qwen3-32b" in msg or "llama-3.1-8b-instant" in msg
    # Should NOT contain raw JSON braces (cleaner UX)
    assert '"error"' not in msg


@pytest.mark.asyncio
async def test_openai_list_models_async_calls_endpoint():
    """`list_models_async()` should call GET /models and parse the ids."""
    body = json.dumps({
        "object": "list",
        "data": [
            {"id": "llama-3.1-8b-instant"},
            {"id": "qwen/qwen3-32b"},
            {"id": "meta-llama/llama-guard-4-12b"},
        ],
    })
    with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
        mock.get("/models").respond(200, text=body)
        provider = OpenAICompatibleProvider(
            model="qwen/qwen3-32b",
            api_key="gsk-x",
            base_url="https://api.groq.com/openai/v1",
        )
        models = await provider.list_models_async()
    assert models == ["llama-3.1-8b-instant", "qwen/qwen3-32b", "meta-llama/llama-guard-4-12b"]


@pytest.mark.asyncio
async def test_openai_list_models_async_falls_back_on_error():
    """If the /models endpoint errors, fall back to [self.model] — don't raise."""
    with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
        mock.get("/models").respond(503, text="Service Unavailable")
        provider = OpenAICompatibleProvider(
            model="qwen/qwen3-32b",
            api_key="gsk-x",
            base_url="https://api.groq.com/openai/v1",
        )
        models = await provider.list_models_async()
    assert models == ["qwen/qwen3-32b"]


@pytest.mark.asyncio
async def test_openai_list_models_async_unreachable():
    """Unreachable host → fall back to [self.model], no exception."""
    provider = OpenAICompatibleProvider(
        model="x",
        api_key="k",
        base_url="http://127.0.0.1:1",  # nothing listens here
    )
    models = await provider.list_models_async()
    assert models == ["x"]


def test_anthropic_error_surfaces_clean_message():
    """Anthropic errors should also be readable."""
    from query_desk.llm.openai_compatible import AnthropicProvider

    with respx.mock() as mock:
        mock.post("https://api.anthropic.com/v1/messages").respond(
            400,
            json={
                "type": "error",
                "error": {"type": "invalid_request_error", "message": 'model: "foo" not found'},
            },
        )
        p = AnthropicProvider(model="foo", api_key="sk-test")

        async def run():
            try:
                async for _ in p.stream_chat([{"role": "user", "content": "x"}]):
                    pass
            except LLMProviderError as e:
                return str(e)

        msg = asyncio.run(run())
        assert "not found" in msg
        assert '"error"' not in msg


@pytest.mark.asyncio
async def test_openai_double_strip_url_is_safe_in_flight():
    """If the user pastes a full endpoint, the live request still hits /chat/completions."""
    body = _sse_line(_openai_text_chunk("ok")) + _sse_done()
    captured_urls: list[str] = []

    def _side_effect(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return httpx.Response(200, text=body)

    with respx.mock(base_url="https://api.groq.com/openai/v1") as mock:
        mock.post("/chat/completions").mock(side_effect=_side_effect)
        # User pastes full endpoint; constructor normalizes once, runtime normalizes again.
        provider = OpenAICompatibleProvider(
            model="llama",
            api_key="k",
            base_url="https://api.groq.com/openai/v1/chat/completions",
        )
        async for _ in provider.stream_chat([{"role": "user", "content": "x"}]):
            pass

    assert captured_urls, "expected request"
    assert captured_urls[0].endswith("/chat/completions"), (
        f"URL was not properly normalized; got {captured_urls[0]}"
    )
    # Must not double-append
    assert captured_urls[0].count("/chat/completions") == 1


@pytest.mark.asyncio
async def test_openai_malformed_sse_line_skipped():
    body = "data: not-json\n\n" + _sse_line(_openai_text_chunk("ok")) + _sse_done()
    with respx.mock(base_url="https://api.openai.com/v1") as mock:
        mock.post("/chat/completions").respond(200, text=body)
        provider = OpenAICompatibleProvider(
            model="x",
            api_key="k",
            base_url="https://api.openai.com/v1",
        )
        chunks = []
        async for c in provider.stream_chat([{"role": "user", "content": "q"}]):
            chunks.append(c)
    assert "".join(c.content for c in chunks) == "ok"


# ---------------------------------------------------------------------------
# AnthropicProvider
# ---------------------------------------------------------------------------


def _anthropic_event(etype: str, **kw) -> dict:
    base = {"type": etype}
    base.update(kw)
    return base


@pytest.mark.asyncio
async def test_anthropic_stream_text_only():
    body = (
        _sse_line(
            _anthropic_event(
                "content_block_start",
                index=0,
                content_block={"type": "text", "text": ""},
            )
        )
        + _sse_line(
            _anthropic_event(
                "content_block_delta",
                index=0,
                delta={"type": "text_delta", "text": "Hello "},
            )
        )
        + _sse_line(
            _anthropic_event(
                "content_block_delta",
                index=0,
                delta={"type": "text_delta", "text": "Claude"},
            )
        )
        + _sse_line(_anthropic_event("content_block_stop", index=0))
    )

    with respx.mock() as mock:
        mock.post("https://api.anthropic.com/v1/messages").respond(200, text=body)
        provider = AnthropicProvider(model="claude-3-5-sonnet", api_key="sk-test")
        chunks = []
        async for c in provider.stream_chat([{"role": "user", "content": "hi"}]):
            chunks.append(c)

    assert "".join(c.content for c in chunks) == "Hello Claude"


@pytest.mark.asyncio
async def test_anthropic_system_message_extracted():
    body = _sse_line(
        _anthropic_event(
            "content_block_delta",
            index=0,
            delta={"type": "text_delta", "text": "ok"},
        )
    )
    captured: list[httpx.Request] = []

    def _side_effect(req: httpx.Request) -> httpx.Response:
        captured.append(req)
        return httpx.Response(200, text=body)

    with respx.mock() as mock:
        mock.post("https://api.anthropic.com/v1/messages").mock(side_effect=_side_effect)
        provider = AnthropicProvider(model="claude-3-5-sonnet", api_key="sk-test")
        async for _ in provider.stream_chat(
            [
                {"role": "system", "content": "you are helpful"},
                {"role": "user", "content": "hi"},
            ]
        ):
            pass

    assert captured, "expected request"
    sent = json.loads(captured[0].content)
    assert sent["system"] == "you are helpful"
    assert all(m["role"] != "system" for m in sent["messages"])


@pytest.mark.asyncio
async def test_anthropic_tool_messages_wrapped():
    body = _sse_line(
        _anthropic_event(
            "content_block_delta",
            index=0,
            delta={"type": "text_delta", "text": "ok"},
        )
    )
    captured: list[httpx.Request] = []

    def _side_effect(req: httpx.Request) -> httpx.Response:
        captured.append(req)
        return httpx.Response(200, text=body)

    with respx.mock() as mock:
        mock.post("https://api.anthropic.com/v1/messages").mock(side_effect=_side_effect)
        provider = AnthropicProvider(model="claude-3-5-sonnet", api_key="sk-test")
        async for _ in provider.stream_chat(
            [
                {"role": "user", "content": "run sql"},
                {
                    "role": "tool",
                    "content": '{"columns":["a"],"rows":[[1]]}',
                    "tool_call_id": "abc",
                },
            ]
        ):
            pass

    sent = json.loads(captured[0].content)
    tool_msgs = [
        m for m in sent["messages"] if m["role"] == "user" and "<tool_result>" in m["content"]
    ]
    assert len(tool_msgs) == 1
    assert "<tool_result>" in tool_msgs[0]["content"]


@pytest.mark.asyncio
async def test_anthropic_tool_use_block_emits_tool_call():
    body = (
        _sse_line(
            _anthropic_event(
                "content_block_start",
                index=0,
                content_block={"type": "tool_use", "id": "toolu_1", "name": "run_sql", "input": {}},
            )
        )
        + _sse_line(
            _anthropic_event(
                "content_block_delta",
                index=0,
                delta={"type": "input_json_delta", "partial_json": '{"sql":"SELECT 1"}'},
            )
        )
        + _sse_line(_anthropic_event("content_block_stop", index=0))
    )

    with respx.mock() as mock:
        mock.post("https://api.anthropic.com/v1/messages").respond(200, text=body)
        provider = AnthropicProvider(model="claude-3-5-sonnet", api_key="sk-test")
        chunks = []
        async for c in provider.stream_chat([{"role": "user", "content": "q"}]):
            chunks.append(c)

    tool_chunks = [c for c in chunks if isinstance(c, ToolCallChunk)]
    assert len(tool_chunks) == 1
    assert tool_chunks[0].id == "toolu_1"
    assert tool_chunks[0].name == "run_sql"
    assert json.loads(tool_chunks[0].arguments) == {"sql": "SELECT 1"}


@pytest.mark.asyncio
async def test_anthropic_http_error_raises_provider_error():
    with respx.mock() as mock:
        mock.post("https://api.anthropic.com/v1/messages").respond(529, text="overloaded")
        provider = AnthropicProvider(model="claude-3-5-sonnet", api_key="sk-test")
        with pytest.raises(LLMProviderError) as exc_info:
            async for _ in provider.stream_chat([{"role": "user", "content": "x"}]):
                pass
    assert "529" in str(exc_info.value)


# ---------------------------------------------------------------------------
# OllamaProvider
# ---------------------------------------------------------------------------


def test_ollama_fix_messages_translates_stringified_args():
    provider = OllamaProvider(model="llama3.2")
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "x",
                    "type": "function",
                    "function": {
                        "name": "run_sql",
                        "arguments": '{"sql":"SELECT 1"}',  # string
                    },
                }
            ],
        },
        {"role": "user", "content": "hi"},
    ]
    fixed = provider._fix_messages(messages)
    assert fixed[0]["tool_calls"][0]["function"]["arguments"] == {"sql": "SELECT 1"}
    assert fixed[1]["role"] == "user"  # untouched


def test_ollama_fix_messages_passes_through_dict_args():
    provider = OllamaProvider(model="llama3.2")
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "x",
                    "type": "function",
                    "function": {"name": "f", "arguments": {"already": "dict"}},
                }
            ],
        }
    ]
    fixed = provider._fix_messages(messages)
    assert fixed[0]["tool_calls"][0]["function"]["arguments"] == {"already": "dict"}


def test_ollama_list_models_returns_empty_on_error():
    """Ollama not running → list_models returns [] without raising."""
    provider = OllamaProvider(model="llama3.2", base_url="http://localhost:1")  # unreachable
    # Should not raise
    assert provider.list_models() == []


def _drive_stream_chat(provider, messages, tools):
    """Run async stream_chat once, capturing kwargs passed to _client.chat."""
    import asyncio
    from unittest.mock import patch

    captured = {}

    class _FakeChunk:
        def get(self, key, default=None):
            return {"content": "ok", "tool_calls": []}.get(key, default)

    class _FakeResponse:
        def __iter__(self):
            yield _FakeChunk()

    def _fake_chat(**kwargs):
        captured.update(kwargs)
        return _FakeResponse()

    with patch.object(provider._client, "chat", side_effect=_fake_chat):
        async def _run():
            async for _ in provider.stream_chat(messages=messages, tools=tools):
                pass
        asyncio.run(_run())
    return captured


def test_ollama_skips_tools_for_qwen3_6():
    provider = OllamaProvider(model="qwen3.6:latest")
    tools = [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}]
    captured = _drive_stream_chat(
        provider, [{"role": "user", "content": "hi"}], tools
    )
    assert "tools" not in captured, (
        f"qwen3.6 must not receive tools; captured: {sorted(captured.keys())}"
    )


def test_ollama_skips_tools_for_qwen3_coder():
    provider = OllamaProvider(model="qwen3-coder:30b")
    tools = [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}]
    captured = _drive_stream_chat(
        provider, [{"role": "user", "content": "hi"}], tools
    )
    assert "tools" not in captured, (
        f"qwen3-coder must not receive tools; captured: {sorted(captured.keys())}"
    )


def test_ollama_sends_tools_for_default_native_model():
    provider = OllamaProvider(model="llama3.2:latest")
    tools = [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}]
    captured = _drive_stream_chat(
        provider, [{"role": "user", "content": "hi"}], tools
    )
    assert captured.get("tools") is tools, (
        "unspecified (native-capable) models must receive tools as-is"
    )
