from __future__ import annotations

import json
import logging
from typing import AsyncGenerator

import ollama

from query_desk.llm.base import LLMProvider, LLMProviderError, StreamChunk, TextChunk, ToolCallChunk
from query_desk.llm.tool_support import NATIVE, TEXT, tool_support_for

logger = logging.getLogger("query_desk.llm")


class OllamaProvider(LLMProvider):
    def __init__(self, model: str = "llama3.2", base_url: str | None = None):
        self.model = model
        self._client = ollama.Client(host=base_url) if base_url else ollama.Client()

    def _fix_messages(self, messages: list[dict]) -> list[dict]:
        """Ollama SDK expects function.arguments as dict, not JSON string."""
        fixed = []
        for m in messages:
            if m.get("tool_calls"):
                m = dict(m)
                m["tool_calls"] = [
                    {
                        **tc,
                        "function": {
                            **tc["function"],
                            "arguments": json.loads(tc["function"]["arguments"])
                            if isinstance(tc["function"].get("arguments"), str)
                            else tc["function"]["arguments"],
                        },
                    }
                    for tc in m["tool_calls"]
                ]
            fixed.append(m)
        return fixed

    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncGenerator[StreamChunk, None]:
        options = {"temperature": temperature, "num_predict": max_tokens}
        try:
            fixed_msgs = self._fix_messages(messages)
            kwargs = dict(model=self.model, messages=fixed_msgs, stream=True, options=options)
            # Skip tools when the model is flagged for text-tag fallback; some
            # Ollama models 400 on the OpenAI-shaped tool payload.
            support = tool_support_for(self.model)
            tools_for_request = tools if support == NATIVE and tools else None
            if tools and support == TEXT:
                logger.info(
                    "Ollama: model %s flagged for text-tag fallback; skipping tools",
                    self.model,
                )
            if tools_for_request:
                kwargs["tools"] = tools_for_request
            logger.info(
                "Ollama chat  model=%s  tools=%d  msgs=%d",
                self.model,
                len(tools_for_request) if tools_for_request else 0,
                len(messages),
            )
            response = self._client.chat(**kwargs)
            collected_tool_calls: list[ToolCallChunk] = []
            content_buffer = ""
            for chunk in response:
                content = chunk.get("message", {}).get("content", "")
                if content:
                    content_buffer += content
                    yield TextChunk(content)
                tc_list = chunk.get("message", {}).get("tool_calls")
                if tc_list:
                    for tc in tc_list:
                        fn = tc.get("function", {})
                        name = fn.get("name", "")
                        args = json.dumps(fn.get("arguments", {}))
                        # De-duplicate repeated tool calls from the stream
                        if not any(
                            c.name == name and c.arguments == args for c in collected_tool_calls
                        ):
                            tc_id = f"call_ollama_{len(collected_tool_calls)}"
                            collected_tool_calls.append(
                                ToolCallChunk(id=tc_id, name=name, arguments=args)
                            )
                            logger.info("Tool call: %s(%s)", name, args[:100])
            # Yield complete tool calls only after the stream finishes so callers
            # see a fully-formed tool call, not streaming fragments.
            for tc in collected_tool_calls:
                yield tc
        except Exception as e:
            logger.error("Ollama request failed: %s", e, exc_info=True)
            raise LLMProviderError(f"Ollama request failed: {e}") from e

    def list_models(self) -> list[str]:
        try:
            resp = self._client.list()
            return [m.model for m in getattr(resp, "models", [])]
        except Exception:
            return []
