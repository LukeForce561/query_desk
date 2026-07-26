"""Tests for `platforms/connectors/stripe.py` — Stripe connector."""

from __future__ import annotations

import json

import pandas as pd
import pytest
import responses as responses_lib

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformError
from query_desk.platforms.connectors.stripe import StripeConnector


def _stripe():
    return StripeConnector(
        PlatformConnection(
            name="stripe-live", platform="stripe", auth_kind="bearer",
            extra={"token": "sk_test_xxx"},
        )
    )


class TestStripeWhoami:
    @responses_lib.activate
    def test_whoami(self):
        responses_lib.add(
            responses_lib.GET,
            "https://api.stripe.com/v1/account",
            json={
                "id": "acct_123",
                "business_profile": {"name": "Acme"},
                "country": "US",
                "default_currency": "usd",
            },
            status=200,
        )
        info = _stripe().whoami()
        assert info["id"] == "acct_123"
        assert info["business_name"] == "Acme"


class TestStripeList:
    def test_list_objects_includes_charges(self):
        objs = _stripe().list_objects()
        names = [o["name"] for o in objs]
        assert "charges" in names
        assert "customers" in names
        assert "subscriptions" in names


class TestStripeQuery:
    @responses_lib.activate
    def test_query_single_page(self):
        responses_lib.add(
            responses_lib.GET,
            "https://api.stripe.com/v1/charges",
            json={
                "data": [
                    {"id": "ch_1", "amount": 1000, "currency": "usd"},
                    {"id": "ch_2", "amount": 2500, "currency": "usd"},
                ],
                "has_more": False,
            },
            status=200,
        )
        df = _stripe().query(json.dumps({"object": "charges", "filters": {"limit": 10}}))
        assert len(df) == 2
        assert df.iloc[0]["id"] == "ch_1"

    @responses_lib.activate
    def test_query_empty(self):
        responses_lib.add(
            responses_lib.GET,
            "https://api.stripe.com/v1/charges",
            json={"data": [], "has_more": False},
            status=200,
        )
        df = _stripe().query(json.dumps({"object": "charges"}))
        assert df.empty

    @responses_lib.activate
    def test_query_paginates_with_starting_after(self):
        responses_lib.add(
            responses_lib.GET,
            "https://api.stripe.com/v1/charges",
            json={
                "data": [{"id": "ch_1", "amount": 100}],
                "has_more": True,
            },
            status=200,
        )
        responses_lib.add(
            responses_lib.GET,
            "https://api.stripe.com/v1/charges",
            json={
                "data": [{"id": "ch_2", "amount": 200}],
                "has_more": False,
            },
            status=200,
        )
        df = _stripe().query(json.dumps({"object": "charges"}))
        assert df["id"].tolist() == ["ch_1", "ch_2"]


class TestStripeCRUD:
    @responses_lib.activate
    def test_create_uses_form_data(self):
        responses_lib.add(
            responses_lib.POST,
            "https://api.stripe.com/v1/customers",
            json={"id": "cus_999", "object": "customer", "email": "a@b.com"},
            status=200,
        )
        result = _stripe().create("customers", {"email": "a@b.com"})
        assert result["success"] is True
        assert result["id"] == "cus_999"
        # And the body was form-encoded, not JSON
        body = responses_lib.calls[0].request.body
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        assert "email=a%40b.com" in body or "email=a@b.com" in body

    @responses_lib.activate
    def test_update_uses_post(self):
        responses_lib.add(
            responses_lib.POST,
            "https://api.stripe.com/v1/customers/cus_999",
            json={"id": "cus_999", "email": "new@b.com"},
            status=200,
        )
        result = _stripe().update("customers", "cus_999", {"email": "new@b.com"})
        assert result["success"] is True
        # Verify POST, not PATCH
        assert responses_lib.calls[0].request.method == "POST"

    @responses_lib.activate
    def test_delete(self):
        responses_lib.add(
            responses_lib.DELETE,
            "https://api.stripe.com/v1/customers/cus_999",
            json={"id": "cus_999", "deleted": True},
            status=200,
        )
        result = _stripe().delete("customers", "cus_999")
        assert result["success"] is True


class TestStripeEdgeCases:
    def test_query_invalid_json(self):
        with pytest.raises(PlatformError, match="JSON"):
            _stripe().query("not json")

    def test_query_missing_object(self):
        with pytest.raises(PlatformError, match="object"):
            _stripe().query(json.dumps({"filters": {"limit": 10}}))
