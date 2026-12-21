"""Tests for `platforms/connectors/hubspot.py` — HubSpot connector."""

from __future__ import annotations

import json

import pandas as pd
import pytest
import responses as responses_lib

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformError
from query_desk.platforms.connectors.hubspot import HubSpotConnector


def _hs(token="hs-token"):
    return HubSpotConnector(
        PlatformConnection(
            name="hs-main", platform="hubspot", auth_kind="bearer",
            extra={"token": token},
        )
    )


def _json_body(d):
    return json.dumps(d)


class TestHubSpotWhoami:
    @responses_lib.activate
    def test_whoami(self):
        responses_lib.add(
            responses_lib.GET,
            "https://api.hubapi.com/crm/v3/owners/",
            json={"results": [{"id": "1", "email": "alice@hub"}], "paging": None},
            status=200,
        )
        info = _hs().whoami()
        assert info["platform"] == "hubspot"
        assert info["first_owner"] == "alice@hub"


class TestHubSpotList:
    def test_list_objects(self):
        objs = _hs().list_objects()
        names = [o["name"] for o in objs]
        assert "deals" in names
        assert "contacts" in names


class TestHubSpotQuery:
    @responses_lib.activate
    def test_query_single_page(self):
        responses_lib.add(
            responses_lib.POST,
            "https://api.hubapi.com/crm/v3/objects/deals/search",
            json={
                "results": [
                    {
                        "id": "1",
                        "properties": {"dealname": "Acme", "amount": "1000"},
                        "createdAt": "2024-01-01",
                    }
                ],
                "paging": None,
            },
            status=200,
        )
        spec = json.dumps({"object": "deals", "filter_groups": [], "limit": 10})
        df = _hs().query(spec)
        assert len(df) == 1
        # properties dict should be flattened
        assert "dealname" in df.columns
        assert df.iloc[0]["dealname"] == "Acme"

    @responses_lib.activate
    def test_query_paginates_with_after_cursor(self):
        responses_lib.add(
            responses_lib.POST,
            "https://api.hubapi.com/crm/v3/objects/deals/search",
            json={
                "results": [{"id": "1", "properties": {"dealname": "A"}}],
                "paging": {"next": {"after": "abc123"}},
            },
            status=200,
        )
        responses_lib.add(
            responses_lib.POST,
            "https://api.hubapi.com/crm/v3/objects/deals/search",
            json={
                "results": [{"id": "2", "properties": {"dealname": "B"}}],
                "paging": None,
            },
            status=200,
        )
        df = _hs().query(json.dumps({"object": "deals", "limit": 10}), max_pages=5)
        assert df["dealname"].tolist() == ["A", "B"]


class TestHubSpotCRUD:
    @responses_lib.activate
    def test_create(self):
        responses_lib.add(
            responses_lib.POST,
            "https://api.hubapi.com/crm/v3/objects/deals",
            json={"id": "999", "properties": {"dealname": "X"}},
            status=201,
        )
        result = _hs().create("deals", {"dealname": "X"})
        assert result["success"] is True
        assert result["id"] == "999"
        assert result["_audit"]["field_names"] == ["dealname"]

    @responses_lib.activate
    def test_update(self):
        responses_lib.add(
            responses_lib.PATCH,
            "https://api.hubapi.com/crm/v3/objects/deals/999",
            json={"id": "999"},
            status=200,
        )
        result = _hs().update("deals", "999", {"dealname": "Y"})
        assert result["success"] is True
        assert result["updated_fields"] == ["dealname"]

    @responses_lib.activate
    def test_delete(self):
        responses_lib.add(
            responses_lib.DELETE,
            "https://api.hubapi.com/crm/v3/objects/deals/999",
            status=204,
        )
        result = _hs().delete("deals", "999")
        assert result["success"] is True
        assert result["deleted"] is True


class TestHubSpotEdgeCases:
    def test_query_invalid_json(self):
        with pytest.raises(PlatformError, match="JSON"):
            _hs().query("not json at all {")

    def test_query_missing_object(self):
        with pytest.raises(PlatformError, match="object"):
            _hs().query(json.dumps({"filter_groups": []}))
