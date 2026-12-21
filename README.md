# QueryDesk ◈

**Local-first, agentic BI harness.** Chat with your databases in natural language. Get answers as SQL, data frames, smart charts, saved queries, scheduled jobs, and plugins.

```bash
git clone https://github.com/LukeForce561/query_desk.git
cd query_desk
pip install -e .
querydesk
# → http://localhost:8501
```

![QueryDesk architecture: Streamlit canvas UI today, agent router and tools, layered fail-closed SQL guard, schema discovery, DuckDB and SQLAlchemy multi-database execution, Ollama and OpenAI-compatible LLM providers, supervised plugins, audit log, PII detection, rate limits, and OS keyring; roadmap React frontend and FastAPI backend replace the Streamlit UI only](docs/architecture.svg)

## Features

### Core
- **Natural Language Analytics** — Ask questions about your data, get SQL + results + charts
- **Multi-Database** — Postgres, MySQL, SQLite, DuckDB, BigQuery, Snowflake, MSSQL
- **Local CSV/Parquet** — Load files instantly: `/load path/to/data.csv`
- **LLM Flexibility** — Ollama (local) or bring your own API key (OpenAI, Anthropic, Groq, Gemini, DeepSeek, OpenRouter, Together)
- **100% Local-First** — All data, credentials, and history stay on this machine

### BI
- **Chart Editor** — Pick chart type, X/Y/color columns, aggregation, title, and labels. No more guesswork from the LLM.
- **Dashboards** — Pin charts to a dedicated dashboard view, then revisit them any time.
- **Saved Queries** — Library of reusable SQL with tags; run them in one click.
- **Result Comparison** — Pick two saved queries and see row-count, column, and numeric-delta diffs.
- **Multi-format Export** — Download results as CSV, Parquet, Excel, JSON, or Markdown; save plots as PNG/SVG/PDF via Plotly's modebar.
- **Conversation Export** — Full JSON export of any conversation (messages + results + charts).

### Organization
- **Folders + Tags** — Organize conversations; filter the sidebar by folder or tag.
- **Pinning** — Pin important conversations to the top.
- **Search** — Filter conversations by title or tag.

### Safety
- **Layered SQL defense** — `sqlparse` multi-statement rejection + allow-list + READ ONLY transactions + DDL/DML blocklist + no write-fallback.
- **Per-connection limits** — Max rows, max seconds, hard ceiling of 50,000 rows.
- **Rate limiting** — Sliding-window rate limits per connection (120 RPM) and globally for LLMs (60 RPM).
- **Audit log** — Every SQL statement (agent, editor, jobs) is recorded with connection, source, row count, duration, and success.
- **PII detection** — Column-name regex flags email/phone/SSN/credit-card/geo/etc. with word-boundary matching.
- **Cost estimation** — Approximate per-response cost for OpenAI and Anthropic models.

### Scheduling
- **SQL Jobs** — Schedule recurring SQL queries with cron expressions.
- **REST Jobs** — Schedule GET requests to external APIs.
- **Retries** — Failed jobs retry automatically with exponential backoff (60s, 300s, 900s).
- **Run history** — See last N runs per job with success/failure and previews.

### Security
- **Keyring API keys** — API keys are stored in the OS keychain (Keychain on macOS, Credential Manager on Windows, Secret Service on Linux). Falls back to the DuckDB store if keyring is unavailable.
- **100% local** — No telemetry, no external services (except the LLM endpoint you configure).

### Extensibility
- **Plugins** — Add custom tools without forking the codebase. Built-ins include:
  - `rest_api` — call any HTTP endpoint
  - `python_transform` — run Python on the last result
  - `notify` — send to webhooks/Slack (with PII masking)
  - `render_viz` — render custom Plotly charts
  - `salesforce`, `hubspot`, `stripe`, `zendesk`, `kaggle_dataset` — platform connectors
- **User plugins** — Drop `.py` files in `~/.querydesk/plugins/`. See `PLUGINS.md`.

### UX
- **Command palette** — Quick-access sidebar panel for common actions.
- **Settings backup** — Export/import your connections and models as JSON.
- **Responsive + dark theme** — Inter font, slate palette, subtle accents, mobile tweaks.
- **Cancel button** — Stop streaming mid-generation.

## Quick Start

```bash
# Install from source (not yet published to PyPI)
git clone https://github.com/LukeForce561/query_desk.git
cd query_desk
pip install -e .

# Launch
querydesk
```

Open http://localhost:8501. Pick a model in the sidebar (Ollama or API key), add a database connection, and start asking questions.

### Analyze a Local File

```bash
# In the chat, type:
/load path/to/sales.csv

# Then ask:
"Show me total sales by month"
"What's the average order value?"
"Create a chart of daily revenue"
```

### Try the Built-in Sample Data

Click **📦 Load All Samples** on the empty state to load 3 deterministic datasets (sales orders, customers, web events).

## Commands

| Command | Description |
|---------|-------------|
| `/load <path>` | Load CSV/Parquet into the local DuckDB engine |
| `/sql <query>` | Run raw SQL against the first connection |
| `/sql <conn>: <query>` | Run SQL against a specific connection |
| `/export` | Export last results (multi-format: CSV/Parquet/Excel/JSON/Markdown) |
| `/new` | New conversation |
| `/clear` | Clear current conversation |
| `/help` | Show all commands |

## Architecture

```
query_desk/
├── app.py                    # Streamlit entry point (main UI, prompt handler)
├── db.py                     # ConversationStore (DuckDB persistence)
├── models.py                 # Pydantic data models
├── llm/                      # LLM providers (Ollama, OpenAI-compatible, Anthropic)
│   ├── base.py               # Abstract LLMProvider + StreamChunk types
│   ├── ollama_provider.py
│   └── openai_compatible.py  # OpenAI + Anthropic + any OpenAI-compatible endpoint
├── tools/                    # SQL executor, schema discovery, agent router
│   ├── agent_router.py       # Tool dispatch (run_sql, generate_chart, list_tables, summarize, + plugins)
│   ├── comparison.py         # DataFrame diff for saved-query comparison
│   ├── context.py            # Schema compression + message window management
│   ├── limits.py             # Rate limiter + query cost caps
│   ├── safety.py             # READ ONLY session enforcement
│   ├── sql_guard.py          # Layered fail-closed read-only SQL validation
│   ├── schema_discovery.py
│   ├── sql_executor.py       # SQLAlchemy engines + auto-LIMIT + cancellation
│   └── connection_manager.py
├── platforms/                # Salesforce/HubSpot/Stripe/Zendesk connectors + federation
├── plugins/                  # Plugin system
│   ├── __init__.py           # PluginRegistry, discovery
│   └── builtins/             # rest_api, python_transform, notify, render_viz
├── viz/                      # Chart editor (column pickers, aggregation) + heuristic recommender
├── scheduler/                # APScheduler (SQL + REST jobs, retries, run history)
├── ui/                       # Dark theme CSS, chat renderer, sidebar, button taxonomy
├── utils/                    # OS keyring secrets + cost estimation
├── data/                     # PII detection + follow-up suggestions + sample data
└── __main__.py               # CLI entry point
```

## Configuration

QueryDesk stores its state in `~/.querydesk/`:

```
~/.querydesk/
├── store.duckdb          # Conversations, messages, connections, models, jobs, audit log
├── local_cache.duckdb    # User-loaded CSV/Parquet data (the "_local" engine)
├── plugins/              # Drop custom plugins here
└── results/              # Parquet files of last query results (per-conversation)
```

### Environment Variables

- `HOME` — Standard. Determines `~/.querydesk/` location.

## Safety

QueryDesk is local-first and security-focused:

- **No network calls except to your LLM endpoint.** Connections to databases stay on your machine.
- **No telemetry.** No analytics, no crash reporting, no remote configuration.
- **API keys in OS keychain.** When supported, keys are stored in the platform-native secure store. They fall back to the local DuckDB store only if keyring is unavailable.
- **Read-only SQL by default.** All agent and editor SQL goes through layered fail-closed validation (comment/literal masking, multi-statement rejection, write-keyword scan, verb allow-list: `SELECT`, `WITH`, `VALUES`, `SHOW`, `DESCRIBE`, `EXPLAIN`). DDL/DML is blocked. Connections are pinned to READ ONLY where the dialect supports it.
- **Query audit log.** Every SQL execution is recorded.
- **License audit:** all runtime dependencies are MIT, Apache-2.0, BSD-3, or PSF. Zero AGPL/GPL/SSPL.

## Development

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run tests
pytest

# Run with coverage
pytest --cov=query_desk

# Lint
ruff check .
ruff format .
```

See `CONTRIBUTING.md` for the full contribution guide.

## Plugins

QueryDesk ships with built-in plugins (rest_api, python_transform, notify, render_viz, plus Salesforce/HubSpot/Stripe/Zendesk/Kaggle connectors) and supports custom plugins. See `PLUGINS.md` for the plugin API and how to write your first plugin.

## License

MIT — see `LICENSE`.

## Roadmap

The Streamlit UI is being replaced with a React frontend + FastAPI backend.
The Python core — DuckDB store, SQL guard, schema discovery, agent router,
plugins, and the test suite — carries over unchanged; Streamlit was the
constraint (canvas-style interactions, duplicate-key/form-rule friction),
not the architecture. The FastAPI/React scaffold lives on the
`feat/fastapi-react` branch.
