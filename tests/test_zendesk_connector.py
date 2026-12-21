"""Tests for `platforms/connectors/zendesk.py` — Zendesk connector."""

from __future__ import annotations

import base64

import pandas as pd
import pytest
import responses as responses_lib

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformError
from query_desk.platforms.connectors.zendesk import ZendeskConnector


def _zd():
    return ZendeskConnector(
        PlatformConnection(
            name="zd-prod", platform="zendesk",
            auth_kind="basic",
            extra={"email": "alice@acme.com", "subdomain": "acme", "token": "zd-tok"},
        )
    )


class TestZendeskAuth:
    def test_basic_auth_header_encoded(self):
        zd = _zd()
        headers = zd._authorization_header()
        assert "Authorization" in headers
        auth_value = headers["Authorization"]
        assert auth_value.startswith("Basic ")
        decoded = base64.b64decode(auth_value.split(" ", 1)[1]).decode("utf-8")
        # Zendesk expects "<email>/token" as user
        assert decoded == "alice@acme.com/token:zd-tok"

    def test_basic_user_helper(self):
        assert _zd()._basic_auth_user() == "alice@acme.com/token"

    def test_basic_password_helper(self):
        assert _zd()._basic_auth_password() == "zd-tok"


class TestZendeskUrl:
    def test_base_url_uses_subdomain(self):
        assert _zd()._base_url() == "https://acme.zendesk.com"

    def test_missing_subdomain_raises(self):
        zd = ZendeskConnector(
            PlatformConnection(
                name="bad", platform="zendesk", auth_kind="basic",
                extra={"email": "x@y", "token": "t"},  # no subdomain
            )
        )
        with pytest.raises(PlatformError, match="subdomain"):
            zd._base_url()


class TestZendeskWhoami:
    @responses_lib.activate
    def test_whoami_returns_user(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.zendesk.com/api/v2/users/me.json",
            json={"user": {"id": 1, "name": "Alice", "email": "alice@acme.com", "role": "admin"}},
            status=200,
        )
        info = _zd().whoami()
        assert info["email"] == "alice@acme.com"
        assert info["role"] == "admin"


class TestZendeskQuery:
    @responses_lib.activate
    def test_query_returns_results(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.zendesk.com/api/v2/search.json",
            json={
                "results": [
                    {"id": 1, "subject": "Login broken", "status": "open"},
                    {"id": 2, "subject": "Slow page", "status": "open"},
                ],
                "next_page": None,
            },
            status=200,
        )
        df = _zd().query("type:ticket status:open")
        assert len(df) == 2
        assert df.iloc[0]["subject"] == "Login broken"


class TestZendeskCRUD:
    @responses_lib.activate
    def test_create_ticket(self):
        responses_lib.add(
            responses_lib.POST,
            "https://acme.zendesk.com/api/v2/tickets.json",
            json={"ticket": {"id": 12345, "subject": "Billing"}},
            status=201,
        )
        result = _zd().create("tickets", {"subject": "Billing"})
        assert result["success"] is True
        assert result["id"] == 12345
        assert result["_audit"]["field_names"] == ["subject"]

    @responses_lib.activate
    def test_update_ticket(self):
        responses_lib.add(
            responses_lib.PUT,
            "https://acme.zendesk.com/api/v2/tickets/12345.json",
            json={"ticket": {"id": 12345, "status": "solved"}},
            status=200,
        )
        result = _zd().update("tickets", "12345", {"status": "solved"})
        assert result["success"] is True

    @responses_lib.activate
    def test_delete_ticket(self):
        responses_lib.add(
            responses_lib.DELETE,
            "https://acme.zendesk.com/api/v2/tickets/12345.json",
            status=204,
        )
        result = _zd().delete("tickets", "12345")
        assert result["success"] is True
        assert result["deleted"] is True


class TestZendeskAuthKindOverride:
    def test_auth_kind_defaults_to_basic(self):
        conn = PlatformConnection(
            name="zd-default", platform="zendesk",
            extra={"email": "x@y", "subdomain": "x", "token": "t"},
        )
        # Default auth_kind is "access_token"; connector must switch it
        ZendeskConnector(conn)
        assert conn.auth_kind == "basic"
