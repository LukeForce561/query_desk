"""Tests for `platforms/connectors/salesforce.py` — the Salesforce connector.

Uses the `responses` library to mock the Salesforce REST API. Covers:
    - whoami / list_objects / describe
    - query (single + multi-page with nextRecordsUrl)
    - create / update / delete (HTTP 200 + 201 + 204 + error cases)
    - _flatten_relationship_columns integration
"""

from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest
import responses as responses_lib

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformError
from query_desk.platforms.connectors.salesforce import SalesforceConnector


def _make_sf_conn(**overrides):
    defaults = dict(
        name="sf-prod",
        platform="salesforce",
        instance_url="https://acme.my.salesforce.com",
        api_version="v60.0",
        auth_kind="access_token",
        secret_key="",
        extra={"token": "test-token"},
    )
    defaults.update(overrides)
    return PlatformConnection(**defaults)


def _sf(token="test-token"):
    return SalesforceConnector(_make_sf_conn(extra={"token": token}))


class TestWhoami:
    @responses_lib.activate
    def test_whoami_returns_user_info(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/chatter/users/me",
            json={"username": "alice@acme.com", "name": "Alice"},
            status=200,
        )
        info = _sf().whoami()
        assert info["username"] == "alice@acme.com"

    @responses_lib.activate
    def test_whoami_raises_on_401(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/chatter/users/me",
            json=[{"errorCode": "INVALID_SESSION_ID"}],
            status=401,
        )
        with pytest.raises(PlatformError, match="HTTP 401"):
            _sf().whoami()


class TestListObjects:
    @responses_lib.activate
    def test_filters_queryable(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/sobjects",
            json={
                "sobjects": [
                    {"name": "Account", "label": "Account", "queryable": True, "createable": True},
                    {"name": "ApexClass", "label": "Apex Class", "queryable": False},
                    {"name": "Contact", "label": "Contact", "queryable": True, "updateable": True},
                ]
            },
            status=200,
        )
        objs = _sf().list_objects()
        names = [o["name"] for o in objs]
        assert names == ["Account", "Contact"]


class TestDescribe:
    @responses_lib.activate
    def test_describe_returns_fields(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/sobjects/Account/describe",
            json={
                "label": "Account",
                "fields": [
                    {"name": "Name", "label": "Account Name", "type": "Text",
                     "createable": True, "updateable": True, "nillable": False},
                    {"name": "Industry", "label": "Industry", "type": "Picklist",
                     "createable": True, "updateable": True, "nillable": True},
                ],
            },
            status=200,
        )
        meta = _sf().describe("Account")
        assert meta["object"] == "Account"
        assert len(meta["fields"]) == 2
        assert meta["fields"][0]["name"] == "Name"


class TestQuery:
    @responses_lib.activate
    def test_query_single_page(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/query",
            json={
                "totalSize": 1,
                "records": [
                    {
                        "attributes": {"type": "Account", "url": "/services/data/v60.0/sobjects/Account/001"},
                        "Id": "001",
                        "Name": "Acme",
                    }
                ],
                "done": True,
            },
            status=200,
        )
        df = _sf().query("SELECT Id, Name FROM Account LIMIT 1")
        assert len(df) == 1
        assert df.iloc[0]["Name"] == "Acme"
        assert "attributes" not in df.columns

    @responses_lib.activate
    def test_query_paginates(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/query",
            json={
                "totalSize": 3,
                "records": [{"Id": "1"}, {"Id": "2"}],
                "nextRecordsUrl": "/services/data/v60.0/query/01g",
                "done": False,
            },
            status=200,
        )
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/query/01g",
            json={"records": [{"Id": "3"}], "done": True},
            status=200,
        )
        df = _sf().query("SELECT Id FROM Account")
        assert df["Id"].tolist() == ["1", "2", "3"]
        assert len(responses_lib.calls) == 2

    @responses_lib.activate
    def test_query_empty(self):
        responses_lib.add(
            responses_lib.GET,
            "https://acme.my.salesforce.com/services/data/v60.0/query",
            json={"totalSize": 0, "records": [], "done": True},
            status=200,
        )
        df = _sf().query("SELECT Id FROM Account WHERE FALSE")
        assert df.empty


class TestCreate:
    @responses_lib.activate
    def test_create_returns_id(self):
        responses_lib.add(
            responses_lib.POST,
            "https://acme.my.salesforce.com/services/data/v60.0/sobjects/Account",
            json={"id": "001Dn00000ABCDE", "success": True, "errors": []},
            status=201,
        )
        result = _sf().create("Account", {"Name": "Acme"})
        assert result["success"] is True
        assert result["id"] == "001Dn00000ABCDE"
        assert result["_audit"]["action"] == "create"
        assert result["_audit"]["field_names"] == ["Name"]

    @responses_lib.activate
    def test_create_failure_surfaces_errors(self):
        responses_lib.add(
            responses_lib.POST,
            "https://acme.my.salesforce.com/services/data/v60.0/sobjects/Account",
            json={"success": False, "errors": [{"message": "Required fields missing"}]},
            status=400,
        )
        with pytest.raises(PlatformError):
            _sf().create("Account", {})


class TestUpdate:
    @responses_lib.activate
    def test_update_returns_204(self):
        responses_lib.add(
            responses_lib.PATCH,
            "https://acme.my.salesforce.com/services/data/v60.0/sobjects/Account/001Dn00000ABCDE",
            status=204,
        )
        result = _sf().update("Account", "001Dn00000ABCDE", {"Industry": "Tech"})
        assert result["success"] is True
        assert result["updated_fields"] == ["Industry"]
        assert result["_audit"]["record_id"] == "001Dn00000ABCDE"


class TestDelete:
    @responses_lib.activate
    def test_delete_returns_204(self):
        responses_lib.add(
            responses_lib.DELETE,
            "https://acme.my.salesforce.com/services/data/v60.0/sobjects/Contact/003Dn00000XYZ",
            status=204,
        )
        result = _sf().delete("Contact", "003Dn00000XYZ")
        assert result["success"] is True
        assert result["deleted"] is True
        assert result["_audit"]["action"] == "delete"


class TestApiVersionDefault:
    def test_default_api_version_used_when_conn_unset(self):
        conn = _make_sf_conn(api_version=None)
        sf = SalesforceConnector(conn)
        assert sf._api_version == "v60.0"
