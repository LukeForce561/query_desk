# Contributing to QueryDesk

Thank you for your interest in contributing! QueryDesk is local-first and developer-friendly — most contributions are small, focused, and easy to review.

## Development Setup

```bash
# Clone and install with dev dependencies
git clone https://github.com/your-org/querydesk.git
cd querydesk
pip install -e ".[dev]"
```

## Project Structure

See `AGENTS.md` for a full architecture map. Quick orientation:

- `query_desk/app.py` — main Streamlit entry point
- `query_desk/db.py` — persistence layer (DuckDB)
- `query_desk/llm/` — LLM provider abstraction
- `query_desk/tools/` — agent tools (SQL executor, safety, limits)
- `query_desk/plugins/` — plugin system
- `query_desk/ui/` — Streamlit UI (chat, sidebar, styles, buttons)
- `tests/` — pytest test suite

## Running Tests

```bash
# Run all tests
pytest

# Run with coverage
pytest --cov=query_desk

# Run a specific test file
pytest tests/test_safety.py

# Run tests matching a pattern
pytest -k "test_pii"
```

## Lint and Format

```bash
# Check style
ruff check .

# Auto-format
ruff format .

# Check imports
ruff check --select I .
```

## Where to Document Your Change

- **Bugfix or small change**: append to `DECISIONS.md` with a short note (one paragraph + bullet list of what/why).
- **New feature**: add a dedicated section in `DECISIONS.md` with the rationale, alternatives considered, and any trade-offs.
- **User-facing change**: update `README.md` in the relevant Features section.
- **Plugin API change**: update `PLUGINS.md`.
- **Internal architecture change**: update `AGENTS.md`.

## How to Add a Phase

When working on a new phase of work:

1. Create a section in `DECISIONS.md` with `## Phase N — <name> (IN PROGRESS)` until done.
2. At the end, update to `(COMPLETED)` and add a "Status" entry at the bottom.
3. Include in each phase: what was changed, why, and any course corrections.

## Adding a Plugin

Built-in plugins live in `query_desk/plugins/builtins/`. To add one:

1. Create `query_desk/plugins/builtins/my_plugin.py`.
2. Define `NAME`, `DESCRIPTION`, `PARAMETERS_SCHEMA`, and `execute(params, context)`.
3. Add a test in `tests/test_plugins.py`.
4. Update `PLUGINS.md` with an example.

## Tests Are Required

All new features must include tests. Aim for:

- **Pure function tests** (no Streamlit, no DB) for utilities and validators.
- **Stateful tests** (with temp DB) for store changes.
- **Integration tests** (with mocked HTTP) for LLM providers and plugins.

The test suite currently runs in under 2 seconds — keep it fast.

## Pull Request Checklist

- [ ] Tests pass (`pytest`)
- [ ] Lint clean (`ruff check .`)
- [ ] New/changed code has tests
- [ ] `DECISIONS.md` updated for non-trivial changes
- [ ] `README.md` updated for user-facing changes

## Code Style

- Python 3.11+
- Use type hints
- Prefer descriptive names over comments
- Docstrings for public functions
- Keep functions small and focused
- Tests use `pytest` (no `unittest` classes)

## Questions?

Open an issue or start a discussion. We're friendly and happy to help.
