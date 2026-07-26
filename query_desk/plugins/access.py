"""Plugin access control — global + per-conversation enable/disable.

Decides whether a plugin call should be allowed at dispatch time. Lives
as a separate module so:

    1. The agent router's plugin-dispatch path is the single chokepoint.
    2. The logic is testable without involving streamlit / sidebar.
    3. Persistence, UI toggles, and dispatcher use the same vocabulary.

Resolution rules (highest priority first):

    1. Per-conversation override — session_state["plugin_overrides"][conv_id][name]
       absent    → fall through
       True      → enabled
       False     → disabled

    2. Global default — stored in DuckDB plugin_settings table.
       Missing row → defaults to enabled (so newly added builtins are on
                      until the user disables them).
       explicit    → use stored value.

    3. Hard kill switch — an unknown plugin (not in registry) is always
       disabled (defensive — protects against typos in agent wiring).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class AccessDecision:
    enabled: bool
    source: str  # "override_true", "override_false", "global_default_true",
                 # "global_default_false", "default_true", "unknown_plugin"


# Defaults — used when no settings row exists
DEFAULT_GLOBAL_ENABLED = True


def is_enabled(
    plugin_name: str,
    *,
    registered: Iterable[str],
    global_settings: dict[str, bool],
    overrides: dict[str, dict[str, bool]] | None,
    conversation_id: str | None,
) -> bool:
    """Pure decision function — returns the effective enablement.

    See module docstring for resolution rules.
    """
    return _decide(
        plugin_name,
        registered=set(registered),
        global_settings=global_settings,
        overrides=overrides,
        conversation_id=conversation_id,
    ).enabled


def decide(
    plugin_name: str,
    *,
    registered: Iterable[str],
    global_settings: dict[str, bool],
    overrides: dict[str, dict[str, bool]] | None,
    conversation_id: str | None,
) -> AccessDecision:
    """Return the full AccessDecision (enabled + provenance) for diagnostics."""
    return _decide(
        plugin_name,
        registered=set(registered),
        global_settings=global_settings,
        overrides=overrides,
        conversation_id=conversation_id,
    )


def _decide(
    plugin_name: str,
    *,
    registered: set[str],
    global_settings: dict[str, bool],
    overrides: dict[str, dict[str, bool]] | None,
    conversation_id: str | None,
) -> AccessDecision:
    # Step 3: unknown plugin → blocked
    if plugin_name not in registered:
        return AccessDecision(False, "unknown_plugin")

    # Step 1: per-conversation override
    if overrides is not None and conversation_id is not None:
        per_conv = overrides.get(conversation_id)
        if per_conv is not None and plugin_name in per_conv:
            return AccessDecision(
                bool(per_conv[plugin_name]),
                "override_true" if per_conv[plugin_name] else "override_false",
            )

    # Step 2: global default
    if plugin_name in global_settings:
        return AccessDecision(
            bool(global_settings[plugin_name]),
            "global_default_true" if global_settings[plugin_name] else "global_default_false",
        )

    # Fallback: default-on for known plugins
    return AccessDecision(DEFAULT_GLOBAL_ENABLED, "default_true")
