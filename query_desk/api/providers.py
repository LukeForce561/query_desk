"""Provider / coding-plan settings API (UI slice 1).

Saved models live in the same ConversationStore the Streamlit app uses, so a
model saved here shows up there and vice versa. API keys go through
query_desk.utils.secrets (OS keyring, DuckDB fallback only when no keyring is
available — existing store behavior) and are NEVER echoed in responses:
clients only ever see ``has_api_key``.

Presets (base URLs verified against official docs, Dec 21 2026):
- ZAI GLM Coding Plan, OpenAI Chat Completions protocol:
  https://api.z.ai/api/coding/paas/v4  (docs.z.ai/devpack/tool/others)
  Note: plan keys only work on the coding endpoint, not /api/paas/v4, and
  Z.AI restricts plan use to officially supported tools — check eligibility.
- MiniMax (M Plan subscription key or pay-as-you-go), OpenAI-compatible:
  https://api.minimax.io/v1  (platform.minimax.io/docs/m-plan/other-tools)
- Custom OpenAI-compatible: any base_url (covers every other coding plan).
- Ollama local: http://localhost:11434, models listed from /api/tags.
- Anthropic native: https://api.anthropic.com/v1
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from query_desk.db import ConversationStore
from query_desk.models import LLMModel

router = APIRouter(prefix="/providers", tags=["providers"])

PRESETS: list[dict[str, Any]] = [
    {
        "id": "zai",
        "name": "ZAI — GLM Coding Plan",
        "provider_type": "openai_compatible",
        "base_url": "https://api.z.ai/api/coding/paas/v4",
        "default_model": "glm-5.3",
        "suggested_models": ["glm-5.3", "glm-5.3-flash", "glm-4.7"],
        "requires_api_key": True,
        "key_label": "Z.AI Coding Plan API key",
        "notes": "Coding-plan keys only work on this coding endpoint. "
        "Z.AI restricts plan use to officially supported tools — check eligibility.",
        "docs_url": "https://docs.z.ai/devpack/tool/others",
    },
    {
        "id": "minimax",
        "name": "MiniMax — M Plan",
        "provider_type": "openai_compatible",
        "base_url": "https://api.minimax.io/v1",
        "default_model": "MiniMax-M4",
        "suggested_models": ["MiniMax-M4", "MiniMax-M4-Highspeed"],
        "requires_api_key": True,
        "key_label": "MiniMax M Plan subscription key (or pay-as-you-go key)",
        "notes": "OpenAI-compatible endpoint. Anthropic-compatible alternative: "
        "https://api.minimax.io/anthropic",
        "docs_url": "https://platform.minimax.io/docs/m-plan/other-tools",
    },
    {
        "id": "custom",
        "name": "Custom OpenAI-compatible",
        "provider_type": "openai_compatible",
        "base_url": "",
        "default_model": "",
        "suggested_models": [],
        "requires_api_key": False,
        "key_label": "API key (if your plan requires one)",
        "notes": "Any OpenAI-compatible coding plan or gateway: paste its base URL, "
        "model id, and key.",
        "docs_url": None,
    },
    {
        "id": "ollama",
        "name": "Ollama — local models",
        "provider_type": "ollama",
        "base_url": "http://localhost:11434",
        "default_model": "llama3.2",
        "suggested_models": [],
        "requires_api_key": False,
        "key_label": None,
        "notes": "Runs on your machine. Model list is read live from the local "
        "Ollama server when it is up.",
        "docs_url": "https://ollama.com",
    },
    {
        "id": "anthropic",
        "name": "Anthropic",
        "provider_type": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-5",
        "suggested_models": ["claude-sonnet-4-5", "claude-opus-4-5", "claude-haiku-4-5"],
        "requires_api_key": True,
        "key_label": "Anthropic API key",
        "notes": "Native Anthropic Messages provider.",
        "docs_url": "https://docs.anthropic.com",
    },
]

_PRESET_BY_ID = {p["id"]: p for p in PRESETS}

_store: ConversationStore | None = None


def get_store() -> ConversationStore:
    """Lazy singleton; QUERYDESK_DB_PATH overrides the store location."""
    global _store
    if _store is None:
        _store = ConversationStore(os.environ.get("QUERYDESK_DB_PATH") or None)
    return _store


class SavedModelIn(BaseModel):
    name: str = Field(min_length=1)
    preset_id: str | None = None
    provider_type: str | None = None
    base_url: str | None = None
    model: str = ""
    api_key: str | None = None  # write-only; never returned
    temperature: float = 0.3
    max_tokens: int = 4096
    is_active: bool = False


class SavedModelUpdate(BaseModel):
    name: str | None = None
    provider_type: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None  # omit to keep existing key
    clear_api_key: bool = False
    temperature: float | None = None
    max_tokens: int | None = None


def _serialize(m: LLMModel) -> dict[str, Any]:
    return {
        "id": m.id,
        "name": m.name,
        "provider_type": m.provider_type,
        "base_url": m.base_url,
        "model": m.model,
        "has_api_key": bool(m.api_key),
        "temperature": m.temperature,
        "max_tokens": m.max_tokens,
        "is_active": m.is_active,
    }


def _validate_base_url(base_url: str | None, *, required: bool) -> str | None:
    if not base_url:
        if required:
            raise HTTPException(status_code=422, detail="base_url is required for this preset")
        return base_url
    parsed = urlparse(base_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=422, detail=f"invalid base_url: {base_url}")
    return base_url.strip().rstrip("/")


@router.get("/presets")
def list_presets() -> dict[str, Any]:
    return {"presets": PRESETS}


@router.get("/models")
def list_saved_models(store: ConversationStore = Depends(get_store)) -> dict[str, Any]:
    return {"models": [_serialize(m) for m in store.list_llm_models()]}


@router.post("/models", status_code=201)
def create_saved_model(
    body: SavedModelIn, store: ConversationStore = Depends(get_store)
) -> dict[str, Any]:
    preset = _PRESET_BY_ID.get(body.preset_id) if body.preset_id else None
    if body.preset_id and preset is None:
        raise HTTPException(status_code=422, detail=f"unknown preset: {body.preset_id}")
    provider_type = body.provider_type or (preset or {}).get("provider_type") or "openai_compatible"
    base_url = body.base_url if body.base_url is not None else (preset or {}).get("base_url")
    model = body.model or (preset or {}).get("default_model", "")
    if not model:
        raise HTTPException(status_code=422, detail="model is required")
    base_url = _validate_base_url(
        base_url, required=provider_type != "anthropic"
    )
    saved = LLMModel(
        name=body.name.strip(),
        provider_type=provider_type,
        api_key=body.api_key or None,
        base_url=base_url,
        model=model,
        temperature=body.temperature,
        max_tokens=body.max_tokens,
        is_active=False,
    )
    store.add_llm_model(saved)
    # add_llm_model upserts by name; re-read so the response carries the stored id.
    stored = next((m for m in store.list_llm_models() if m.name == saved.name), saved)
    if body.is_active:
        store.set_active_llm_model(stored.id)
        stored = store.get_llm_model(stored.id) or stored
    return {"model": _serialize(stored)}


@router.get("/models/{model_id}")
def get_saved_model(
    model_id: str, store: ConversationStore = Depends(get_store)
) -> dict[str, Any]:
    m = store.get_llm_model(model_id)
    if m is None:
        raise HTTPException(status_code=404, detail=f"unknown model: {model_id}")
    return {"model": _serialize(m)}


@router.put("/models/{model_id}")
def update_saved_model(
    model_id: str,
    body: SavedModelUpdate,
    store: ConversationStore = Depends(get_store),
) -> dict[str, Any]:
    existing = store.get_llm_model(model_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"unknown model: {model_id}")
    if body.clear_api_key:
        api_key = None
        from query_desk.utils.secrets import delete_credential

        delete_credential(model_id)
    elif body.api_key:
        api_key = body.api_key
    else:
        api_key = existing.api_key  # preserve; update_llm_model would wipe fallback
    updated = LLMModel(
        id=existing.id,
        name=(body.name or existing.name).strip(),
        provider_type=body.provider_type or existing.provider_type,
        api_key=api_key,
        base_url=_validate_base_url(
            body.base_url if body.base_url is not None else existing.base_url,
            required=False,
        ),
        model=body.model if body.model is not None else existing.model,
        temperature=body.temperature if body.temperature is not None else existing.temperature,
        max_tokens=body.max_tokens if body.max_tokens is not None else existing.max_tokens,
        is_active=existing.is_active,
        created_at=existing.created_at,
    )
    store.update_llm_model(updated)
    stored = store.get_llm_model(model_id) or updated
    if body.clear_api_key:
        stored.api_key = None
    return {"model": _serialize(stored)}


@router.delete("/models/{model_id}")
def delete_saved_model(
    model_id: str, store: ConversationStore = Depends(get_store)
) -> dict[str, Any]:
    if store.get_llm_model(model_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown model: {model_id}")
    store.delete_llm_model(model_id)  # also deletes the keyring entry
    return {"deleted": model_id}


@router.post("/models/{model_id}/activate")
def activate_saved_model(
    model_id: str, store: ConversationStore = Depends(get_store)
) -> dict[str, Any]:
    if store.get_llm_model(model_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown model: {model_id}")
    store.set_active_llm_model(model_id)
    return {"model": _serialize(store.get_llm_model(model_id))}


@router.get("/ollama/models")
def list_ollama_models(base_url: str = "http://localhost:11434") -> dict[str, Any]:
    """List local Ollama models; tolerant of the server being offline."""
    host = _validate_base_url(base_url, required=True) or "http://localhost:11434"
    if host.endswith("/v1"):
        host = host[: -len("/v1")]
    try:
        # trust_env=False: a local Ollama must never route through HTTP(S)_PROXY.
        with httpx.Client(trust_env=False, timeout=2.0) as client:
            resp = client.get(f"{host}/api/tags")
        resp.raise_for_status()
        models = [m.get("name") for m in resp.json().get("models", []) if m.get("name")]
        return {"online": True, "base_url": host, "models": models}
    except Exception as e:  # offline is a normal state, not an API error
        return {"online": False, "base_url": host, "models": [], "error": str(e)[:200]}
