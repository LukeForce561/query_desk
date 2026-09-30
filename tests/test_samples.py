"""Task ⑤: characterization tests for query_desk.data.samples —
`safe_table_name()`, `get_sample()`, `load_all_into()`, `SAMPLE_TABLE_NAMES`.

Hermetic: in-memory SQLite engine, no network, no Streamlit, wall clock
frozen (see `_freeze_samples_now`).

Non-determinism notes (pinned, not fixed):
- ids are `str(uuid.uuid4())[:8]` — never assert exact id values; two
  calls produce disjoint id sets (verified below).
- sales_orders row count is NOT constant: `_orders()` builds a ROLLING
  180-day window (`pd.date_range(end=datetime.now(), periods=180)`) and
  emits `6 + (day % 5)` rows per day. Because `day % 5` does not cycle
  cleanly across months of differing length, the total is a function of
  today's date — 1434..1440 observed across 2026-08-01..2026-09-30, with
  1440 on only 2 of those 61 days (the count A-7's earlier `== 1440` pin
  happened to see on 2026-09-29; on 2026-09-30 it became 1437 and the pin
  broke). This file therefore freezes `query_desk.data.samples.datetime`
  at FROZEN_NOW and asserts against `_orders_count_oracle()` — an
  independent first-principles sum — plus a pinned constant, never against
  a hardcoded "current" total. `test_orders_count_is_date_dependent_*`
  documents the drift and proves the oracle across multiple dates.
- web_events: rolling 30-hour window, `8 + (hour % 6)` rows per hour.
  Any 30 consecutive hours cover exactly 5 full `hour % 6` cycles (hours
  advance by 1 mod 24, and 24 % 6 == 0, so no phase break) →
  30*8 + 5*15 = 315 regardless of start; naive timestamps never repeat an
  hour, so DST cannot perturb the cycle. Verified at 24 simulated start
  hours + assorted dates (probe) and pinned in-suite at several frozen
  timestamps (`test_events_count_stable_across_start_hours`).
- customers: fixed `range(150)` loop bound — always 150, no clock in the
  count (only the `signup_date` values move with the clock).
- AGENTS.md claims "sales_orders 1436 rows" and calls the samples
  "deterministic" — doc drift (1436 occurs on some days but not others;
  counts are date-dependent), out of scope here; AGENTS.md untouched.
- SAMPLE_TABLE_NAMES is built from a set: membership is stable, ORDER is
  hash-seed dependent across processes → assert as a set only.
"""
from __future__ import annotations

from datetime import datetime as _datetime

import pandas as pd
import pytest
from sqlalchemy import create_engine, inspect

import query_desk.data.samples as samples_mod
from query_desk.data.samples import (
    DATASETS,
    SAMPLE_TABLE_NAMES,
    get_sample,
    load_all_into,
    safe_table_name,
)

ORDERS_LABEL = "📦 Sales Orders (180 days)"
CUSTOMERS_LABEL = "👥 Customers (150)"
EVENTS_LABEL = "📊 Web Events (30 hours)"

EXPECTED_TABLES = {"sales_orders", "customers", "web_events"}

# Fixed "now" for this module: the date the old `== 1440` pin was exposed
# (2026-09-30 — the day after it still passed). Any fixed timestamp works;
# pinning makes the orders count stable forever.
FROZEN_NOW = _datetime(2026, 9, 30, 12, 0, 0)

# `_orders_count_oracle(FROZEN_NOW)` evaluated once and pinned, so a drift
# in pandas' `date_range` semantics cannot silently move BOTH the oracle
# and the generator together (they would otherwise always agree).
PINNED_ORDERS_COUNT = 1437


def _frozen_datetime(when: _datetime):
    """Build a `datetime` subclass whose `now()`/`today()` return `when`.

    `samples.py` does `from datetime import datetime`, so monkeypatching
    `query_desk.data.samples.datetime` with this class pins every sample
    generator's rolling window (orders: 180 days, events: 30 hours).
    """

    class _FrozenDatetime(_datetime):
        @classmethod
        def now(cls, tz=None):
            return _datetime(
                when.year, when.month, when.day,
                when.hour, when.minute, when.second, when.microsecond,
                tzinfo=tz,
            )

        @classmethod
        def today(cls):
            return cls.now()

    return _FrozenDatetime


def _orders_count_oracle(end: _datetime) -> int:
    """Independent first-principles count for `_orders()`: 6 rows per day
    plus `day % 5`, summed over the generator's window semantics —
    `pd.date_range(end=end, periods=180, freq="D")` (end-inclusive: the 180
    calendar days ending at `end`). Never calls `_orders()`/`get_sample()`
    — no tautology. Cross-checked against the real generator at 4 frozen
    dates in `test_orders_oracle_agrees_with_generator_across_dates`."""
    window = pd.date_range(end=end, periods=180, freq="D")
    return sum(6 + (ts.day % 5) for ts in window)


def _events_count_oracle(end: _datetime) -> int:
    """Same idea for `_events()`: `8 + (hour % 6)` rows per hour over the
    30 hourly timestamps ending at `end`."""
    window = pd.date_range(end=end, periods=30, freq="h")
    return sum(8 + (ts.hour % 6) for ts in window)


@pytest.fixture(autouse=True)
def _freeze_samples_now(monkeypatch):
    """Freeze samples.py's wall clock for every test in this module so no
    assertion here can depend on the date the suite runs on."""
    monkeypatch.setattr(samples_mod, "datetime", _frozen_datetime(FROZEN_NOW))


# ---------------------------------------------------------------------------
# safe_table_name
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,expected",
    [
        (ORDERS_LABEL, "sales_orders"),
        (CUSTOMERS_LABEL, "customers"),
        (EVENTS_LABEL, "web_events"),
        ("Hello World", "hello_world"),   # spaces → underscores, lowercased
        ("Table (v2)", "table"),          # paren truncation
        ("a (b) c", "a"),                 # everything after first "(" dropped
        ("  Hi  ", "hi"),                 # strip before replace
        ("Already_Lower", "already_lower"),
    ],
)
def test_safe_table_name(label, expected):
    assert safe_table_name(label) == expected


def test_unlisted_emoji_stripped_from_table_name():
    """Task ⑦ fix 3 (previously `test_quirk_unlisted_emoji_survives`, which
    encoded bug #3): safe_table_name now strips ANY character outside
    {alnum, whitespace, `_`, parens} — not just the 3 hardcoded emoji
    📦👥📊 — so a future dataset label with a new emoji can never ship an
    invalid table name. Old pin: `🚀_rockets`; fixed output: `rockets`.
    The three shipped labels keep their exact table names (regression:
    `test_safe_table_name`, `test_sample_table_names_membership`)."""
    assert safe_table_name("🚀 Rockets (10)") == "rockets"
    # multi-codepoint emoji (ZWJ + variation selector) fully dropped
    assert safe_table_name("🧑‍🚀 Dev Team") == "dev_team"
    # listed emoji behave exactly as before the fix
    assert safe_table_name(ORDERS_LABEL) == "sales_orders"
    assert safe_table_name("📦 Sales") == "sales"
    # same rule covers other previously-surviving unsafe chars
    assert safe_table_name("my-table") == "mytable"


# ---------------------------------------------------------------------------
# get_sample
# ---------------------------------------------------------------------------


def test_get_sample_orders(monkeypatch):
    # Self-freezing (B-8 fix 1): the autouse fixture already freezes the
    # clock, but relying on it ALONE makes this test silently date-dependent
    # if the fixture is ever deleted — invisibly on days when the live count
    # happens to equal 1437 (and FROZEN_NOW's date == TODAY, so TODAY that
    # coincidence would mask the regression). The explicit patch here is the
    # same pattern the cross-date tests already use; re-applying the identical
    # replacement over the fixture's patch is idempotent, and both patches
    # live on the same function-scoped `monkeypatch` instance, so teardown
    # restores `samples_mod.datetime` after the test.
    monkeypatch.setattr(samples_mod, "datetime", _frozen_datetime(FROZEN_NOW))
    df = get_sample(ORDERS_LABEL)
    assert df is not None
    assert list(df.columns) == [
        "order_id", "order_date", "region", "product",
        "quantity", "unit_price", "customer_email", "revenue",
    ]
    # Rolling 180-day window: count is date-dependent, so assert against
    # the frozen-clock oracle AND the pinned value — never a bare literal
    # derived from "today" (the old `== 1440` pin broke on 2026-09-30).
    assert len(df) == _orders_count_oracle(FROZEN_NOW) == PINNED_ORDERS_COUNT


def test_get_sample_orders_window_placement_is_pinned(monkeypatch):
    """Structural window pin (B-8 fix 2): PLACEMENT, independent of count.

    A count-only assertion cannot see a window shift that happens to
    preserve the total — e.g. `end=now + 5 days` yields oracle == 1437
    (same as `end=now`), so every count assertion would still pass while
    the actual data window slides. These three assertions pin where the
    180-day window sits:

    - `nunique() == 180`         → one distinct calendar day per period
      (catches `periods` shrinkage/duplication that keeps row count via
      per-day formula changes),
    - `max().date() == FROZEN_NOW.date()` → window ENDS today (catches any
      forward/backward slide of `end`), tz-naive Timestamps derived from
      the frozen `now()` (dtype datetime64[us], verified: no tz involved),
    - `min().date() == FROZEN_NOW.date() - 179d` → end-inclusive 180-day
      span, `min = end - 179 days` (verified empirically for
      `pd.date_range(end=..., periods=180, freq="D")`).
    """
    monkeypatch.setattr(samples_mod, "datetime", _frozen_datetime(FROZEN_NOW))
    df = get_sample(ORDERS_LABEL)
    assert df is not None
    assert df["order_date"].nunique() == 180
    assert df["order_date"].max().date() == FROZEN_NOW.date()
    assert df["order_date"].min().date() == FROZEN_NOW.date() - pd.Timedelta(days=179)


def test_orders_count_oracle_is_pinned():
    """The oracle itself is pinned at FROZEN_NOW: if pandas' `date_range`
    semantics or the per-day formula drift, this fails even though
    generator == oracle would still hold (both would move together)."""
    assert _orders_count_oracle(FROZEN_NOW) == PINNED_ORDERS_COUNT


CROSS_CHECK_DATES = [
    _datetime(2026, 8, 15, 12, 0, 0),
    _datetime(2026, 9, 1, 12, 0, 0),
    _datetime(2026, 9, 29, 12, 0, 0),   # day the old `== 1440` pin passed
    _datetime(2026, 9, 30, 12, 0, 0),   # day it broke (1437)
]


@pytest.mark.parametrize(
    "when", CROSS_CHECK_DATES,
    ids=[d.date().isoformat() for d in CROSS_CHECK_DATES],
)
def test_orders_oracle_agrees_with_generator_across_dates(monkeypatch, when):
    """Oracle == generator at 4 different frozen dates — proves the window
    re-derivation (end-inclusive `periods=180, freq="D"`) has no off-by-one
    and stays valid on any date, not just the day the suite runs."""
    monkeypatch.setattr(samples_mod, "datetime", _frozen_datetime(when))
    df = get_sample(ORDERS_LABEL)
    assert len(df) == _orders_count_oracle(when)


def test_orders_count_is_date_dependent_old_pin_was_unsound():
    """Evidence the flaw was real: the totals differ across dates, and the
    old `== 1440` pin would pass on only ONE of these four dates
    (2026-09-29). Pure oracle computation — no generator call."""
    totals = {d: _orders_count_oracle(d) for d in CROSS_CHECK_DATES}
    assert sorted(totals.values()) == [1435, 1437, 1438, 1440]
    assert [d for d, n in totals.items() if n == 1440] == [
        _datetime(2026, 9, 29, 12, 0, 0)
    ]


def test_get_sample_customers():
    df = get_sample(CUSTOMERS_LABEL)
    assert df is not None
    assert len(df) == 150  # structural: fixed range(150), clock not in count
    assert list(df.columns) == [
        "customer_id", "name", "email", "tier", "country",
        "signup_date", "lifetime_value",
    ]


def test_get_sample_events():
    df = get_sample(EVENTS_LABEL)
    assert df is not None
    assert len(df) == _events_count_oracle(FROZEN_NOW) == 315
    assert list(df.columns) == [
        "event_id", "timestamp", "event_type", "page",
        "user_id", "session_duration_s",
    ]


@pytest.mark.parametrize(
    "when",
    [
        _datetime(2026, 9, 30, 0, 30, 15),   # early-morning, minutes/seconds set
        _datetime(2026, 9, 30, 6, 15, 0),
        _datetime(2026, 9, 30, 18, 45, 45),
        _datetime(2026, 12, 31, 23, 59, 59),  # year rollover
    ],
    ids=["00:30", "06:15", "18:45", "year-rollover"],
)
def test_events_count_stable_across_start_hours(monkeypatch, when):
    """events == 315 for EVERY simulated start hour/date (probe saw 24/24
    hours on one date + 6 assorted dates → always 315): 30 consecutive
    hours cover exactly 5 full `hour % 6` cycles."""
    monkeypatch.setattr(samples_mod, "datetime", _frozen_datetime(when))
    df = get_sample(EVENTS_LABEL)
    assert len(df) == _events_count_oracle(when) == 315


def test_get_sample_unknown_label_returns_none():
    assert get_sample("does not exist") is None
    assert get_sample("") is None


def test_get_sample_ids_are_fresh_each_call():
    """uuid4-based ids differ between calls — samples are NOT byte
    deterministic (AGENTS.md 'deterministic' claim = doc drift)."""
    a = get_sample(ORDERS_LABEL)
    b = get_sample(ORDERS_LABEL)
    assert set(a["order_id"]).isdisjoint(set(b["order_id"]))


# ---------------------------------------------------------------------------
# load_all_into
# ---------------------------------------------------------------------------


def test_load_all_into_creates_all_tables(monkeypatch):
    # Self-freezing (B-8 fix 1): same rationale as test_get_sample_orders —
    # explicit clock freeze so deletion of the autouse fixture cannot make
    # this count assertion silently date-dependent. Idempotent double-set
    # on the shared function-scoped monkeypatch; undone at teardown.
    monkeypatch.setattr(samples_mod, "datetime", _frozen_datetime(FROZEN_NOW))
    engine = create_engine("sqlite:///:memory:")
    loaded = load_all_into(engine)

    assert set(loaded) == EXPECTED_TABLES
    assert {k: len(v) for k, v in loaded.items()} == {
        "sales_orders": _orders_count_oracle(FROZEN_NOW),  # == 1437 pinned
        "customers": 150,    # structural range(150)
        "web_events": 315,   # 5 full hour%6 cycles in any 30-hour window
    }
    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES


def test_load_all_into_if_exists_replace_semantics():
    """Second load REPLACES (does not append): table row counts equal the
    frame lengths, not double."""
    engine = create_engine("sqlite:///:memory:")
    load_all_into(engine)
    loaded = load_all_into(engine)

    con = engine.connect()
    try:
        from sqlalchemy import text

        for tname, df in loaded.items():
            count = con.execute(text(f"SELECT COUNT(*) FROM {tname}")).scalar()
            assert count == len(df), f"{tname}: {count} != {len(df)}"
    finally:
        con.close()


def test_load_all_into_returns_frames_matching_tables():
    engine = create_engine("sqlite:///:memory:")
    loaded = load_all_into(engine)
    reloaded = pd.read_sql("SELECT * FROM customers", engine)
    assert len(reloaded) == len(loaded["customers"])
    assert list(reloaded.columns) == list(loaded["customers"].columns)


# ---------------------------------------------------------------------------
# SAMPLE_TABLE_NAMES / DATASETS
# ---------------------------------------------------------------------------


def test_sample_table_names_membership():
    assert len(SAMPLE_TABLE_NAMES) == len(EXPECTED_TABLES)
    assert set(SAMPLE_TABLE_NAMES) == EXPECTED_TABLES


def test_every_dataset_label_maps_into_sample_table_names():
    assert {safe_table_name(label) for label in DATASETS} == set(SAMPLE_TABLE_NAMES)
