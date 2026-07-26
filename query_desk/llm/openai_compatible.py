from __future__ import annotations

import logging
from typing import AsyncGenerator

import httpx

from query_desk.llm.base import (
    LLMProvider,
    LLMProviderError,
    ReasoningChunk,
    StreamChunk,
    TextChunk,
    ToolCallChunk,
)
from query_desk.llm.reasoning_profiles import (
    build_reasoning_params,
    strip_think_blocks,
)

logger = logging.getLogger("query_desk.llm")


# Suffixes to strip from a user-provided base_url, longest first.
_STRIP_SUFFIXES = (
    "/chat/completions",
    "/v1/chat/completions",
    "/completions",
    "/v1/completions",
    "/chat",
    "/v1/chat",
)


def _normalize_base_url(url: str) -> str:
    """Normalize a user-provided OpenAI-compatible base URL.

    - Strip leading/trailing whitespace and trailing slashes.
    - Strip `/chat/completions` or `/completions` (or `/v1/...` variants)
      so the caller can pass either a host root or a full endpoint.
    - Preserve `/v1` (the API root).

    Examples:
        "https://api.openai.com/v1" -> "https://api.openai.com/v1"
        "https://api.groq.com/openai/v1/chat/completions"
            -> "https://api.groq.com/openai/v1"
        "https://api.openai.com/v1/" -> "https://api.openai.com/v1"
    """
    if not url:
        return ""
    url = url.strip().rstrip("/")
    for suffix in _STRIP_SUFFIXES:
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
            break
    return url


def _format_http_error(status: int, raw: str) -> str:
    """Extract a human-readable message from an HTTP error body.

    Tries to pull ``error.message`` (or ``error`` itself as a string) out of
    the JSON payload. Falls back to a truncated plain-text snippet when the
    body is not JSON.
    """
    try:
        import json as _json
        body = _json.loads(raw)
    except Exception:
        body = None
    msg = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
        elif isinstance(err, str):
            msg = err
        if not msg:
            msg = body.get("message") or body.get("detail")
    if msg:
        # Compact single line, 800 chars.
        clean = " ".join(str(msg).split())
        return f"HTTP {status} — {clean[:800]}"
    if not raw.strip():
        return f"HTTP {status}"
    return f"HTTP {status} — {raw.strip()[:300]}"


class OpenAICompatibleProvider(LLMProvider):
    def __init__(self, model: str, api_key: str, base_url: str = "https://api.openai.com/v1"):
        self.model = model
        self.api_key = api_key
        self.base_url = _normalize_base_url(base_url)

    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncGenerator[StreamChunk, None]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        safe_headers = {
            "Authorization": f"Bearer {self.api_key[:8]}..." if self.api_key else "N/A",
            "Content-Type": "application/json",
        }
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        # Add per-model reasoning params (Qwen, GPT-OSS, DeepSeek, ...).
        # Validates against each profile's accepted-effort set so we never
        # send an invalid value (which would trigger HTTP 400). Older Qwen
        # models like qwen/qwen3-32b receive NO reasoning params at all.
        body.update(build_reasoning_params(self.model))

        async with httpx.AsyncClient(timeout=60.0) as client:  # Increased timeout for Qwen
            try:
                base = _normalize_base_url(self.base_url)
                request_url = f"{base}/chat/completions"
                logger.info(
                    "POST %s  model=%s  tools=%s  msgs=%d",
                    request_url,
                    self.model,
                    len(tools) if tools else 0,
                    len(messages),
                )
                logger.debug("Headers: %s  Body keys: %s", safe_headers, list(body.keys()))
                async with client.stream("POST", request_url, json=body, headers=headers) as resp:
                    logger.info("Response: HTTP %d", resp.status_code)
                    if resp.status_code != 200:
                        error_text = (await resp.aread()).decode(errors="replace")
                        logger.error("LLM error: %s", error_text[:1000])
                        raise LLMProviderError(_format_http_error(resp.status_code, error_text))
                    import json

                    lines = 0
                    pending_tool_calls: dict[int, dict] = {}
                    async for line in resp.aiter_lines():
                        logger.debug("Received line: %s", line)
                        if line.startswith("data: "):
                            data = line[6:].strip()
                            if data == "[DONE]":
                                logger.debug("Received [DONE] signal")
                                break
                            try:
                                chunk = json.loads(data)
                                logger.debug("Parsed chunk: %s", chunk)
                                choices = chunk.get("choices", [])
                                if not choices:
                                    continue
                                choice = choices[0]
                                delta = choice.get("delta", {})

                                # Handle reasoning content. Groq emits it under
                                # ``delta.reasoning`` when reasoning_format=parsed;
                                # other providers may use ``delta.reasoning_content``.
                                # We yield it as a separate ReasoningChunk so the UI
                                # can render it independently of the final answer.
                                reasoning = (
                                    delta.get("reasoning")
                                    or delta.get("reasoning_content")
                                    or ""
                                )
                                if reasoning:
                                    yield ReasoningChunk(reasoning)

                                content = delta.get("content", "")
                                if content:
                                    # When reasoning_format=raw, models like
                                    # Qwen 3.6 wrap thinking in <think>...</think>
                                    # inside the content field. Strip those blocks
                                    # so the user only sees the final answer.
                                    cleaned = strip_think_blocks(content)
                                    if cleaned:
                                        yield TextChunk(cleaned)

                                tc_list = delta.get("tool_calls")
                                if tc_list:
                                    for tc in tc_list:
                                        idx = tc.get("index", 0)
                                        if idx not in pending_tool_calls:
                                            pending_tool_calls[idx] = {"name": "", "arguments": ""}
                                        fn = tc.get("function", {})
                                        if fn.get("name"):
                                            pending_tool_calls[idx]["name"] = fn["name"]
                                        if fn.get("arguments"):
                                            pending_tool_calls[idx]["arguments"] += fn["arguments"]
                            except json.JSONDecodeError as e:
                                logger.debug("JSON decode error on line: %s, error: %s", line, e)
                                continue
                            lines += 1
                    if pending_tool_calls:
                        for idx, tc in pending_tool_calls.items():
                            tc_id = f"call_openai_{idx}"
                            logger.info("Tool call: %s(%s)", tc["name"], tc["arguments"][:100])
                            yield ToolCallChunk(
                                id=tc_id, name=tc["name"], arguments=tc["arguments"]
                            )
                    logger.info(
                        "Stream complete: %d data lines, %d tool calls",
                        lines,
                        len(pending_tool_calls),
                    )
            except LLMProviderError:
                raise
            except Exception as e:
                logger.error("LLM request failed: %s", e, exc_info=True)
                raise LLMProviderError(f"LLM request failed: {e}") from e

    def list_models(self) -> list[str]:
        return [self.model]

    async def list_models_async(self) -> list[str]:
        """Fetch available models from the provider's GET /models endpoint.

        Falls back to ``[self.model]`` if the endpoint is unreachable, the
        key is invalid, or the response is malformed. Never raises — callers
        can use this in a UI selector without try/except.
        """
        import json as _json
        headers = {
            "Authorization": f"Bearer {self.api_key}" if self.api_key else "",
            "Accept": "application/json",
        }
        url = f"{_normalize_base_url(self.base_url)}/models"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code != 200:
                    return [self.model]
                body = _json.loads(resp.text)
        except Exception as e:
            logger.debug("list_models_async failed for %s: %s", url, e)
            return [self.model]
        ids = []
        if isinstance(body, dict):
            data = body.get("data") or body.get("models") or []
            if isinstance(data, list):
                for m in data:
                    if isinstance(m, dict) and "id" in m:
                        ids.append(m["id"])
                    elif isinstance(m, str):
                        ids.append(m)
        return ids or [self.model]


class AnthropicProvider(LLMProvider):
    def __init__(self, model: str, api_key: str):
        self.model = model
        self.api_key = api_key

    @staticmethod
    def _convert_tools(tools: list[dict] | None) -> list[dict] | None:
        """Convert OpenAI-style tool definitions to Anthropic's tool schema."""
        if not tools:
            return None
        out = []
        for t in tools:
            if t.get("type") == "function":
                fn = t.get("function", {})
                out.append(
                    {
                        "name": fn.get("name", ""),
                        "description": fn.get("description", ""),
                        "input_schema": fn.get("parameters", {"type": "object"}),
                    }
                )
            else:
                out.append(t)
        return out

    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncGenerator[StreamChunk, None]:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        system_msg = None
        filtered_messages = []
        for m in messages:
            if m.get("role") == "system":
                system_msg = m["content"]
            else:
                # Anthropic does not accept tool_result messages with "tool_call_id";
                # it expects "content" to contain the result. We send the raw content.
                if m.get("role") == "tool":
                    filtered_messages.append(
                        {
                            "role": "user",
                            "content": f"<tool_result>\n{m.get('content', '')}\n</tool_result>",
                        }
                    )
                else:
                    filtered_messages.append(m)

        body = {
            "model": self.model,
            "messages": filtered_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if system_msg:
            body["system"] = system_msg
        anthropic_tools = self._convert_tools(tools)
        if anthropic_tools:
            body["tools"] = anthropic_tools

        async with httpx.AsyncClient(timeout=120.0) as client:
            try:
                async with client.stream(
                    "POST", "https://api.anthropic.com/v1/messages", json=body, headers=headers
                ) as resp:
                    if resp.status_code != 200:
                        error_text = (await resp.aread()).decode(errors="replace")
                        raise LLMProviderError(_format_http_error(resp.status_code, error_text))
                    import json

                    # Track content blocks by index
                    blocks: dict[int, dict] = {}
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        data = line[6:].strip()
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        etype = event.get("type")
                        if etype == "content_block_start":
                            idx = event.get("index", 0)
                            block = event.get("content_block", {})
                            blocks[idx] = {
                                "type": block.get("type", "text"),
                                "id": block.get("id", ""),
                                "name": block.get("name", ""),
                                "input": "",
                            }
                        elif etype == "content_block_delta":
                            idx = event.get("index", 0)
                            delta = event.get("delta", {})
                            if idx not in blocks:
                                continue
                            if delta.get("type") == "text_delta":
                                text = delta.get("text", "")
                                if text:
                                    yield TextChunk(text)
                            elif delta.get("type") == "input_json_delta":
                                blocks[idx]["input"] += delta.get("partial_json", "")
                        elif etype == "content_block_stop":
                            idx = event.get("index", 0)
                            block = blocks.get(idx)
                            if block and block.get("type") == "tool_use":
                                yield ToolCallChunk(
                                    id=block.get("id") or f"call_claude_{idx}",
                                    name=block.get("name", ""),
                                    arguments=block.get("input", "{}"),
                                )
            except LLMProviderError:
                raise
            except Exception as e:
                raise LLMProviderError(f"Anthropic request failed: {e}") from e

    def list_models(self) -> list[str]:
        return [self.model]
