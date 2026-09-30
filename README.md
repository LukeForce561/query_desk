# QueryDesk ◈

**Local-first, agentic BI harness.** Chat with your databases in natural language. Get answers as SQL, data frames, and smart charts.

```
pip install querydesk
querydesk
# → http://localhost:8501
```

## Features

- **Natural Language Analytics** — Ask questions about your data, get SQL + results + charts
- **Multi-Database** — SQLite & DuckDB built in; Postgres/MySQL via `pip install querydesk[all]`; any SQLAlchemy dialect (BigQuery, Snowflake, MSSQL, …) works if you install its driver
- **Local CSV/Parquet** — Load files instantly: `/load path/to/data.csv`
- **Smart Charts** — Auto-recommended Plotly visualizations (line, bar, scatter, pie, histogram); heatmap available from the manual chart-type picker
- **LLM Flexibility** — Ollama (local) or bring your own API key (OpenAI, Anthropic, Groq, Gemini)
- **100% Local-First** — App, data, credentials, and history stay on your machine (prompts sent to a cloud LLM go to that provider)
- **Chat Persistence** — Conversations survive restarts (DuckDB-backed)
- **Scheduled Jobs** — APScheduler-backed jobs panel (view / run / pause / delete); creating jobs is not yet wired into the UI

## Quick Start

```bash
# Install
pip install querydesk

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

## Commands

| Command | Description |
|---------|-------------|
| `/load <path>` | Load CSV/Parquet into DuckDB for analysis |
| `/sql <query>` | Run raw SQL against first connection |
| `/export` | Export last results as CSV |
| `/new` | New conversation |
| `/clear` | Clear current conversation |
| `/help` | Show all commands |

## Architecture

```
query_desk/
├── app.py                # Streamlit UI + prompt handler
├── db.py                 # DuckDB persistence (conversations, connections)
├── models.py             # Pydantic data models
├── llm/                  # LLM providers (Ollama, OpenAI, Anthropic)
├── tools/                # SQL executor, schema discovery, agent router
├── viz/                  # Chart recommendation engine (Plotly)
├── scheduler/            # APScheduler job manager
└── ui/                   # CSS, chat renderer, sidebar components
```

## Requirements

- Python 3.11+
- Ollama (optional — for local LLM inference)

## License

MIT — all runtime dependencies are MIT, Apache-2.0, BSD-3, or PSF. Zero AGPL/GPL/SSPL.
