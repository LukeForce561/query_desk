"""Task ⑤: characterization tests for query_desk.data.suggestions —
`has_pii()`, `suggest_followups()`, `explain_error()`.

All pure functions; fully hermetic (no engine, no network). Tests pin
CURRENT behavior including the quirks listed inline (naive substring
word-boundary patterns, dead-end branches). Task ⑦ fixes 4+5 removed two
pinned quirks: `has_pii` no longer crashes on non-dict entries, and the
duplicated inline PII word set in `suggest_followups` is gone (both now
derive from `_PII_PATTERNS` via `has_pii`). A-12/fix-2 (B-11): the
pattern list gained curated plural tolerance for the old inline-set PII
nouns — see `test_plural_pii_words_are_flagged_but_tokens_are_not` and
the honest-divergence note on the fix-5 test.
"""
from __future__ import annotations

import pandas as pd
import pytest

from query_desk.data.suggestions import explain_error, has_pii, suggest_followups

# ---------------------------------------------------------------------------
# has_pii — word-boundary regex over a `[-_.]+` → space normalized name
# ---------------------------------------------------------------------------

TRUE_POSITIVES = [
    "user_email",       # email after normalization
    "EMAIL",            # case-insensitive
    "user-email",       # dash normalized
    "user.email",       # dot normalized
    "phone_number",
    "ssn",
    "password",
    "credit_card",
    "dob",
    "passport",
    "api_key",
    "salary",
    "diagnosis",
    "race",
    "gender",
    "first_name",
    "token",
    "ip",
    "ip_address",
    "street_address",
]


@pytest.mark.parametrize("col", TRUE_POSITIVES)
def test_has_pii_true_positives(col):
    assert has_pii([{"name": col}]) == [col]


FALSE_POSITIVES_RISK = [
    "country",        # no pattern hits
    "payment",        # \b(...|pay)\b must NOT hit "payment"
    "author",         # negative lookahead (?!or) protects "author"
    "author_id",
    "shipment_id",    # "ship" ≠ "ip" word
    "recipient",
]


@pytest.mark.parametrize("col", FALSE_POSITIVES_RISK)
def test_has_pii_false_positive_risk_cases_stay_clean(col):
    assert has_pii([{"name": col}]) == []


def test_pay_word_boundary_pay_vs_payment():
    """`pay` alone matches \\b(...|pay)\\b; `payment` does not (no word
    boundary between 'pay' and 'ment')."""
    assert has_pii([{"name": "pay"}]) == ["pay"]
    assert has_pii([{"name": "payment"}]) == []


def test_auth_negative_lookahead_author_vs_auth():
    """`\\bauth(?!or)\\b`: 'author' survives the lookahead, bare 'auth'
    is flagged. 'auth_token' is flagged (via `token`, and also auth+space)."""
    assert has_pii([{"name": "author"}]) == []
    assert has_pii([{"name": "auth"}]) == ["auth"]
    assert has_pii([{"name": "auth_token"}]) == ["auth_token"]


def test_quirk_zip_code_and_email_timestamps_are_flagged():
    """Surprising-but-current: `zip_code` normalizes to 'zip code' →
    \\bzip\\b hits; `email_sent_at` keeps 'email' as its own word → hits.
    Both are reported as PII (arguably over-eager). Pinned, not fixed."""
    assert has_pii([{"name": "zip_code"}]) == ["zip_code"]
    assert has_pii([{"name": "email_sent_at"}]) == ["email_sent_at"]


def test_returns_original_name_not_normalized():
    """The original (un-normalized) column name is what comes back."""
    assert has_pii([{"name": "User.Email"}]) == ["User.Email"]


def test_empty_and_missing_name_key():
    assert has_pii([]) == []
    assert has_pii([{"foo": 1}]) == []   # c.get("name", "") → ""


def test_string_entries_treated_as_column_names():
    """Task ⑦ fix 4 (previously `test_non_dict_entry_crashes`, which
    encoded bug #4): has_pii assumed dict entries — a plain string list
    like ["email", "name"] raised AttributeError ('str' has no attribute
    'get'). Strings are now treated as column names directly."""
    assert has_pii(["email", "name"]) == ["email"]
    assert has_pii(["country", "id"]) == []          # negatives stay clean
    assert has_pii(["User.Email"]) == ["User.Email"]  # original name returned


def test_mixed_and_unknown_entries_are_total():
    """Task ⑦ fix 4: mixed dict/string/None/junk entries are safe —
    unknown types coerce to "" (match nothing) instead of crashing."""
    assert has_pii(["email", {"name": "phone"}, "ssn"]) == ["email", "phone", "ssn"]
    assert has_pii([None]) == []
    assert has_pii([None, 42, {"foo": 1}]) == []
    assert has_pii([{"name": None}]) == []   # non-str name (was TypeError)
    assert has_pii([{"name": 42}]) == []      # non-str name (was TypeError)
    assert has_pii([]) == []


# ---------------------------------------------------------------------------
# suggest_followups
# ---------------------------------------------------------------------------


def test_empty_df_returns_nothing():
    assert suggest_followups(pd.DataFrame()) == []
    assert suggest_followups(pd.DataFrame({"a": []})) == []


def test_temporal_and_numeric_gives_trend():
    df = pd.DataFrame({"ts": pd.date_range("2024-01-01", periods=6), "n": range(6)})
    assert suggest_followups(df, "t") == ["Show n trends by ts"]


def test_two_numeric_gives_rank_only():
    """No categorical/temporal columns → the rank suggestion is the only
    one generated (numeric columns never enter `non_numeric`)."""
    df = pd.DataFrame({"a": range(8), "b": [x * 2 for x in range(8)]})
    assert suggest_followups(df) == ["Rank by a and b"]


def test_categorical_filter_compare_group_and_quote_escaping():
    """O'Brien is the most frequent value → the filter suggestion escapes
    `'` to `''` before interpolation."""
    df = pd.DataFrame(
        {"cat": ["O'Brien"] * 5 + ["x"] * 3 + ["y"] * 2, "n": range(10)}
    )
    assert suggest_followups(df) == [
        "Filter where `cat` = 'O''Brien'",
        "Compare average n across `cat`",
        "Group by `cat` and count rows",
    ]


def test_id_like_row_suggestion():
    """30 unique ids in 10..30 rows: nunique >= max(20, 10% rows) →
    id_like (not categorical) → 'Show full record'."""
    df = pd.DataFrame({"id": [f"U{i}" for i in range(30)], "n": range(30)})
    assert suggest_followups(df) == ["Show full record by `id`"]


def test_id_like_pii_exclusion_falls_back_to_numeric_summary():
    """An id-like column whose name contains a pii_set token (`email`) is
    excluded from 'Show full record' — and, with nothing else generated,
    the fallback summarize branch fires instead."""
    df = pd.DataFrame({"email_id": [f"U{i}" for i in range(30)], "n": range(30)})
    assert suggest_followups(df) == ["Summarize `n` (min, max, average)"]


def test_id_like_pii_check_is_derived_from_has_pii_patterns():
    """Task ⑦ fix 5: the suggestion-side PII check no longer uses an
    inline word set that had drifted from `_PII_PATTERNS`; it calls
    `has_pii`, the single source of truth.

    Honest scope note (A-12/Fix 2): these are two ILLUSTRATIVE
    divergences of a much broader old-vs-new delta — an A-12 battery
    over ~100 column names found 26 newly-suppressed flips (race,
    credit_card, api_key, user_agent, tax_id, first_name, location,
    gender, income, street, salary_id, medical, diagnosis, ... — all
    correct: real PII the old 18-word inline set missed) and 20+
    newly-offered flips (shipment_id, recipe, grip, ipc, ipt, tipped,
    ... — all correct: old substring false positives like the `ip`
    substring inside "shipment"/"tipped"). Plural PII forms (emails,
    passwords, ips, ...) were the one wrong-direction class and were
    fixed via curated plural tolerance — see
    `test_plural_pii_words_are_flagged_but_tokens_are_not`. NOT an
    exhaustive list of differences; assertions below pin only these two
    examples (both failed pre-fix):

    - `salary_id`: the old inline set lacked 'salary', so 'Show full
      record' WAS offered; `_PII_PATTERNS` flags it → now suppressed.
    - `shipment_id`: the old check was substring-based ('ip' occurs
      inside 'shipment'), so it WAS suppressed; `has_pii` is
      word-boundary, does not flag it → now 'Show full record' offered."""
    df = pd.DataFrame({"salary_id": [f"U{i}" for i in range(30)], "n": range(30)})
    assert suggest_followups(df) == ["Summarize `n` (min, max, average)"]
    df = pd.DataFrame({"shipment_id": [f"U{i}" for i in range(30)], "n": range(30)})
    assert suggest_followups(df) == ["Show full record by `shipment_id`"]


def test_plural_pii_words_are_flagged_but_tokens_are_not():
    """A-12/Fix 2 (B-11): word-boundary matching must not lose the
    plural forms the old substring check caught — after fix 5 unified
    the suggestion check on `has_pii`, columns like `emails`,
    `passwords`, `ips` were wrongly NEWLY-OFFERED as "Show full record"
    (wrong direction: real PII). Curated plural tolerance (`s(es)`) was
    added for the old inline-set PII nouns — see the `_PII_PATTERNS`
    comment. Two documented exceptions:

    - `tokens`: deliberately NOT flagged — ambiguous between API tokens
      (secret) and NLP token counts (neutral metric); suppressing it
      would false-positive on the latter. Known behavior: an id-like
      `tokens` column still gets 'Show full record'.
    - Neutral plurals of non-PII words (`races`, `cells`, `streets`)
    are NOT flaggable by a blanket plural rule and stay clean."""
    for col in [
        "emails", "phones", "passwords", "addresses", "ips", "secrets",
        "credit cards", "card numbers", "api keys", "passports",
        "driver licenses", "tax ids", "user agents", "birthdays",
        "ssns", "dobs", "cvvs", "zips", "zipcode",
    ]:
        assert has_pii([{"name": col}]) == [col], col
    # neutral/ambiguous plurals stay clean:
    assert has_pii([{"name": "tokens"}]) == []
    assert has_pii([{"name": "races"}]) == []
    assert has_pii([{"name": "streets"}]) == []


def test_single_numeric_fallback():
    df = pd.DataFrame({"only_num": range(10)})
    assert suggest_followups(df) == ["Summarize `only_num` (min, max, average)"]


def test_table_name_used_in_last_resort_fallback():
    """Temporal-only frame: no numeric → no trend, no rank, no categorical
    → fallback uses table_name when given…"""
    df = pd.DataFrame({"ts": pd.date_range("2024-01-01", periods=5)})
    assert suggest_followups(df, "events") == ["Show first 10 rows of events"]
    # …and the generic phrasing when table_name is empty.
    assert suggest_followups(df) == ["Show top 10 rows"]


def test_cap_of_four():
    """This frame generates 5 suggestions (trend, filter, compare, rank,
    group) — the [:4] slice keeps only the first 4, in generation order."""
    df = pd.DataFrame(
        {
            "ts": pd.date_range("2024-01-01", periods=10),
            "n": range(10),
            "n2": [x * 2 for x in range(10)],
            "cat": ["a"] * 4 + ["b"] * 3 + ["c"] * 2 + ["d"],
        }
    )
    out = suggest_followups(df, "t")
    assert len(out) == 4
    assert out == [
        "Show n trends by ts",
        "Filter where `cat` = 'a'",
        "Compare average n across `cat`",
        "Rank by n and n2",
    ]


# ---------------------------------------------------------------------------
# explain_error — multi-dialect hints
# ---------------------------------------------------------------------------

GENERIC_TABLE = "💡 The table doesn't exist. Use `list_tables` to see what's available."

TABLE_NOT_FOUND = [
    "table sales does not exist",   # postgres-ish catalog wording combo
    "no such table: foo",           # sqlite
    'relation "t" does not exist',  # postgres
    "undefined table: foo",
    "unknown table bar",
    "table not found",
    "catalog error: relation does not exist",
    "doesn't exist: t",
    "column \"x\" does not exist",  # QUIRK: column errors hit the table branch
]


@pytest.mark.parametrize("err", TABLE_NOT_FOUND)
def test_table_not_found_without_schema_is_generic(err):
    assert explain_error(err) == GENERIC_TABLE


def test_table_not_found_with_schema_lists_tables():
    schema = [{"table": "orders"}, {"table": "customers"}]
    assert (
        explain_error("relation \"t\" does not exist", schema)
        == "💡 Try one of: `orders`, `customers`"
    )


def test_table_suggestions_capped_at_six():
    schema = [{"table": f"t{i}"} for i in range(8)]
    out = explain_error("t does not exist", schema)
    assert out == "💡 Try one of: `t0`, `t1`, `t2`, `t3`, `t4`, `t5`"
    assert "t6" not in out and "t7" not in out


def test_schema_without_table_keys_falls_back_to_generic():
    assert explain_error("t does not exist", [{"nope": 1}]) == GENERIC_TABLE


def test_quirk_non_adjacent_table_not_found_wording_misses():
    """`table foo not found` does NOT contain the contiguous substring
    `table not found` → falls through to `""`. Pinned: the matcher is
    substring-based, not structural."""
    assert explain_error("table foo not found") == ""


SYNTAX = "💡 Check the SQL syntax. Common issues: missing comma, unclosed quote, reserved keyword used as column name."
PERMISSION = "💡 Permission issue. The connection user may lack access to this table."
AUTH = "💡 Authentication failed. Check the API key or connection credentials."
TIMEOUT = "💡 Query took too long. Try adding LIMIT or filtering on indexed columns."
CONNECTION = "💡 Can't reach the database. Check the connection in the sidebar."
AMBIGUOUS = "💡 Column name is ambiguous. Qualify it with the table name (e.g., `orders.id`)."
DISK = "💡 Disk is full. Free space on your local drive."

ERROR_TO_HINT = [
    ("syntax error at or near \")\"", SYNTAX),
    ("Parse error: unexpected token", SYNTAX),           # case-insensitive (e.lower())
    ("permission denied for table orders", PERMISSION),
    ("permission denied: password authentication failed", AUTH),  # "password" in e branch
    ("access denied for user", PERMISSION),
    ("insufficient privilege", PERMISSION),
    ("authentication failed", AUTH),
    ("Auth failed", AUTH),
    ("invalid api key", AUTH),
    ("statement timeout", TIMEOUT),
    ("query timed out", TIMEOUT),
    ("connection refused", CONNECTION),
    ("connection failed", CONNECTION),
    ("connection unreachable", CONNECTION),
    ('column "id" is ambiguous', AMBIGUOUS),
    ("no space left on device", DISK),
    ("disk full", DISK),
    ("something entirely different", ""),
    ("", ""),
]


@pytest.mark.parametrize("err,expected", ERROR_TO_HINT)
def test_explain_error_hints(err, expected):
    assert explain_error(err) == expected
