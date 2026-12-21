"""Tests for `platforms/base.py` — the abstract `PlatformConnector` base class.

Covers:
    - _token() resolution order (keyring → extra fallback → error)
    - _paginate() with mock HTTP and cursor-style URL extraction
    - _mask_pii() with mixed PII / non-PII columns
    - _flatten_relationship_columns()
    - _audit_write() shape
"""

from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest
import responses as responses_lib

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformConnector, PlatformError


def _make_conn(**overrides):
    defaults = dict(
        name="test-sf",
        platform="salesforce",
        instance_url="https://example.my.salesforce.com",
        api_version="v60.0",
        auth_kind="access_token",
        secret_key="platforms/salesforce/abc-123",
        extra={"token": "test-token"},
    )
    defaults.update(overrides)
    return PlatformConnection(**defaults)


class _DummyConnector(PlatformConnector):
    """Minimal concrete subclass for exercising the base class."""

    platform = "salesforce"

    def whoami(self):
        return {"username": "u"}

    def list_objects(self):
        return []

    def describe(self, object_name):
        return {"object": object_name}

    def query(self, expr, *, max_pages=10):
        return pd.DataFrame()

    def create(self, object_name, fields):
        return {"success": True, "id": "001", "object": object_name}

    def update(self, object_name, record_id, fields):
        return {"success": True, "id": record_id, "object": object_name}

    def delete(self, object_name, record_id):
        return {"success": True, "id": record_id, "deleted": True}


class TestTokenResolution:
    def test_keyring_takes_priority(self):
        conn = _make_conn(extra={"token": "extra-token"})
        with patch("query_desk.platforms.base._platform_keyring_get", return_value="keyring-token"):
            sf = _DummyConnector(conn)
            assert sf._token() == "keyring-token"

    def test_falls_back_to_extra(self):
        conn = _make_conn(secret_key="", extra={"token": "extra-token"})
        with patch("query_desk.platforms.base._platform_keyring_get", return_value=None):
            sf = _DummyConnector(conn)
            assert sf._token() == "extra-token"

    def test_raises_when_no_token(self):
        conn = _make_conn(secret_key="", extra={})
        with patch("query_desk.platforms.base._platform_keyring_get", return_value=None):
            sf = _DummyConnector(conn)
            with pytest.raises(PlatformError, match="No token stored"):
                sf._token()

    def test_empty_string_keyring_falls_through(self):
        conn = _make_conn(secret_key="platforms/salesforce/x", extra={"token": "extra"})
        # Keyring returns None (treating empty string as no token)
        with patch("query_desk.platforms.base._platform_keyring_get", return_value=None):
            sf = _DummyConnector(conn)
            assert sf._token() == "extra"


class TestPagination:
    def test_single_page(self):
        conn = _make_conn()
        with responses_lib.RequestsMock() as rmock:
            rmock.add(
                responses_lib.GET,
                "https://example.my.salesforce.com/services/data/v60.0/query",
                json={"records": [{"Id": "1"}, {"Id": "2"}], "done": True},
                status=200,
            )
            sf = _DummyConnector(conn)
            records = sf._paginate(
                first_call=lambda: sf._request(
                    "GET", "/services/data/v60.0/query", params={"q": "SELECT Id"}
                ),
                next_extractor=lambda d: d.get("nextRecordsUrl"),
            )
        assert len(records) == 2
        assert records[0]["Id"] == "1"

    def test_multi_page_cursor(self):
        conn = _make_conn()
        with responses_lib.RequestsMock() as rmock:
            rmock.add(
                responses_lib.GET,
                "https://example.my.salesforce.com/services/data/v60.0/query",
                json={
                    "records": [{"Id": "1"}, {"Id": "2"}],
                    "nextRecordsUrl": "/services/data/v60.0/query/01g",
                    "done": False,
                },
                status=200,
            )
            rmock.add(
                responses_lib.GET,
                "https://example.my.salesforce.com/services/data/v60.0/query/01g",
                json={"records": [{"Id": "3"}], "done": True},
                status=200,
            )
            sf = _DummyConnector(conn)
            records = sf._paginate(
                first_call=lambda: sf._request(
                    "GET", "/services/data/v60.0/query", params={"q": "SELECT Id"}
                ),
                next_extractor=lambda d: d.get("nextRecordsUrl"),
            )
            # Assert inside the context — call counter is finalised on __exit__
            assert [r["Id"] for r in records] == ["1", "2", "3"]
            assert len(rmock.calls) == 2

    def test_stops_at_max_pages(self):
        conn = _make_conn()
        with responses_lib.RequestsMock(assert_all_requests_are_fired=False) as rmock:
            for i in range(3):
                rmock.add(
                    responses_lib.GET,
                    "https://example.my.salesforce.com/services/data/v60.0/query",
                    json={
                        "records": [{"Id": str(i)}],
                        "nextRecordsUrl": "/services/data/v60.0/query",
                        "done": False,
                    },
                    status=200,
                )
            rmock.add(
                responses_lib.GET,
                "https://example.my.salesforce.com/services/data/v60.0/query",
                json={"records": [], "done": True},
                status=200,
            )
            sf = _DummyConnector(conn)
            records = sf._paginate(
                first_call=lambda: sf._request(
                    "GET", "/services/data/v60.0/query", params={"q": "SELECT Id"}
                ),
                next_extractor=lambda d: d.get("nextRecordsUrl"),
                max_pages=3,
            )
            assert len(records) == 3
            assert len(rmock.calls) == 3


class TestPiiMasking:
    def test_no_pii_passes_through(self):
        df = pd.DataFrame({"id": [1, 2], "name": ["A", "B"]})
        sf = _DummyConnector(_make_conn())
        result = sf._mask_pii(df)
        assert result.equals(df)

    def test_email_column_masked(self):
        df = pd.DataFrame(
            {"Id": [1, 2], "Email": ["a@x.com", "b@x.com"], "Phone": ["555-1", "555-2"]}
        )
        sf = _DummyConnector(_make_conn())
        masked = sf._mask_pii(df)
        # Email and Phone should now be '***'
        assert (masked["Email"] == "***").all()
        assert (masked["Phone"] == "***").all()
        assert masked["Id"].tolist() == [1, 2]

    def test_empty_df(self):
        sf = _DummyConnector(_make_conn())
        assert sf._mask_pii(pd.DataFrame()).empty


class TestRelationshipFlattening:
    def test_flattens_nested_dict(self):
        df = pd.DataFrame(
            {
                "Id": ["001", "002"],
                "Owner": [
                    {"attributes": {"type": "User"}, "Name": "Alice", "Id": "005A"},
                    {"attributes": {"type": "User"}, "Name": "Bob", "Id": "005B"},
                ],
            }
        )
        sf = _DummyConnector(_make_conn())
        flat = sf._flatten_relationship_columns(df)
        assert "Owner.Name" in flat.columns
        assert flat["Owner.Name"].tolist() == ["Alice", "Bob"]
        assert "attributes" not in flat["Owner.Name"].tolist()
        assert "Owner" not in flat.columns

    def test_passthrough_for_simple_values(self):
        df = pd.DataFrame({"Id": ["1", "2"], "Name": ["A", "B"]})
        sf = _DummyConnector(_make_conn())
        flat = sf._flatten_relationship_columns(df)
        assert flat.equals(df)


class TestAuditWriteShape:
    def test_shape(self):
        sf = _DummyConnector(_make_conn())
        audit = sf._audit_write(
            action="create",
            object_name="Account",
            record_id="001",
            field_names=["Name", "Industry"],
            success=True,
            error=None,
        )
        assert audit["action"] == "create"
        assert audit["object"] == "Account"
        assert audit["record_id"] == "001"
        assert audit["field_names"] == ["Name", "Industry"]
        assert audit["success"] is True
        assert audit["platform"] == "salesforce"
        assert audit["connection"] == "test-sf"
        assert audit["error"] is None
