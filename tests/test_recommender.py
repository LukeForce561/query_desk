"""Task ⑤: characterization tests for query_desk.viz.recommender —
`infer_types()`, `recommend_chart()`, `render_chart()`.

Assertions target `fig.data[0].type` (stable plotly trace type), never
layout internals. Hermetic: pandas frames only, no DB, no Streamlit.

Pinned quirks (see individual tests):
- `is_categorical_dtype` raises a Pandas4Warning (deprecated in pandas
  3.x) on every non-datetime/numeric column — warning, not an error.
- px.pie does NOT aggregate: one slice per input row.

Task ⑦ fix 1 (was a pinned quirk): the `string + numeric → bar` branch
used to be DEAD CODE (a 1-numeric frame hit the histogram branch first),
so high-cardinality string + 1 numeric yielded a histogram despite
AGENTS.md documenting bar. The branch was moved BEFORE the 1-numeric
histogram fallback — see `test_string_plus_numeric_is_bar` and the
priority tests around it.
"""
from __future__ import annotations

import warnings

import pandas as pd
import pytest

from query_desk.viz.recommender import infer_types, recommend_chart, render_chart


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def trace_type(fig) -> str | None:
    """Stable identity of the first trace, or None for no figure."""
    if fig is None:
        return None
    return fig.data[0].type


@pytest.fixture()
def typed_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "dt": pd.date_range("2024-01-01", periods=25),      # datetime
            "num": range(25),                                    # numeric
            "cat3": (["a", "b", "c"] * 9)[:25],                 # categorical (<20 uniq)
            "str25": [f"s{i}" for i in range(25)],              # string (>=20 uniq)
            "catdtype": pd.Categorical([f"c{i}" for i in range(25)]),  # categorical dtype
        }
    )


# ---------------------------------------------------------------------------
# infer_types
# ---------------------------------------------------------------------------


def test_infer_types_classification(typed_df):
    assert infer_types(typed_df) == {
        "dt": "datetime",
        "num": "numeric",
        "cat3": "categorical",
        "str25": "string",
        "catdtype": "categorical",
    }


def test_infer_types_numeric_int_and_float():
    df = pd.DataFrame({"i": [1, 2], "f": [1.5, 2.5]})
    assert infer_types(df) == {"i": "numeric", "f": "numeric"}


def test_infer_types_nunique_threshold_is_20():
    """Object column with 19 unique values → categorical; 20 → string.
    (20 rows each: c19 repeats one value to hit 19 uniques.)"""
    df = pd.DataFrame(
        {
            "c19": [f"x{i}" for i in range(19)] + ["x0"],
            "c20": [f"y{i}" for i in range(20)],
        }
    )
    assert infer_types(df) == {"c19": "categorical", "c20": "string"}


def test_quirk_is_categorical_dtype_emits_deprecation_warning(typed_df):
    """Pinned: pandas 3.x deprecates `pd.api.types.is_categorical_dtype`
    (recommender.py:15) — every call on a non-datetime/numeric column
    emits Pandas4Warning. Warning only; execution still succeeds."""
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        infer_types(typed_df)
    assert any("is_categorical_dtype" in str(w.message) for w in rec), [
        str(w.message) for w in rec
    ]


def test_infer_types_datetime_only_frame_emits_no_deprecation():
    """The is_categorical_dtype call is only reached in the elif branch,
    so pure datetime/numeric frames stay warning-free."""
    df = pd.DataFrame({"dt": pd.date_range("2024-01-01", periods=5), "n": range(5)})
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        infer_types(df)
    assert not [w for w in rec if "is_categorical_dtype" in str(w.message)]


# ---------------------------------------------------------------------------
# recommend_chart — decision chain order
# ---------------------------------------------------------------------------


def test_recommend_temporal_plus_numeric_is_line():
    df = pd.DataFrame({"dt": pd.date_range("2024-01-01", periods=10), "n": range(10)})
    # px.line renders as a scatter trace (mode=lines)
    assert trace_type(recommend_chart(df)) == "scatter"


def test_recommend_small_categorical_is_pie():
    df = pd.DataFrame({"c": ["a", "b", "c"] * 3, "n": range(9)})
    assert trace_type(recommend_chart(df)) == "pie"


def test_recommend_large_categorical_is_bar():
    df = pd.DataFrame({"c": [f"c{i}" for i in range(7)] * 3, "n": range(21)})
    assert trace_type(recommend_chart(df)) == "bar"


def test_recommend_two_numeric_is_scatter():
    df = pd.DataFrame({"a": range(10), "b": [x * x for x in range(10)]})
    assert trace_type(recommend_chart(df)) == "scatter"


def test_recommend_single_numeric_is_histogram():
    assert trace_type(recommend_chart(pd.DataFrame({"a": range(10)}))) == "histogram"


def test_recommend_empty_frames_return_none():
    assert recommend_chart(pd.DataFrame()) is None             # no rows, no cols
    assert recommend_chart(pd.DataFrame({"a": []})) is None    # cols but no rows


def test_recommend_no_numeric_returns_none():
    """String-only and categorical-only frames fall through every branch."""
    assert recommend_chart(pd.DataFrame({"s": [f"s{i}" for i in range(25)]})) is None
    assert recommend_chart(pd.DataFrame({"c": ["a", "b", "c"]})) is None


def test_string_plus_numeric_is_bar():
    """Task ⑦ fix 1 (previously `test_quirk_string_plus_numeric_is_
    histogram_not_bar`, which encoded bug #1): a high-cardinality string
    column (≥20 uniques → type 'string') plus ONE numeric now reaches the
    string+numeric → bar branch, moved before the 1-numeric histogram
    fallback. Old pin asserted 'histogram' (dead branch); now asserts the
    AGENTS.md-documented 'bar'."""
    df = pd.DataFrame({"s": [f"s{i}" for i in range(25)], "n": range(25)})
    assert trace_type(recommend_chart(df)) == "bar"


def test_string_branch_does_not_shadow_prior_branches():
    """Regression for the reorder: the string+numeric branch sits BELOW
    the temporal / categorical / multi-numeric branches, so those keep
    priority when a high-cardinality string column is also present."""
    # temporal + numeric + string → line (branch 1 wins)
    df = pd.DataFrame(
        {"dt": pd.date_range("2024-01-01", periods=25), "n": range(25),
         "s": [f"s{i}" for i in range(25)]}
    )
    assert trace_type(recommend_chart(df)) == "scatter"  # px.line → scatter trace
    # categorical + numeric + string → pie/bar (branch 2 wins)
    df = pd.DataFrame(
        {"c": ["a", "b", "c"] * 8 + ["a", "b"], "n": range(26),
         "s": [f"s{i}" for i in range(26)]}
    )
    assert trace_type(recommend_chart(df)) == "pie"
    # 2 numerics + string → scatter (branch 3 wins over bar)
    df = pd.DataFrame(
        {"a": range(25), "b": [x * x for x in range(25)],
         "s": [f"s{i}" for i in range(25)]}
    )
    assert trace_type(recommend_chart(df)) == "scatter"


def test_quirk_pie_slices_are_per_row_not_aggregated():
    """px.pie(names=..., values=...) does not aggregate: a 6-category
    frame with 12 rows renders 12 slices (duplicate labels), not 6.
    Characterizes the pie path a user actually gets on raw query rows."""
    df = pd.DataFrame({"c": ["a", "b", "c", "d", "e", "f"] * 2, "n": range(12)})
    fig = recommend_chart(df)
    assert fig.data[0].type == "pie"
    assert len(fig.data[0].labels) == len(df)
    assert len(fig.data[0].values) == len(df)


# ---------------------------------------------------------------------------
# render_chart — explicit chart_type dispatch
# ---------------------------------------------------------------------------


def _frame_for(chart_type: str) -> pd.DataFrame:
    if chart_type == "line":
        return pd.DataFrame({"dt": pd.date_range("2024-01-01", periods=10), "n": range(10)})
    if chart_type in ("bar", "pie"):
        return pd.DataFrame({"c": ["a", "b"] * 5, "n": range(10)})
    if chart_type in ("scatter", "heatmap"):
        return pd.DataFrame({"a": range(5), "b": [x * x for x in range(5)]})
    return pd.DataFrame({"n": range(5)})  # histogram


@pytest.mark.parametrize(
    "chart_type,expected",
    [
        ("line", "scatter"),     # px.line → scatter trace
        ("bar", "bar"),
        ("scatter", "scatter"),
        ("histogram", "histogram"),
        ("pie", "pie"),
        ("heatmap", "heatmap"),  # px.imshow of the correlation matrix
    ],
)
def test_render_chart_branches(chart_type, expected):
    assert trace_type(render_chart(_frame_for(chart_type), chart_type)) == expected


def test_render_heatmap_uses_correlation_matrix():
    """heatmap path requires ≥2 numeric columns; the rendered heatmap is
    the correlation matrix of ALL numeric columns (here 2×2)."""
    df = pd.DataFrame({"a": range(5), "b": [x * x for x in range(5)]})
    fig = render_chart(df, "heatmap")
    assert fig.data[0].type == "heatmap"
    assert list(fig.data[0].x) == ["a", "b"]
    assert list(fig.data[0].y) == ["a", "b"]


def test_render_insufficient_types_returns_none():
    """Requested chart types that the frame can't support → None."""
    numeric_only = pd.DataFrame({"n": range(5)})
    cat_only = pd.DataFrame({"c": ["a", "b"]})
    assert render_chart(numeric_only, "pie") is None        # no categorical
    assert render_chart(numeric_only, "bar") is None        # no categorical
    assert render_chart(numeric_only, "heatmap") is None    # only 1 numeric
    assert render_chart(cat_only, "line") is None           # no temporal/numeric
    assert render_chart(numeric_only, "scatter") is None    # needs 2 numerics


def test_render_unknown_chart_type_returns_none():
    assert render_chart(pd.DataFrame({"n": range(5)}), "sankey") is None
