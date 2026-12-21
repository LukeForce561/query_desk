"""Sample datasets for instant demo experience.

All generators accept optional ``now`` and ``seed`` so the same data can be
reproduced deterministically across runs (used by tests). UI callers omit
both and get fresh, recent data.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta

import pandas as pd

REGIONS = ["North", "South", "East", "West"]
PRODUCTS = ["Pro Plan", "Team Plan", "Enterprise", "Starter", "Add-on"]
TIERS = ["Free", "Pro", "Team", "Enterprise"]
COUNTRIES = ["US", "UK", "DE", "FR", "BR", "IN", "JP", "AU"]
EVENT_TYPES = ["page_view", "click", "signup", "purchase", "logout"]
PAGES = ["/home", "/pricing", "/docs", "/blog", "/dashboard", "/settings"]


def _orders(now: datetime | None = None, seed: int | None = None) -> pd.DataFrame:
    end = now or datetime.now()
    rng = pd.date_range(end=end, periods=180, freq="D")
    rand = random.Random(seed) if seed is not None else random.Random()
    rows = []
    for d in rng:
        for j in range(6 + (d.day % 5)):
            order_uuid = rand.randint(0, 2**31) if seed is not None else uuid.uuid4().int
            rows.append(
                {
                    "order_id": (
                        str(order_uuid)[:8] if seed is not None else str(uuid.uuid4())[:8]
                    ),
                    "order_date": d,
                    "region": REGIONS[(d.day + len(rows)) % 4],
                    "product": PRODUCTS[len(rows) % 5],
                    "quantity": 1 + (len(rows) % 7),
                    "unit_price": round(29 + (len(rows) % 11) * 19.5, 2),
                    "customer_email": f"user{len(rows)}@example.com",
                }
            )
    df = pd.DataFrame(rows)
    df["revenue"] = (df["quantity"] * df["unit_price"]).round(2)
    return df


def _customers(now: datetime | None = None, seed: int | None = None) -> pd.DataFrame:
    _ = random.Random(seed) if seed is not None else random.Random()
    now = now or datetime.now()
    rows = []
    for i in range(150):
        rows.append(
            {
                "customer_id": f"C{1000 + i}",
                "name": f"Customer {i + 1}",
                "email": f"customer{i + 1}@example.com",
                "tier": TIERS[i % 4],
                "country": COUNTRIES[i % 8],
                "signup_date": (now - timedelta(days=i * 3)).date(),
                "lifetime_value": round(120 + (i * 37 % 9800), 2),
            }
        )
    return pd.DataFrame(rows)


def _events(now: datetime | None = None, seed: int | None = None) -> pd.DataFrame:
    end = now or datetime.now()
    rng = pd.date_range(end=end, periods=30, freq="h")
    rand = random.Random(seed) if seed is not None else random.Random()
    rows = []
    for ts in rng:
        for j in range(8 + (ts.hour % 6)):
            event_uuid = rand.randint(0, 2**31) if seed is not None else uuid.uuid4().int
            rows.append(
                {
                    "event_id": (
                        str(event_uuid)[:8] if seed is not None else str(uuid.uuid4())[:8]
                    ),
                    "timestamp": ts,
                    "event_type": EVENT_TYPES[(ts.hour + j) % 5],
                    "page": PAGES[(ts.hour + j) % 6],
                    "user_id": f"U{1000 + (j * 7 % 150)}",
                    "session_duration_s": 30 + ((ts.minute + j) * 13 % 600),
                }
            )
    return pd.DataFrame(rows)


# Registry is parameterless so the existing UI contract is preserved.
DATASETS: dict[str, callable] = {
    "📦 Sales Orders (180 days)": _orders,
    "👥 Customers (150)": _customers,
    "📊 Web Events (30 hours)": _events,
}


def get_sample(
    name: str, now: datetime | None = None, seed: int | None = None
) -> pd.DataFrame | None:
    """Look up a sample by display label. Pass ``now`` and ``seed`` for
    deterministic reproduction (used by tests)."""
    fn = DATASETS.get(name)
    if not fn:
        return None
    return fn(now=now, seed=seed)


def safe_table_name(label: str) -> str:
    """Display label → SQL-safe table name (task ⑦ fix 3).

    Strips ANY character outside {alphanumeric, whitespace, `_`, parens}
    before applying the original lowercase/paren-truncate/space→underscore
    chain. The old implementation hardcoded the three shipped emoji
    (📦👥📊); any other emoji (or `-`, etc.) survived and produced an
    invalid table name. Output for the three shipped labels and every
    previously-working input is unchanged.
    """
    sanitized = "".join(
        ch for ch in label if ch.isalnum() or ch.isspace() or ch in "()_"
    )
    return (
        sanitized.lower()
        .strip()
        .split("(")[0]
        .strip()
        .replace(" ", "_")
    )


def load_all_into(engine) -> dict[str, pd.DataFrame]:
    """Load all sample datasets into the given SQLAlchemy engine."""
    loaded = {}
    for label, fn in DATASETS.items():
        df = fn()
        tname = safe_table_name(label)
        df.to_sql(tname, engine, if_exists="replace", index=False)
        loaded[tname] = df
    return loaded


SAMPLE_TABLE_NAMES = sorted({safe_table_name(label) for label in DATASETS.keys()})
