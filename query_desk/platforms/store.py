"""Convenience resolvers used by plugins to look up a registered platform connection.

The plugin wrappers call into this module because the agent router can't easily
inject the ConversationStore instance, and there's only one way to find a
connection: by name via ConversationStore.
"""

from __future__ import annotations

from threading import local
from typing import Any

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformError

# Thread-local ConversationStore reference. Plugins set this once at session
# start (in app.py) via `set_active_store(store)`. This avoids a circular
# import between platforms/ and the plugin registry, and keeps the resolver
# decoupled from streamlit.
_state = local()


def set_active_store(store: Any) -> None:
    """Register the active ConversationStore for platform lookups."""
    _state.store = store


def get_active_store() -> Any | None:
    return getattr(_state, "store", None)


def resolve_connection(
    name: str, *, platform: str | None = None
) -> PlatformConnection:
    """Find a registered PlatformConnection by name.

    If `platform` is supplied, the connection's platform must match exactly.
    Raises PlatformError if the store isn't set, the connection is missing,
    or the platform doesn't match.
    """
    store = get_active_store()
    if store is None:
        raise PlatformError(
            "Platform store not initialized. "
            "Call `query_desk.platforms.store.set_active_store(store)` at session start."
        )
    conn = store.get_platform_connection(name)
    if conn is None:
        raise PlatformError(
            f"No platform connection named '{name}'. "
            "Add one in the Data → Platforms panel."
        )
    if platform and conn.platform != platform:
        raise PlatformError(
            f"Connection '{name}' is a {conn.platform} connection, "
            f"but a {platform} call was attempted."
        )
    return conn
