.PHONY: install install-dev install-pipx test test-fast lint format clean run run-dev

install:
	pip install -e ".[all]"

install-dev:
	pip install -e ".[all,dev]"

install-pipx:
	pipx install .

test:
	pytest --cov=query_desk --cov-report=term-missing

test-fast:
	pytest -x --tb=short

lint:
	ruff check .

format:
	ruff format .

clean:
	rm -rf .pytest_cache .ruff_cache .coverage coverage.xml
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

run:
	querydesk

run-dev:
	.venv/bin/python -m streamlit run query_desk/app.py --server.headless true --server.port 8501
