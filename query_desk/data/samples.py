"""Sample datasets for instant demo experience."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pandas as pd


def _orders() -> pd.DataFrame:
    rng = pd.date_range(end=datetime.now(), periods=180, freq="D")
    regions = ["North", "South", "East", "West"]
    products = ["Pro Plan", "Team Plan", "Enterprise", "Starter", "Add-on"]
    rows = []
    for d in rng:
        for _ in range(6 + (d.day % 5)):
            rows.append({
                "order_id": str(uuid.uuid4())[:8],
                "order_date": d,
                "region": regions[(d.day + len(rows)) % 4],
                "product": products[len(rows) % 5],
                "quantity": 1 + (len(rows) % 7),
                "unit_price": round(29 + (len(rows) % 11) * 19.5, 2),
                "customer_email": f"user{len(rows)}@example.com",
            })
    df = pd.DataFrame(rows)
    df["revenue"] = (df["quantity"] * df["unit_price"]).round(2)
    return df


def _customers() -> pd.DataFrame:
    rng = range(150)
    tiers = ["Free", "Pro", "Team", "Enterprise"]
    countries = ["US", "UK", "DE", "FR", "BR", "IN", "JP", "AU"]
    rows = []
    for i in rng:
        rows.append({
            "customer_id": f"C{1000 + i}",
            "name": f"Customer {i + 1}",
            "email": f"customer{i + 1}@example.com",
            "tier": tiers[i % 4],
            "country": countries[i % 8],
            "signup_date": (datetime.now() - timedelta(days=i * 3)).date(),
            "lifetime_value": round(120 + (i * 37 % 9800), 2),
        })
    return pd.DataFrame(rows)


def _events() -> pd.DataFrame:
    rng = pd.date_range(end=datetime.now(), periods=30, freq="h")
    event_types = ["page_view", "click", "signup", "purchase", "logout"]
    pages = ["/home", "/pricing", "/docs", "/blog", "/dashboard", "/settings"]
    rows = []
    for ts in rng:
        for j in range(8 + (ts.hour % 6)):
            rows.append({
                "event_id": str(uuid.uuid4())[:8],
                "timestamp": ts,
                "event_type": event_types[(ts.hour + j) % 5],
                "page": pages[(ts.hour + j) % 6],
                "user_id": f"U{1000 + (j * 7 % 150)}",
                "session_duration_s": 30 + ((ts.minute + j) * 13 % 600),
            })
    return pd.DataFrame(rows)


DATASETS: dict[str, callable] = {
    "📦 Sales Orders (180 days)": _orders,
    "👥 Customers (150)": _customers,
    "📊 Web Events (30 hours)": _events,
}


def get_sample(name: str) -> pd.DataFrame | None:
    fn = DATASETS.get(name)
    if not fn:
        return None
    return fn()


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


SAMPLE_TABLE_NAMES = list({safe_table_name(label) for label in DATASETS.keys()})
