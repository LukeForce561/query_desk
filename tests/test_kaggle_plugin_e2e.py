"""Layer-B end-to-end tests for the Kaggle dataset plugin.

These tests exercise the **full download → extract → load → materialize →
context mutation** chain using:

    - real CSV/JSONL/Parquet file IO in a temp dir
    - a stubbed `KaggleApi` (no network) that copies the fake dataset
      into the plugin's temp dir
    - a real DuckDB-backed `_local` engine on a temp database
    - the dependency-injection seam (`context.extra["sql_executor"]`)
      added in the refactor

The `kaggle` package itself is stubbed via sys.modules injection —
`_check_kaggle_installed` returns True and `KaggleApi` is replaced with
a callable that returns our `_StubApi`.
"""

from __future__ import annotations

import importlib
import shutil
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from query_desk.plugins import PluginContext
from query_desk.plugins.builtins import kaggle_dataset


# ── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture
def fake_dataset_dir(tmp_path):
    """A fake 'dataset' with two loadable files and one ignorable README."""
    src = tmp_path / "fake_dataset"
    src.mkdir()
    (src / "users.csv").write_text("id,name,email\n1,Alice,a@x.com\n2,Bob,b@x.com")
    (src / "events.jsonl").write_text(
        '{"id":1,"action":"click"}\n{"id":2,"action":"view"}\n{"id":3,"action":"click"}\n'
    )
    (src / "README.md").write_text("# Hello\nNot loadable.")
    return src


@pytest.fixture
def stub_kaggle_api(fake_dataset_dir, monkeypatch):
    """Replace the (missing) `kaggle` package with an in-memory stub.

    Saves and restores `sys.modules` entries manually so multiple tests
    can run without cross-contamination. Without this manual save/restore,
    pytest's `monkeypatch.delitem` registers finalizers that DEL THE ENTRIES
    during the fixture lifecycle — the `from kaggle...` import then fails.
    """

    class _StubApi:
        def __init__(self):
            self.calls = []

        def authenticate(self):
            self.calls.append(("authenticate",))

        def dataset_download_files(self, slug, path, unzip):
            self.calls.append(("download", slug, path, unzip))
            shutil.copytree(fake_dataset_dir, path, dirs_exist_ok=True)

    api = _StubApi()

    # Build the stub package hierarchy
    pkg_kaggle = types.ModuleType("kaggle")
    pkg_kaggle.__path__ = []
    pkg_kaggle_api = types.ModuleType("kaggle.api")
    pkg_kaggle_api.__path__ = []
    pkg_kaggle_api_kaggle = types.ModuleType("kaggle.api.kaggle_api")
    pkg_kaggle_api_kaggle.KaggleApi = lambda: api

    # Snapshot originals so we can restore after the test
    saved = {
        "kaggle": sys.modules.get("kaggle"),
        "kaggle.api": sys.modules.get("kaggle.api"),
        "kaggle.api.kaggle_api": sys.modules.get("kaggle.api.kaggle_api"),
    }
    sys.modules["kaggle"] = pkg_kaggle
    sys.modules["kaggle.api"] = pkg_kaggle_api
    sys.modules["kaggle.api.kaggle_api"] = pkg_kaggle_api_kaggle
    importlib.invalidate_caches()

    # Bypass env-dependent checks
    monkeypatch.setattr(kaggle_dataset, "_check_kaggle_installed", lambda: True)
    monkeypatch.setattr(kaggle_dataset, "_check_credentials", lambda: True)

    yield api

    # Restore originals
    for key, original in saved.items():
        if original is None:
            sys.modules.pop(key, None)
        else:
            sys.modules[key] = original
    importlib.invalidate_caches()


@pytest.fixture
def local_executor(tmp_path):
    """SQLExecutor with a real `_local` DuckDB engine backed by a temp file."""
    from query_desk.tools.sql_executor import SQLExecutor

    db = tmp_path / "local.duckdb"
    exe = SQLExecutor()
    exe.register_engine("_local", f"duckdb:///{db}", dialect="duckdb")
    yield exe
    try:
        exe._engines["_local"].dispose()
    except Exception:
        pass


@pytest.fixture
def refresh_calls():
    """A MagicMock callable used as the schema refresher."""
    return MagicMock()


def _ctx(local_executor, refresh_calls=None):
    """Build a PluginContext that the kaggle plugin can use without streamlit."""
    extra = {"sql_executor": local_executor}
    if refresh_calls is not None:
        extra["refresh_local_schema"] = refresh_calls
    return PluginContext(
        last_df=None,
        last_sql=None,
        conversation_id="c",
        store=None,
        extra=extra,
    )


# ── Layer-B: end-to-end download + load ─────────────────────────────────


class TestKaggleE2E:
    def test_loads_csv_and_jsonl_to_duckdb(self, stub_kaggle_api, local_executor):
        """The full chain: stub KaggleApi → unzip files → load to DuckDB.

        Verifies 2 loadable files were registered (README is skipped) and
        that the SQLExecutor's _local engine can actually query the data.
        """
        ctx = _ctx(local_executor)
        result = kaggle_dataset.execute(
            {"dataset_slug": "owner/demo", "table_name": "demo"},
            ctx,
        )
        assert result["success"] is True, result
        assert result["dataset"] == "owner/demo"
        assert result["total_tables"] == 2  # users.csv + events.jsonl
        assert result["total_rows"] == 5   # 2 users + 3 events

        engine = local_executor._engines["_local"]
        users = pd.read_sql('SELECT name FROM "demo_users" ORDER BY name', engine)
        assert users["name"].tolist() == ["Alice", "Bob"]
        n_events = pd.read_sql(
            'SELECT COUNT(*) AS n FROM "demo_events"', engine
        ).iloc[0]["n"]
        assert int(n_events) == 3

        # context.last_df was set to the first loaded table
        assert ctx.last_df is not None
        assert ctx.last_df.shape[0] == 2

        # Last SQL is recorded for the follow-up chips
        assert ctx.last_sql == "SELECT * FROM demo_users"

    def test_auto_table_prefix_from_slug(self, stub_kaggle_api, local_executor):
        """When `table_name` is omitted, derive prefix from the slug tail."""
        ctx = _ctx(local_executor)
        result = kaggle_dataset.execute(
            {"dataset_slug": "ruchi798/taylor-swift-all-lyrics"}, ctx
        )
        assert result["success"] is True
        # slug tail is "taylor-swift-all-lyrics" → "taylor_swift_all_lyrics"
        for table in result["tables"]:
            assert table["table"].startswith("taylor_swift_all_lyrics_"), table

    def test_pii_columns_detected_on_first_table(
        self, stub_kaggle_api, local_executor
    ):
        """`email` column should be flagged as PII in the response."""
        ctx = _ctx(local_executor)
        result = kaggle_dataset.execute(
            {"dataset_slug": "owner/demo", "table_name": "demo"},
            ctx,
        )
        assert result["success"] is True
        # The first loaded table is users.csv, which has 'email'
        assert "email" in [c.lower() for c in result["pii_columns"]]

    def test_calls_refresh_after_load(
        self, stub_kaggle_api, local_executor, refresh_calls
    ):
        """The schema refresher should be invoked exactly once after loading."""
        ctx = _ctx(local_executor, refresh_calls=refresh_calls)
        kaggle_dataset.execute(
            {"dataset_slug": "owner/demo", "table_name": "demo"},
            ctx,
        )
        refresh_calls.assert_called_once()

    def test_no_refresh_when_opted_out(
        self, stub_kaggle_api, local_executor, refresh_calls
    ):
        """`refresh_local_schema=False` should skip the call."""
        ctx = PluginContext(
            last_df=None,
            last_sql=None,
            conversation_id="c",
            store=None,
            extra={
                "sql_executor": local_executor,
                "refresh_local_schema": False,
            },
        )
        kaggle_dataset.execute(
            {"dataset_slug": "owner/demo", "table_name": "demo"},
            ctx,
        )
        refresh_calls.assert_not_called()

    def test_stub_api_was_called(self, stub_kaggle_api, local_executor):
        """Ensure the stub's authenticate + download were invoked."""
        ctx = _ctx(local_executor)
        kaggle_dataset.execute(
            {"dataset_slug": "owner/demo", "table_name": "demo"},
            ctx,
        )
        actions = [c[0] for c in stub_kaggle_api.calls]
        assert "authenticate" in actions
        assert any(c[0] == "download" and c[1] == "owner/demo" for c in stub_kaggle_api.calls)


class TestKaggleFailurePaths:
    def test_kaggle_api_raises(self, stub_kaggle_api, local_executor):
        """If KaggleApi fails, return a structured error — don't crash."""
        stub_kaggle_api.dataset_download_files = MagicMock(
            side_effect=RuntimeError("network down")
        )

        ctx = _ctx(local_executor)
        result = kaggle_dataset.execute(
            {"dataset_slug": "owner/demo"}, ctx
        )
        assert result["success"] is False
        assert "Kaggle download failed" in result["error"]
        assert "network down" in result["error"]

    def test_no_loadable_files(
        self, stub_kaggle_api, local_executor, tmp_path
    ):
        """If the dataset contains only README.md, return a clear error."""
        empty_dir = tmp_path / "empty_dataset"
        empty_dir.mkdir()
        (empty_dir / "README.md").write_text("# empty")

        stub_kaggle_api.dataset_download_files = MagicMock(
            side_effect=lambda slug, path, unzip: shutil.copytree(
                empty_dir, path, dirs_exist_ok=True
            )
        )

        ctx = _ctx(local_executor)
        result = kaggle_dataset.execute(
            {"dataset_slug": "owner/empty"}, ctx
        )
        assert result["success"] is False
        assert "No CSV/Parquet" in result["error"]

    def test_no_sql_executor_in_context(self, monkeypatch):
        """Without a sql_executor, return a clean structured error."""
        monkeypatch.setattr(kaggle_dataset, "_check_kaggle_installed", lambda: True)
        monkeypatch.setattr(kaggle_dataset, "_check_credentials", lambda: True)

        ctx = PluginContext(
            last_df=None,
            last_sql=None,
            conversation_id="c",
            store=None,
            extra={},
        )
        result = kaggle_dataset.execute({"dataset_slug": "owner/demo"}, ctx)
        assert result["success"] is False
        assert "SQL executor" in result["error"]


# ── Direct file-loader unit tests ───────────────────────────────────────


class TestLoadFileToDuckdb:
    """The pure-Python loader is the hot path; test it directly with real
    files and a real DuckDB engine."""

    def test_loads_csv(self, tmp_path, local_executor):
        path = tmp_path / "a.csv"
        path.write_text("x,y\n1,2\n3,4\n5,6\n")
        engine = local_executor._engines["_local"]
        rows = kaggle_dataset._load_file_to_duckdb(path, "a_csv", engine)
        assert rows == 3
        result = pd.read_sql("SELECT * FROM a_csv", engine)
        assert list(result.columns) == ["x", "y"]

    def test_loads_parquet(self, tmp_path, local_executor):
        df = pd.DataFrame({"p": [10, 20, 30]})
        path = tmp_path / "p.parquet"
        df.to_parquet(path)
        engine = local_executor._engines["_local"]
        rows = kaggle_dataset._load_file_to_duckdb(path, "p_table", engine)
        assert rows == 3
        result = pd.read_sql("SELECT SUM(p) AS s FROM p_table", engine)
        assert int(result["s"].iloc[0]) == 60

    def test_loads_jsonl(self, tmp_path, local_executor):
        path = tmp_path / "e.jsonl"
        path.write_text('{"a":1}\n{"a":2}\n{"a":3}\n')
        engine = local_executor._engines["_local"]
        rows = kaggle_dataset._load_file_to_duckdb(path, "e_table", engine)
        assert rows == 3

    def test_loads_tsv(self, tmp_path, local_executor):
        path = tmp_path / "t.tsv"
        path.write_text("a\tb\n1\t2\n3\t4\n")
        engine = local_executor._engines["_local"]
        rows = kaggle_dataset._load_file_to_duckdb(path, "t_table", engine)
        assert rows == 2

    def test_unsupported_extension_returns_zero(self, tmp_path, local_executor):
        path = tmp_path / "doc.txt"
        path.write_text("not loadable")
        engine = local_executor._engines["_local"]
        rows = kaggle_dataset._load_file_to_duckdb(path, "doc", engine)
        assert rows == 0

    def test_replace_existing_table(self, tmp_path, local_executor):
        """A second load with the same table_name should not double rows."""
        path1 = tmp_path / "first.csv"
        path1.write_text("k,v\n1,a\n2,b\n")
        path2 = tmp_path / "second.csv"
        path2.write_text("k,v\n3,c\n")
        engine = local_executor._engines["_local"]

        kaggle_dataset._load_file_to_duckdb(path1, "t", engine)
        kaggle_dataset._load_file_to_duckdb(path2, "t", engine)  # if_exists="replace"
        result = pd.read_sql("SELECT * FROM t", engine)
        assert len(result) == 1
        assert int(result.iloc[0]["k"]) == 3
