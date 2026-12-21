# QueryDesk UI Plan — React + FastAPI (Dec 21, 2026, Lucas direction)

Goal: replace Streamlit UI (fought framework: duplicate keys, form rules, reruns) with a fast React canvas workspace over the unchanged Python core. Serve a testable preview here for Lucas; same code runs on his local machine against local models later.

## Architecture
- Python core unchanged: SQL guard, schema discovery, AgentRouter, plugins, ConversationStore (god node, 167 edges — watch it).
- FastAPI wraps core (scaffold on feat/fastapi-react: /health, /connections, /schema, /query, /tools).
- React + Vite frontend: canvas workspace, schema drawer, floating command bar, result chart+table, saved queries, dashboards.
- Graphify graph before changes (2,976 nodes); Headroom compress large outputs.

## Provider / coding-plan support (any plan)
Presets, all OpenAI-compatible except Ollama native + Anthropic:
- ZAI (GLM coding plan): base_url preset, model picker, key in OS keyring
- MiniMax coding plan: base_url preset, model picker, key in keyring
- Custom OpenAI-compatible: any base_url + model + key (covers every other coding plan)
- Ollama local: host preset localhost:11434, model list from local server (Lucas local-model testing)
- Anthropic native (existing provider)
Keys never echoed by API, never committed; settings UI writes to keyring via backend.

## Slices
1. Provider settings API + presets (ZAI/MiniMax/custom/Ollama) + tests
2. React shell: layout, theme (navy #00325D/#0B1730, accent #E39156), schema drawer, command bar
3. Query flow: ask -> SQL shown -> guard verdict -> chart + table, streaming
4. Saved queries + dashboards; rebuild stubbed modules (query_builder, erd_diagram, command_palette, job_logs)
5. Plugin approval banner, audit log view, PII flags
6. Screenshots/GIF for README; retire Streamlit entry

## Testing loop
- Preview served here (space) with sample data + provider settings UI for Lucas to test UX
- Real backend runs locally: `uvicorn query_desk.api.main:app` + `npm run dev` in frontend/
- Lucas tests later on his machine with local models (Ollama) and his ZAI/MiniMax keys
