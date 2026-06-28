from __future__ import annotations

from typing import Any


def ollama_stream_adapter(response: Any):
    for chunk in response:
        if "message" in chunk and "content" in chunk["message"]:
            yield chunk["message"]["content"]
