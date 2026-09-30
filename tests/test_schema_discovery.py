"""Schema discovery correctness: thread-safety of the parallel path, honest
row counts, engine ownership, and per-table error shape.

Hermetic: local DuckDB/SQLite files in tmp_path — no network, no external DB.
The parallel path requires len(tables) > 4, so fixtures create >= 6 tables.
"""
from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

import query_desk.tools.schema_discovery as sd
from query_desk.tools.schema_discovery import (
    _count_table,
    _quick_row_count,
    discover_schema,
)

N_TABLES = 8  # > 4 -> triggers ThreadPoolExecutor when parallel=True
KNOWN_ROWS = 42


@pytest.fixture()
def duckdb_engine(tmp_path):
    """DuckDB file with t0..t7; t0 holds KNOWN_ROWS rows, the rest 5."""
    engine = create_engine(f"duckdb:///{tmp_path / 'schema.duckdb'}")
    with engine.connect() as conn:
        for i in range(N_TABLES):
            conn.execute(text(f"CREATE TABLE t{i}(id INTEGER, v VARCHAR)"))
            conn.execute(
                text(
                    f"INSERT INTO t{i} SELECT range, 'v' FROM range({KNOWN_ROWS if i == 0 else 5})"
                )
            )
        conn.commit()
    yield engine
    engine.dispose()


@pytest.fixture()
def sqlite_engine(tmp_path):
    """SQLite file with t0..t5 (6 tables -> parallel path), 3 rows each."""
    engine = create_engine(f"sqlite:///{tmp_path / 'schema.db'}")
    with engine.connect() as conn:
        for i in range(6):
            conn.execute(text(f"CREATE TABLE t{i}(id INTEGER, v VARCHAR)"))
            conn.execute(text(f"INSERT INTO t{i} VALUES (1, 'a'), (2, 'b'), (3, 'c')"))
        conn.commit()
    yield engine
    engine.dispose()


@pytest.fixture()
def dispose_spy(monkeypatch):
    """Record every Engine.dispose() call made during a test."""
    calls: list[Engine] = []
    orig = Engine.dispose

    def spy(self, *args, **kwargs):
        calls.append(self)
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(Engine, "dispose", spy)
    return calls


def _assert_clean(result, expected_tables):
    """Common invariants: full table set, sorted output, columns present,
    no per-table error entries."""
    names = [s.get("table") for s in result]
    assert names == sorted(expected_tables), names
    assert all("error" not in s for s in result), result
    for s in result:
        assert [c["name"] for c in s["columns"]] == ["id", "v"], s
        assert all(c["type"] for c in s["columns"]), s
        assert s["row_count"] > 0, s


# ---------------------------------------------------------------------------
# 1. Thread-safety: parallel path (8 tables) must not corrupt results
# ---------------------------------------------------------------------------


def test_parallel_discovery_stable_across_repeats(duckdb_engine, monkeypatch):
    """5 repeats on 8 tables — the OLD shared-Connection code failed 5/5 runs
    here with 'tuple index out of range' / empty column lists."""
    executor_calls = []
    real_executor = sd.ThreadPoolExecutor

    def spy_executor(*args, **kwargs):
        executor_calls.append(kwargs.get("max_workers", args[0] if args else None))
        return real_executor(*args, **kwargs)

    monkeypatch.setattr(sd, "ThreadPoolExecutor", spy_executor)

    expected = [f"t{i}" for i in range(N_TABLES)]
    for _ in range(5):
        result = discover_schema("", "duckdb", engine=duckdb_engine, parallel=True)
        _assert_clean(result, expected)

    # Ablation: len(tables)=8 > 4 -> the ThreadPoolExecutor branch ran, with
    # min(8, 8) = 8 workers, on every one of the 5 repeats.
    assert executor_calls == [8] * 5, executor_calls


def test_parallel_path_uses_multiple_threads(duckdb_engine, monkeypatch):
    """Prove tables are actually introspected concurrently (not one thread
    draining the queue serially): record worker thread ids inside the
    per-table row-count call and widen the window with a small sleep."""
    seen: set[int] = set()
    lock = threading.Lock()
    real_quick = sd._quick_row_count

    def spy_quick(conn, dialect, table):
        with lock:
            seen.add(threading.get_ident())
        time.sleep(0.01)
        return real_quick(conn, dialect, table)

    monkeypatch.setattr(sd, "_quick_row_count", spy_quick)

    result = discover_schema("", "duckdb", engine=duckdb_engine, parallel=True)
    _assert_clean(result, [f"t{i}" for i in range(N_TABLES)])
    assert len(seen) >= 2, f"expected >=2 worker threads, saw {len(seen)}"


def test_non_parallel_path_matches(sqlite_engine):
    """parallel=False keeps single-threaded behavior with identical output."""
    expected = [f"t{i}" for i in range(6)]
    result = discover_schema("", "sqlite", engine=sqlite_engine, parallel=False)
    _assert_clean(result, expected)


# ---------------------------------------------------------------------------
# 2. Row-count correctness (duckdb estimate branch + exact COUNT fallback)
# ---------------------------------------------------------------------------


def test_duckdb_row_count_positive_for_known_table(duckdb_engine):
    """t0 has a known row count; discovery must report a sane positive count
    (the old duckdb branch always returned None -> forced COUNT(*) or 0)."""
    result = discover_schema("", "duckdb", engine=duckdb_engine)
    by_name = {s["table"]: s for s in result}
    assert by_name["t0"]["row_count"] > 0
    assert by_name["t5"]["row_count"] > 0


def test_quick_row_count_duckdb_returns_estimate(tmp_path):
    """duckdb branch returns the duckdb_tables().estimated_size row estimate
    (old code hit `if row: return None / return None` — always None)."""
    engine = create_engine(f"duckdb:///{tmp_path / 'q.duckdb'}")
    try:
        with engine.connect() as conn:
            conn.execute(text("CREATE TABLE known(id INTEGER)"))
            conn.execute(text(f"INSERT INTO known SELECT range FROM range({KNOWN_ROWS})"))
            conn.commit()
            estimate = _quick_row_count(conn, "duckdb", "known")
            assert estimate is not None
            assert estimate > 0
            # exact fallback still exact when called directly
            assert _count_table(conn, "duckdb", "known") == KNOWN_ROWS
    finally:
        engine.dispose()


def test_quick_row_count_returns_none_when_no_estimate(sqlite_engine):
    """sqlite (and any unlisted dialect) has no metadata estimate here ->
    None signals the caller to fall back to COUNT(*)."""
    with sqlite_engine.connect() as conn:
        assert _quick_row_count(conn, "sqlite", "t0") is None
        assert _quick_row_count(conn, "postgresql", "t0") is None  # query fails -> None


def test_count_table_is_exact_and_fails_soft(sqlite_engine):
    with sqlite_engine.connect() as conn:
        assert _count_table(conn, "sqlite", "t0") == 3
        assert _count_table(conn, "sqlite", "no_such_table") == 0  # error -> 0


# ---------------------------------------------------------------------------
# 3. Engine ownership: caller's engine is never disposed; own engine is
# ---------------------------------------------------------------------------


def test_passed_engine_still_usable_after_discovery(duckdb_engine, dispose_spy):
    result = discover_schema("", "duckdb", engine=duckdb_engine)
    assert len(result) == N_TABLES
    # caller's engine (shared with the live app) must NOT be disposed...
    assert duckdb_engine not in dispose_spy
    # ...and must still execute queries.
    with duckdb_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM t0")).scalar() == KNOWN_ROWS


def test_own_engine_path_discovers_and_disposes(tmp_path, dispose_spy, monkeypatch):
    """engine=None: discover_schema builds its own engine and must dispose it
    in finally (caller string is a plain sqlite file)."""
    path = tmp_path / "own.db"
    seeder = create_engine(f"sqlite:///{path}")
    with seeder.connect() as conn:
        conn.execute(text("CREATE TABLE solo(id INTEGER, v VARCHAR)"))
        conn.execute(text("INSERT INTO solo VALUES (1, 'a')"))
        conn.commit()
    seeder.dispose()

    created = []
    real_create = sd.create_engine

    def spy_create(*args, **kwargs):
        eng = real_create(*args, **kwargs)
        created.append(eng)
        return eng

    monkeypatch.setattr(sd, "create_engine", spy_create)

    result = discover_schema(f"sqlite:///{path}", "sqlite")
    assert [s["table"] for s in result] == ["solo"]
    assert result[0]["columns"][0]["name"] == "id"
    assert result[0]["row_count"] == 1

    assert len(created) == 1  # exactly one engine built from the string
    assert created[0] in dispose_spy  # and it was disposed in finally


# ---------------------------------------------------------------------------
# 4. Per-table error shape: one bad table must not abort discovery
# ---------------------------------------------------------------------------


def test_failing_table_yields_error_entry_without_aborting(sqlite_engine, monkeypatch):
    """A table whose introspection raises keeps the 4-key error shape, the
    other tables still come back, and output stays sorted."""
    real_count = sd._count_table

    def failing_count(conn, dialect, table):
        if table == "t3":
            raise ValueError("simulated introspection failure")
        return real_count(conn, dialect, table)

    monkeypatch.setattr(sd, "_count_table", failing_count)

    result = discover_schema("", "sqlite", engine=sqlite_engine, parallel=True)
    expected = [f"t{i}" for i in range(6)]
    assert [s["table"] for s in result] == expected  # sorted, complete

    bad = result[3]
    assert bad == {
        "table": "t3",
        "columns": [],
        "row_count": 0,
        "error": "simulated introspection failure",
    }
    for s in result:
        if s["table"] != "t3":
            assert "error" not in s
            assert len(s["columns"]) == 2
            assert s["row_count"] == 3
