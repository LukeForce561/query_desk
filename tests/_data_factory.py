"""Deterministic, production-scale data factory for QA tests.

Builds three layers of fixtures:

1. ``small_samples()`` — 3 sample datasets mirroring ``data/samples.py`` but
   seeded so that the row counts and content are stable across runs.
2. ``big_table()`` — 1,000,000-row fact table for stress tests of
   ``enforce_row_limit``, query timeout, and large-cardinality heuristics.
3. ``production_local_engine(tmp_home)`` — wires all of the above into a
   fresh DuckDB engine under a temp HOME, suitable for end-to-end tests.

All randomness is seeded via :func:`random.Random` with explicit seeds so the
output is byte-identical across runs (given the same Python runtime).
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

SEED = 42
FROZEN_NOW = datetime(2026, 1, 1, 12, 0, 0)


# ---------------------------------------------------------------------------
# Small samples (mirror data/samples.py but deterministic)
# ---------------------------------------------------------------------------

REGIONS = ["North", "South", "East", "West"]
PRODUCTS = ["Pro Plan", "Team Plan", "Enterprise", "Starter", "Add-on"]
TIERS = ["Free", "Pro", "Team", "Enterprise"]
COUNTRIES = ["US", "UK", "DE", "FR", "BR", "IN", "JP", "AU"]
EVENT_TYPES = ["page_view", "click", "signup", "purchase", "logout"]
PAGES = ["/home", "/pricing", "/docs", "/blog", "/dashboard", "/settings"]


def _det_orders() -> pd.DataFrame:
    rng = pd.date_range(end=FROZEN_NOW, periods=180, freq="D")
    rows: list[dict[str, Any]] = []
    for d in rng:
        for j in range(6 + (d.day % 5)):
            rows.append(
                {
                    "order_id": f"o_{d.strftime('%Y%m%d')}_{j:03d}",
                    "order_date": d,
                    "region": REGIONS[(d.day + j) % 4],
                    "product": PRODUCTS[j % 5],
                    "quantity": 1 + (j % 7),
                    "unit_price": round(29 + (j % 11) * 19.5, 2),
                    "customer_email": f"user{len(rows)}@example.com",
                }
            )
    df = pd.DataFrame(rows)
    df["revenue"] = (df["quantity"] * df["unit_price"]).round(2)
    return df


def _det_customers() -> pd.DataFrame:
    _ = random.Random(SEED + 1)
    rows = []
    for i in range(150):
        rows.append(
            {
                "customer_id": f"C{1000 + i}",
                "name": f"Customer {i + 1}",
                "email": f"customer{i + 1}@example.com",
                "tier": TIERS[i % 4],
                "country": COUNTRIES[i % 8],
                "signup_date": (FROZEN_NOW - timedelta(days=i * 3)).date(),
                "lifetime_value": round(120 + ((i * 37) % 9800), 2),
            }
        )
    return pd.DataFrame(rows)


def _det_events() -> pd.DataFrame:
    rng = pd.date_range(end=FROZEN_NOW, periods=30, freq="h")
    rows = []
    for ts in rng:
        for j in range(8 + (ts.hour % 6)):
            rows.append(
                {
                    "event_id": f"e_{ts.strftime('%Y%m%d%H')}_{j:02d}",
                    "timestamp": ts,
                    "event_type": EVENT_TYPES[(ts.hour + j) % 5],
                    "page": PAGES[(ts.hour + j) % 6],
                    "user_id": f"U{1000 + ((j * 7) % 150)}",
                    "session_duration_s": 30 + (((ts.minute + j) * 13) % 600),
                }
            )
    return pd.DataFrame(rows)


def small_samples() -> dict[str, pd.DataFrame]:
    """The 3 demo datasets, deterministically generated."""
    return {
        "sales_orders": _det_orders(),
        "customers": _det_customers(),
        "web_events": _det_events(),
    }


# ---------------------------------------------------------------------------
# Production-scale (1M row) stress tables
# ---------------------------------------------------------------------------

_BIG_ROW_COUNT = 1_000_000
_BIG_BATCH = 50_000


def _big_orders_df() -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    base = FROZEN_NOW - timedelta(days=365)
    for i in range(_BIG_ROW_COUNT):
        rows.append(
            {
                "order_id": f"B{i:08d}",
                "order_date": base + timedelta(seconds=i % (365 * 86400)),
                "region": REGIONS[i % 4],
                "product": PRODUCTS[i % 5],
                "quantity": 1 + (i % 9),
                "unit_price": round(9.99 + (i % 47) * 1.5, 2),
                "customer_id": f"C{1000 + (i % 5000)}",
                "revenue": round((1 + (i % 9)) * (9.99 + (i % 47) * 1.5), 2),
            }
        )
    return pd.DataFrame(rows)


def _big_events_df() -> pd.DataFrame:
    rand = random.Random(SEED + 11)
    rows: list[dict[str, Any]] = []
    base = FROZEN_NOW - timedelta(days=30)
    for i in range(_BIG_ROW_COUNT):
        rows.append(
            {
                "event_id": f"BE{i:08d}",
                "timestamp": base + timedelta(seconds=i % (30 * 86400)),
                "event_type": EVENT_TYPES[i % 5],
                "page": PAGES[i % 6],
                "user_id": f"U{1000 + (i % 25000)}",
                "session_duration_s": 5 + (i % 1800),
                "value": round(rand.random() * 100, 4),
            }
        )
    return pd.DataFrame(rows)


def big_table(name: str) -> pd.DataFrame:
    """Return one of the 1M-row stress tables by name."""
    if name == "big_orders":
        return _big_orders_df()
    if name == "big_events":
        return _big_events_df()
    raise ValueError(f"Unknown big table: {name!r}")


def insert_big_in_batches(df: pd.DataFrame, table: str, engine) -> int:
    """Insert a large frame using DuckDB's native register/INSERT path.

    Falls back to ``pandas.to_sql`` batching if the underlying connection is
    not a DuckDB ``DBAPIConnection`` (e.g. sqlite tests). Returns the total row
    count written.
    """
    columns_ddl = ", ".join(f'"{c}" {duckdb_type_for(df[c])}' for c in df.columns)

    # Try the fast DuckDB-native path first
    try:
        with engine.connect() as conn:
            raw = conn.connection.driver_connection
        raw.execute(f'CREATE OR REPLACE TABLE "{table}" ({columns_ddl})')
        frame_name = f"df_{table}_{id(df) & 0xFFFF:x}"
        raw.register(frame_name, df)
        raw.execute(f'INSERT INTO "{table}" SELECT * FROM "{frame_name}"')
        raw.unregister(frame_name)
        return len(df)
    except Exception:
        # Fallback: chunked to_sql
        total = 0
        for start in range(0, len(df), _BIG_BATCH):
            end = start + _BIG_BATCH
            batch = df.iloc[start:end]
            if_exists = "replace" if start == 0 else "append"
            batch.to_sql(
                table,
                engine,
                if_exists=if_exists,
                index=False,
                method="multi",
            )
            total += len(batch)
        return total


def duckdb_type_for(series: pd.Series) -> str:
    """Map a pandas dtype to a DuckDB column type."""
    name = str(series.dtype).lower()
    if "int64" in name:
        return "BIGINT"
    if "int32" in name or "int" in name:
        return "INTEGER"
    if "float" in name:
        return "DOUBLE"
    if "datetime" in name:
        return "TIMESTAMP"
    if "date" in name and "time" not in name:
        return "DATE"
    if "bool" in name:
        return "BOOLEAN"
    return "VARCHAR"


# ---------------------------------------------------------------------------
# Helpers (pytest fixtures live in conftest.py)
# ---------------------------------------------------------------------------


def table_row_count(engine, table: str) -> int:
    """Quick helper: count rows in a table."""
    with engine.connect() as conn:
        from sqlalchemy import text

        result = conn.execute(text(f'SELECT COUNT(*) FROM "{table}"'))
        return int(result.scalar())


def expected_small_counts() -> dict[str, int]:
    """The exact, stable row counts for the 3 small samples."""
    return {
        "sales_orders": len(_det_orders()),
        "customers": len(_det_customers()),
        "web_events": len(_det_events()),
    }
