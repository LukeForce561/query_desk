"""Button taxonomy helpers for consistent Streamlit UI.

Enforces a 4-role model:
    primary()  — exactly one per form/panel; the action that completes the task
    secondary() — supporting actions (edit, toggle, refresh, compare, retry)
    danger()   — destructive triggers AND their confirms; 🗑️ prefix + warning
    icon()     — compact actions in dense list rows; help= required

Using these helpers ensures the rules are enforced by construction rather than
relying on developers to remember which `type=` to set and whether to set
`help=`. The danger() style relies on the 🗑️ glyph and a surrounding
st.warning() block for visual emphasis — subtle, consistent with the dark
theme, and no custom CSS required.
"""

from __future__ import annotations

from typing import Any

import streamlit as st


def primary(label: str, key: str, **kw: Any) -> bool:
    """Forward-style action: exactly one per form/panel."""
    return st.button(label, key=key, type="primary", use_container_width=True, **kw)


def secondary(label: str, key: str, **kw: Any) -> bool:
    """Supporting action: edit, toggle, refresh, compare, cancel, retry."""
    return st.button(label, key=key, type="secondary", use_container_width=True, **kw)


def danger(label: str, key: str, *, help: str | None = None, **kw: Any) -> bool:
    """Destructive action: delete, clear, drop, remove.

    Convention: always use inside a st.warning() block. The label should
    start with 🗑️ and be phrased as an action confirmation
    (e.g. "🗑️ Yes, delete"). The button is secondary-typed (not primary) —
    the "I'm about to destroy something" intent is conveyed by context and
    emoji, not by visual prominence.
    """
    if not label.startswith("🗑") and not label.startswith("⚠"):
        label = f"🗑️ {label}"
    return st.button(
        label,
        key=key,
        type="secondary",
        use_container_width=True,
        help=help,
        **kw,
    )


def icon(glyph: str, key: str, *, help: str | None = None, **kw: Any) -> bool:
    """Compact action in a dense list row. `help` is required (non-None).

    Pass `help=""` if you want an icon with no tooltip; pass nothing to
    get a clear ValueError instead of a silent UI bug.
    """
    if help is None:
        raise ValueError(f"icon_button {key!r} requires help= text")
    kw.setdefault("use_container_width", False)
    return st.button(glyph, key=key, help=help, **kw)


def form_primary(label: str, **kw: Any) -> bool:
    """Primary form-submit button."""
    return st.form_submit_button(label, type="primary", use_container_width=True, **kw)


def form_secondary(label: str, **kw: Any) -> bool:
    """Secondary form-submit button."""
    return st.form_submit_button(label, type="secondary", use_container_width=True, **kw)
