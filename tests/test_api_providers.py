"""Provider settings API tests (UI slice 1).

Keys must never appear in any response body. The store is a temp DuckDB;
keyring is faked in-memory so tests never touch the real OS keyring.
"""

import pytest
from fastapi.testclient import TestClient

import query_desk.db as db_module
from query_desk.api.main import app
from query_desk.api.providers import get_store
from query_desk.db import ConversationStore

SECRET = "sk-test-never-echo-this-key"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    vault: dict[str, str] = {}
    monkeypatch.setattr(db_module, "set_credential", lambda k, v: vault.__setitem__(k, v) or True if v else True)
    monkeypatch.setattr(db_module, "get_credential", lambda k: vault.get(k))
    monkeypatch.setattr(db_module, "delete_credential", lambda k: vault.pop(k, None) or True)
    store = ConversationStore(str(tmp_path / "store.duckdb"))
    app.dependency_overrides[get_store] = lambda: store
    yield TestClient(app), vault
    app.dependency_overrides.pop(get_store, None)


def test_presets_cover_all_plans(client):
    c, _ = client
    presets = {p["id"]: p for p in c.get("/providers/presets").json()["presets"]}
    assert presets["zai"]["base_url"] == "https://api.z.ai/api/coding/paas/v4"
    assert presets["minimax"]["base_url"] == "https://api.minimax.io/v1"
    assert presets["custom"]["base_url"] == ""
    assert presets["ollama"]["base_url"] == "http://localhost:11434"
    assert presets["anthropic"]["provider_type"] == "anthropic"


def test_create_from_preset_never_echoes_key(client):
    c, vault = client
    resp = c.post(
        "/providers/models",
        json={"name": "My GLM plan", "preset_id": "zai", "api_key": SECRET},
    )
    assert resp.status_code == 201
    assert SECRET not in resp.text
    model = resp.json()["model"]
    assert model["base_url"] == "https://api.z.ai/api/coding/paas/v4"
    assert model["model"] == "glm-5.3"
    assert model["has_api_key"] is True
    assert SECRET in vault.values()  # stored via keyring wrapper
    listed = c.get("/providers/models")
    assert SECRET not in listed.text
    assert listed.json()["models"][0]["has_api_key"] is True


def test_custom_preset_requires_base_url_and_model(client):
    c, _ = client
    resp = c.post("/providers/models", json={"name": "x", "preset_id": "custom"})
    assert resp.status_code == 422
    resp = c.post(
        "/providers/models",
        json={
            "name": "Any plan",
            "preset_id": "custom",
            "base_url": "https://example.com/v1/",
            "model": "some-model",
            "api_key": SECRET,
        },
    )
    assert resp.status_code == 201
    assert resp.json()["model"]["base_url"] == "https://example.com/v1"
    assert SECRET not in resp.text


def test_invalid_base_url_and_unknown_preset_rejected(client):
    c, _ = client
    assert c.post(
        "/providers/models",
        json={"name": "x", "preset_id": "nope"},
    ).status_code == 422
    assert c.post(
        "/providers/models",
        json={"name": "x", "preset_id": "custom", "base_url": "not-a-url", "model": "m"},
    ).status_code == 422


def test_update_preserves_key_and_clear_removes_it(client):
    c, vault = client
    mid = c.post(
        "/providers/models",
        json={"name": "MiniMax", "preset_id": "minimax", "api_key": SECRET},
    ).json()["model"]["id"]
    resp = c.put(f"/providers/models/{mid}", json={"model": "MiniMax-M4-Highspeed"})
    assert resp.status_code == 200
    assert resp.json()["model"]["model"] == "MiniMax-M4-Highspeed"
    assert resp.json()["model"]["has_api_key"] is True
    assert SECRET not in resp.text
    resp = c.put(f"/providers/models/{mid}", json={"clear_api_key": True})
    assert resp.json()["model"]["has_api_key"] is False


def test_activate_and_delete(client):
    c, vault = client
    mid = c.post(
        "/providers/models", json={"name": "Local", "preset_id": "ollama"}
    ).json()["model"]["id"]
    resp = c.post(f"/providers/models/{mid}/activate")
    assert resp.json()["model"]["is_active"] is True
    assert c.delete(f"/providers/models/{mid}").status_code == 200
    assert c.get(f"/providers/models/{mid}").status_code == 404
    assert c.delete(f"/providers/models/{mid}").status_code == 404


def test_ollama_models_offline_is_tolerant(client, monkeypatch):
    c, _ = client
    resp = c.get("/providers/ollama/models", params={"base_url": "http://127.0.0.1:9"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["online"] is False
    assert body["models"] == []
