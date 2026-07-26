"""Stripe connector — charges, customers, subscriptions, invoices.

Auth: Bearer (restricted key).
Pagination: cursor via `has_more` + `starting_after` query parameter.
Create endpoints are platform-specific per object (Stripe has no generic
create endpoint). The connector's `create(object, fields, **create_kwargs)`
expects the caller to pass an optional `endpoint` override; if absent, we
default to `POST /v1/{object}` for objects that follow that pattern.

Implements 7 actions over Stripe's v1 API:
    whoami, list_objects, describe, query, create, update, delete
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformConnector, PlatformError

logger = logging.getLogger(__name__)

# Curated list. Add more as needed.
_DEFAULT_OBJECT_TYPES = [
    "charges",
    "customers",
    "subscriptions",
    "invoices",
    "payment_intents",
    "refunds",
    "coupons",
    "products",
    "prices",
    "payouts",
]


class StripeConnector(PlatformConnector):
    platform = "stripe"
    default_api_version = "v1"
    default_base_url = "https://api.stripe.com/v1"
    max_pagination_pages = 50

    # ── identity / metadata ───────────────────────────────────────

    def whoami(self) -> dict:
        resp = self._request("GET", "/account")
        data = resp.json()
        return {
            "platform": "stripe",
            "id": data.get("id"),
            "business_name": data.get("business_profile", {}).get("name"),
            "country": data.get("country"),
            "default_currency": data.get("default_currency"),
        }

    def list_objects(self) -> list[dict]:
        return [
            {"name": t, "label": t.replace("_", " ").title(), "queryable": True, "createable": True, "updateable": True, "deletable": True}
            for t in _DEFAULT_OBJECT_TYPES
        ]

    def describe(self, object_name: str) -> dict:
        # Stripe has no describe endpoint; return a minimal static description
        # so the LLM knows common fields.
        common_fields: list[dict] = [
            {"name": "id", "label": "ID", "type": "string", "createable": False, "updateable": False, "nillable": False},
            {"name": "object", "label": "Object", "type": "string", "createable": False, "updateable": False, "nillable": False},
            {"name": "created", "label": "Created (Unix)", "type": "integer", "createable": False, "updateable": False, "nillable": False},
            {"name": "livemode", "label": "Live Mode", "type": "boolean", "createable": False, "updateable": False, "nillable": False},
            {"name": "metadata", "label": "Metadata", "type": "object", "createable": True, "updateable": True, "nillable": True},
        ]
        return {"object": object_name, "label": object_name, "fields": common_fields}

    # ── queries ───────────────────────────────────────────────────

    def query(self, expr: str, *, max_pages: int = 10) -> pd.DataFrame:
        """List a Stripe object with optional filters.

        `expr` is a JSON string with shape:
            {
              "object": "charges",
              "filters": {"limit": 100, "customer": "cus_...", "created[gte]": 1700000000},
              "expand": ["customer"]   # optional
            }
        """
        import json as _json

        try:
            spec = _json.loads(expr) if isinstance(expr, str) else expr
        except _json.JSONDecodeError as e:
            raise PlatformError(
                f"Stripe query must be JSON-encoded: {e}"
            ) from e

        object_name = spec.get("object")
        if not object_name:
            raise PlatformError("Stripe query requires 'object' (e.g. 'charges')")

        params = dict(spec.get("filters") or {})
        # Cap limit per page (Stripe caps at 100)
        params["limit"] = min(int(params.get("limit", 100)), 100)

        # Add `expand` if provided (Stripe relation expansion)
        if "expand" in spec and isinstance(spec["expand"], list):
            params["expand[]"] = spec["expand"] if len(spec["expand"]) == 1 else spec["expand"]

        path = f"/{object_name}"

        def _first():
            return self._request("GET", path, params=params)

        def _next_extractor(data):
            if not data.get("has_more"):
                return None
            items = data.get("data") or []
            if not items:
                return None
            # Use the last item's id as the cursor
            return ("starting_after", items[-1]["id"])

        def _page_caller(prev_data):
            cursor = _next_extractor(prev_data)
            if cursor is None:
                return None  # Stop paginating
            _, cursor_value = cursor
            new_params = dict(params)
            new_params["starting_after"] = cursor_value
            return lambda: self._request("GET", path, params=new_params)

        records = self._paginate(
            first_call=_first,
            next_extractor=_next_extractor,
            page_caller=_page_caller,
            max_pages=max_pages,
            records_extractor=lambda d: d.get("data", []),
        )
        if not records:
            return pd.DataFrame()
        df = pd.DataFrame(records)
        return self._flatten_relationship_columns(df)

    # ── CRUD ──────────────────────────────────────────────────────

    def create(self, object_name: str, fields: dict) -> dict:
        # Stripe expects form-encoded body, but `requests` accepts dict for the
        # data param. We use `data=` not `json=` so Stripe gets form params.
        import requests as _req

        url = f"{self._base_url()}/{object_name}"
        merged = {**self._authorization_header()}
        try:
            resp = _req.post(url, data=fields, headers=merged, timeout=30)
        except _req.RequestException as e:
            raise PlatformError(f"Stripe create failed: {e}") from e
        if resp.status_code >= 400:
            raise PlatformError(
                f"HTTP {resp.status_code} from stripe",
                status_code=resp.status_code,
                body=resp.text,
            )
        data = resp.json()
        return {
            "success": True,
            "id": data.get("id"),
            "object": object_name,
            "_audit": self._audit_write(
                action="create",
                object_name=object_name,
                record_id=data.get("id"),
                field_names=list(fields.keys()),
                success=True,
                error=None,
            ),
        }

    def update(self, object_name: str, record_id: str, fields: dict) -> dict:
        # Stripe uses POST /v1/{object}/{id} for updates (not PATCH/PUT).
        import requests as _req

        url = f"{self._base_url()}/{object_name}/{record_id}"
        merged = {**self._authorization_header()}
        try:
            resp = _req.post(url, data=fields, headers=merged, timeout=30)
        except _req.RequestException as e:
            raise PlatformError(f"Stripe update failed: {e}") from e
        success = resp.status_code in (200, 204)
        return {
            "success": success,
            "id": record_id,
            "object": object_name,
            "updated_fields": list(fields.keys()),
            "_audit": self._audit_write(
                action="update",
                object_name=object_name,
                record_id=record_id,
                field_names=list(fields.keys()),
                success=success,
                error=None if success else f"HTTP {resp.status_code}",
            ),
        }

    def delete(self, object_name: str, record_id: str) -> dict:
        # Stripe convention: most objects use DELETE to soft-delete;
        # customers use /v1/customers/{id} DELETE.
        resp = self._request("DELETE", f"/{object_name}/{record_id}")
        success = resp.status_code in (200, 204)
        return {
            "success": success,
            "id": record_id,
            "object": object_name,
            "deleted": success,
            "_audit": self._audit_write(
                action="delete",
                object_name=object_name,
                record_id=record_id,
                field_names=[],
                success=success,
                error=None if success else f"HTTP {resp.status_code}",
            ),
        }
