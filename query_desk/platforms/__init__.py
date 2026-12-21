"""Platform connectors and shared helpers for non-SQL data sources.

A platform connector is a Python class that wraps an HTTP API (Salesforce,
HubSpot, Zendesk, Stripe, ...) and exposes a uniform `query / create /
update / delete / whoami / list_objects / describe` interface.

Tokens live in the OS keyring under the `querydesk/platforms` service; the
DuckDB-side `PlatformConnection` model only stores the keyring key, never
the token itself.

`query_desk.platforms.connectors` — concrete per-platform implementations.
`query_desk.platforms.base`       — abstract base + shared helpers.
`query_desk.platforms.store`      — convenience resolvers used by plugins.
"""

from __future__ import annotations

from query_desk.platforms.base import (
    PlatformConnector,
    PlatformError,
    _platform_keyring_get,  # re-exported for plugins that need direct token access
)

__all__ = [
    "PlatformConnector",
    "PlatformError",
]
