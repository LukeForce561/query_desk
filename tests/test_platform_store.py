"""Tests for the platform_connections DuckDB table + CRUD on ConversationStore.

Keyring calls are monkeypatched so tests don't touch the OS keychain.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from query_desk.models import PlatformConnection


class TestPlatformConnectionCRUD:
    def test_save_and_get(self, tmp_store):
        conn = PlatformConnection(name="sf-prod", platform="salesforce")
        with patch("query_desk.db._platform_keyring_set", return_value=True):
            saved = tmp_store.save_platform_connection(conn, token="tok-123")
        assert saved.secret_key != ""
        loaded = tmp_store.get_platform_connection("sf-prod")
        assert loaded is not None
        assert loaded.platform == "salesforce"
        assert loaded.name == "sf-prod"

    def test_save_updates_existing(self, tmp_store):
        with patch("query_desk.db._platform_keyring_set", return_value=True):
            tmp_store.save_platform_connection(
                PlatformConnection(name="sf-prod", platform="salesforce"),
                token="tok-123",
            )
            tmp_store.save_platform_connection(
                PlatformConnection(
                    name="sf-prod", platform="salesforce", instance_url="https://new.my.salesforce.com"
                ),
                token="tok-456",
            )
        loaded = tmp_store.get_platform_connection("sf-prod")
        assert loaded.instance_url == "https://new.my.salesforce.com"

    def test_save_falls_back_to_extra_when_keyring_unavailable(self, tmp_store):
        with patch("query_desk.db._platform_keyring_set", return_value=False):
            saved = tmp_store.save_platform_connection(
                PlatformConnection(name="sf-prod", platform="salesforce"),
                token="plain-token",
            )
        # secret_key should be empty because keyring unavailable; token stashed in extra
        assert saved.secret_key == ""
        assert saved.extra.get("token") == "plain-token"

    def test_list(self, tmp_store):
        with patch("query_desk.db._platform_keyring_set", return_value=True):
            tmp_store.save_platform_connection(
                PlatformConnection(name="sf-prod", platform="salesforce"), token="t1"
            )
            tmp_store.save_platform_connection(
                PlatformConnection(name="hubspot-main", platform="hubspot"), token="t2"
            )
        conns = tmp_store.list_platform_connections()
        names = [c.name for c in conns]
        assert "sf-prod" in names
        assert "hubspot-main" in names
        # Sorted by platform, name
        assert conns == sorted(conns, key=lambda c: (c.platform, c.name))

    def test_get_by_id(self, tmp_store):
        with patch("query_desk.db._platform_keyring_set", return_value=True):
            saved = tmp_store.save_platform_connection(
                PlatformConnection(name="sf-prod", platform="salesforce"), token="tok"
            )
        loaded = tmp_store.get_platform_connection_by_id(saved.id)
        assert loaded is not None
        assert loaded.name == "sf-prod"

    def test_get_missing_returns_none(self, tmp_store):
        assert tmp_store.get_platform_connection("nonexistent") is None
        assert tmp_store.get_platform_connection_by_id("nonexistent") is None

    def test_delete(self, tmp_store):
        with patch("query_desk.db._platform_keyring_set", return_value=True), \
             patch("query_desk.db._platform_keyring_delete", return_value=True) as mock_del:
            saved = tmp_store.save_platform_connection(
                PlatformConnection(name="sf-prod", platform="salesforce"), token="tok"
            )
            assert tmp_store.delete_platform_connection(saved.id) is True
        # keyring_delete should have been called
        assert mock_del.called
        # And the connection is gone
        assert tmp_store.get_platform_connection("sf-prod") is None

    def test_delete_missing(self, tmp_store):
        assert tmp_store.delete_platform_connection("nonexistent-id") is False

    def test_extra_roundtrips(self, tmp_store):
        with patch("query_desk.db._platform_keyring_set", return_value=True):
            tmp_store.save_platform_connection(
                PlatformConnection(
                    name="hubspot-main",
                    platform="hubspot",
                    extra={"portal_id": "12345", "subdomain": "acme"},
                ),
                token="t",
            )
        loaded = tmp_store.get_platform_connection("hubspot-main")
        assert loaded.extra["portal_id"] == "12345"
        assert loaded.extra["subdomain"] == "acme"


class TestPlatformStoreResolver:
    def test_resolve_connection_finds_registered(self, tmp_store):
        from query_desk.platforms.store import resolve_connection, set_active_store

        set_active_store(tmp_store)
        with patch("query_desk.db._platform_keyring_set", return_value=True):
            tmp_store.save_platform_connection(
                PlatformConnection(name="sf-prod", platform="salesforce"),
                token="t",
            )
        conn = resolve_connection("sf-prod", platform="salesforce")
        assert conn.name == "sf-prod"

    def test_resolve_connection_wrong_platform(self, tmp_store):
        from query_desk.platforms.base import PlatformError
        from query_desk.platforms.store import resolve_connection, set_active_store

        set_active_store(tmp_store)
        with patch("query_desk.db._platform_keyring_set", return_value=True):
            tmp_store.save_platform_connection(
                PlatformConnection(name="sf-prod", platform="salesforce"),
                token="t",
            )
        with pytest.raises(PlatformError, match="is a salesforce"):
            resolve_connection("sf-prod", platform="hubspot")

    def test_resolve_connection_missing(self, tmp_store):
        from query_desk.platforms.base import PlatformError
        from query_desk.platforms.store import resolve_connection, set_active_store

        set_active_store(tmp_store)
        with pytest.raises(PlatformError, match="No platform connection"):
            resolve_connection("nope", platform="salesforce")

    def test_resolve_without_store_raises(self):
        from query_desk.platforms.base import PlatformError
        from query_desk.platforms.store import resolve_connection, set_active_store

        set_active_store(None)
        with pytest.raises(PlatformError, match="not initialized"):
            resolve_connection("x")
