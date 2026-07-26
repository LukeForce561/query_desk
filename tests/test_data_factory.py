"""Smoke tests for the deterministic data factory itself."""

from __future__ import annotations

from datetime import datetime

import pytest

from tests._data_factory import (
    FROZEN_NOW,
    SEED,
    big_table,
    expected_small_counts,
    insert_big_in_batches,
    small_samples,
    table_row_count,
)


def test_seed_is_frozen():
    assert SEED == 42
    assert FROZEN_NOW == datetime(2026, 1, 1, 12, 0, 0)


def test_small_samples_have_expected_shapes():
    s = small_samples()
    assert set(s) == {"sales_orders", "customers", "web_events"}

    # sales_orders: 180 days, 6-10 rows/day
    so = s["sales_orders"]
    assert {
        "order_id",
        "order_date",
        "region",
        "product",
        "quantity",
        "unit_price",
        "customer_email",
        "revenue",
    } <= set(so.columns)
    assert 180 * 6 <= len(so) <= 180 * 10

    # customers: exactly 150
    assert len(s["customers"]) == 150

    # web_events: 30 hours, 8-13 rows/hour -> 30 * (8..13) -> 270..390
    we = s["web_events"]
    assert 270 <= len(we) <= 390


def test_small_samples_deterministic():
    """Two calls produce identical DataFrames (modulo dtype)."""
    a = small_samples()
    b = small_samples()
    for name in a:
        assert a[name].equals(b[name]), f"{name} not deterministic"


def test_expected_counts_match_actual():
    expected = expected_small_counts()
    actual = small_samples()
    for name, n in expected.items():
        assert len(actual[name]) == n, f"{name}: expected {n}, got {len(actual[name])}"


def test_big_table_returns_1m_rows():
    df = big_table("big_orders")
    assert len(df) == 1_000_000
    df2 = big_table("big_events")
    assert len(df2) == 1_000_000


def test_big_table_unknown_raises():
    with pytest.raises(ValueError):
        big_table("nope")


def test_insert_big_in_batches(tmp_home):
    """End-to-end: insert 200 rows in batches, verify count."""
    import pandas as pd
    from sqlalchemy import create_engine

    engine = create_engine(f"duckdb:///{tmp_home}/local_cache.duckdb")
    df = pd.DataFrame(
        {
            "a": list(range(200)),
            "b": [f"row_{i}" for i in range(200)],
        }
    )
    n = insert_big_in_batches(df, "tiny", engine)
    assert n == 200
    assert table_row_count(engine, "tiny") == 200
    engine.dispose()


def test_production_local_engine_has_all_tables(production_local_engine):
    """The big fixture has 3 samples + 2 × 1M-row tables."""
    expected = expected_small_counts()
    for tname, n in expected.items():
        assert table_row_count(production_local_engine, tname) == n
    assert table_row_count(production_local_engine, "big_orders") == 1_000_000
    assert table_row_count(production_local_engine, "big_events") == 1_000_000
