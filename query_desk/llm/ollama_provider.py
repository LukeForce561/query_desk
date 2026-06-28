from __future__ import annotations

from typing import AsyncGenerator

import ollama

from query_desk.llm.base import LLMProvider


class OllamaProvider(LLMProvider):
    def __init__(self, model: str = "llama3.2", base_url: str | None = None):
        self.model = model
        self._client = ollama.Client(host=base_url) if base_url else ollama.Client()

    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncGenerator[str, None]:
        from query_desk.llm.stream_adapters import ollama_stream_adapter
        options = {"temperature": temperature, "num_predict": max_tokens}
        try:
            kwargs = dict(model=self.model, messages=messages, stream=True, options=options)
            if tools:
                kwargs["tools"] = tools
            response = self._client.chat(**kwargs)
            for chunk in response:
                content = chunk.get("message", {}).get("content", "")
                if content:
                    yield content
        except Exception as e:
            yield f"Error: {e}"

    def list_models(self) -> list[str]:
        try:
            resp = self._client.list()
            return [m.model for m in getattr(resp, "models", [])]
        except Exception:
            return []
