"""Lightweight DataFrame comparison helpers."""

from __future__ import annotations

import pandas as pd

MAX_SAMPLE_ROWS = 1000


def diff_dataframes(
    df_a: pd.DataFrame,
    df_b: pd.DataFrame,
    name_a: str = "A",
    name_b: str = "B",
) -> dict:
    """Return a structural + numeric + sample diff of two DataFrames."""
    info = {
        "name_a": name_a,
        "name_b": name_b,
        "shape_a": df_a.shape,
        "shape_b": df_b.shape,
        "columns_a": list(df_a.columns),
        "columns_b": list(df_b.columns),
        "common_columns": list(df_a.columns.intersection(df_b.columns)),
        "only_in_a": list(df_a.columns.difference(df_b.columns)),
        "only_in_b": list(df_b.columns.difference(df_a.columns)),
        "numeric_summary": {},
        "row_sample_diff": None,
    }

    numeric_cols = [
        c
        for c in info["common_columns"]
        if pd.api.types.is_numeric_dtype(df_a[c]) and pd.api.types.is_numeric_dtype(df_b[c])
    ]
    for col in numeric_cols:
        info["numeric_summary"][col] = {
            "sum_a": float(df_a[col].sum()),
            "sum_b": float(df_b[col].sum()),
            "mean_a": float(df_a[col].mean()),
            "mean_b": float(df_b[col].mean()),
            "diff_sum": float(df_a[col].sum() - df_b[col].sum()),
            "diff_mean": float(df_a[col].mean() - df_b[col].mean()),
        }

    # If schemas are identical, compute a row-level sample diff using sorted values.
    if (
        list(df_a.columns) == list(df_b.columns)
        and len(df_a) <= MAX_SAMPLE_ROWS
        and len(df_b) <= MAX_SAMPLE_ROWS
    ):
        try:
            merged = df_a.merge(df_b, how="outer", indicator=True, on=list(df_a.columns))
            info["row_sample_diff"] = {
                "left_only": int((merged["_merge"] == "left_only").sum()),
                "right_only": int((merged["_merge"] == "right_only").sum()),
                "both": int((merged["_merge"] == "both").sum()),
            }
        except Exception:
            # Some types (e.g., nested lists) may fail merge; ignore.
            pass

    return info


def format_diff_summary(diff: dict) -> str:
    """Render a diff summary as Markdown."""
    lines = [
        f"**{diff['name_a']}**: {diff['shape_a'][0]:,} rows × {diff['shape_a'][1]} cols",
        f"**{diff['name_b']}**: {diff['shape_b'][0]:,} rows × {diff['shape_b'][1]} cols",
    ]
    if diff["only_in_a"]:
        lines.append(f"Columns only in **{diff['name_a']}**: {', '.join(diff['only_in_a'])}")
    if diff["only_in_b"]:
        lines.append(f"Columns only in **{diff['name_b']}**: {', '.join(diff['only_in_b'])}")
    if diff["row_sample_diff"]:
        rd = diff["row_sample_diff"]
        lines.append(
            f"Row overlap: {rd['both']:,} identical, "
            f"{rd['left_only']:,} only in {diff['name_a']}, "
            f"{rd['right_only']:,} only in {diff['name_b']}"
        )
    if diff["numeric_summary"]:
        lines.append("\n**Numeric deltas**")
        for col, vals in diff["numeric_summary"].items():
            lines.append(
                f"- `{col}`: Δ sum {vals['diff_sum']:,.2f}, "
                f"{diff['name_a']} mean {vals['mean_a']:,.2f} vs {diff['name_b']} mean {vals['mean_b']:,.2f}"
            )
    return "\n\n".join(lines)


def render_dataframe_diff_html(
    df_before: "pd.DataFrame",
    df_after: "pd.DataFrame",
    *,
    name_before: str = "before",
    name_after: str = "after",
) -> str:
    """Render a side-by-side HTML comparison table highlighting added/removed rows.

    Uses positional alignment (after the row labels) rather than a hash
    so the diff is meaningful even when index columns differ between the
    two frames. Added rows from ``df_after`` not present in ``df_before``
    are marked with ``data-diff-added``; missing rows get
    ``data-diff-removed``.

    Pure function — safe to call from tests with no Streamlit context.
    """
    if df_after is None or df_after.empty:
        return "<div class='data-diff-empty'>No data in result set.</div>"

    before_keys = (
        set(df_before.apply(lambda r: tuple(r.values), axis=1))
        if df_before is not None and not df_before.empty
        else set()
    )
    after_keys = set(df_after.apply(lambda r: tuple(r.values), axis=1))
    added_keys = after_keys - before_keys

    rows_html: list[str] = []
    for _, row in df_after.iterrows():
        key = tuple(row.values)
        css_class = "data-diff-added" if key in added_keys else ""
        cells = "".join(f"<td>{_escape(val)}</td>" for val in row.values)
        rows_html.append(f"<tr class='{css_class}'>{cells}</tr>")

    if df_before is not None and not df_before.empty:
        before_keys_set = before_keys
        for _, row in df_before.iterrows():
            key = tuple(row.values)
            if key in after_keys:
                continue
            cells = "".join(f"<td>{_escape(val)}</td>" for val in row.values)
            rows_html.append(f"<tr class='data-diff-removed'>{cells}</tr>")
        _ = before_keys_set  # silence linters

    header_cells = "".join(f"<th>{_escape(c)}</th>" for c in df_after.columns)
    return (
        "<div style='overflow-x:auto;border:1px solid var(--border-default);"
        "border-radius:8px;max-width:820px;margin:8px auto;'>"
        "<table style='width:100%;border-collapse:collapse;font-size:12px;'>"
        f"<thead><tr style='background:var(--bg-sidebar);'>{header_cells}</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        f"</table><div style='padding:6px 10px;font-size:11px;color:var(--text-muted);'>"
        f"comparing {name_before} → {name_after} · "
        f"added: <span style='color:var(--success);'>{len(added_keys)}</span>"
        "</div></div>"
    )


def _escape(val) -> str:
    """HTML-escape a cell value while keeping numbers readable."""
    if val is None:
        return ""
    s = str(val)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
