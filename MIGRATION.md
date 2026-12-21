# Streamlit → React + FastAPI Migration

## Why
Streamlit is the constraint, not the architecture: canvas-style
interactions (full-width workspace, schema drawer, floating command bar)
fight its rerun model — duplicate element keys, form rules, deprecation
churn. The Python core is the asset and carries over unchanged.

## What stays (Python core, untouched)
- `tools/sql_guard.py` — layered fail-closed read-only validation
- `tools/sql_executor.py` — capped, cancellable execution
- `tools/schema_discovery.py` — thread-safe introspection
- `tools/agent_router.py`, `plugins/`, `platforms/`, `db.py`, `llm/`
- The full test suite (1,024 tests at merge)

## Scaffold (this branch)
- `query_desk/api/main.py` — FastAPI wrapping the core:
  `GET /health`, `POST|GET /connections`, `GET /connections/{name}/schema`,
  `POST /query` (guard + executor, 50-row preview / full row_count),
  `GET /tools`. Localhost CORS for Vite dev only.
- `frontend/` — React + Vite shell proving the wiring (health,
  connections, guarded query with preview caption).
- `tests/test_api_scaffold.py` — endpoint tests against SQLite.

## UI slices 1+2 (Dec 21, 2026)
- `query_desk/api/providers.py` — provider/coding-plan settings:
  `GET /providers/presets` (ZAI GLM Coding Plan, MiniMax M Plan, custom
  OpenAI-compatible, Ollama local, Anthropic), saved-model CRUD
  (`GET|POST /providers/models`, `GET|PUT|DELETE /providers/models/{id}`,
  `POST /providers/models/{id}/activate`), and
  `GET /providers/ollama/models` (offline-tolerant local model list).
  Saved models share the Streamlit app's ConversationStore; keys go to the
  OS keyring via `utils/secrets.py` and are never echoed (`has_api_key` only).
- `frontend/` — polished canvas shell: navy theme, schema drawer (sample
  schema), floating command bar, sample chart+table result, provider
  settings panel with preset picker. Renders sample data with no backend;
  settings save through the API when uvicorn is running.
- `tests/test_api_providers.py` — preset/CRUD/key-never-echoed tests.

Run:
```bash
pip install -e ".[api]"
uvicorn query_desk.api.main:app --host 127.0.0.1 --port 8000
cd frontend && npm install && npm run dev   # http://127.0.0.1:5173
```

## Next steps
1. Conversation/message endpoints over `ConversationStore` + LLM streaming (SSE).
2. Port canvas workspace: schema drawer, command bar, dashboards, chart editor.
3. Rebuild the never-committed views properly in React: visual query
   builder, ERD diagram, command palette modal, job log inspector
   (Streamlit stubs mark their places).
4. Plugin approval flow + audit log UI.
5. Retire Streamlit entry point once parity is reached; keep `querydesk`
   CLI launching API + built frontend.
