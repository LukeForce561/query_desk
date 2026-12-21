"""HubSpot connector — CRM Search + object CRUD.

Implements 7 actions over the HubSpot v3 CRM API:
    whoami, list_objects, describe, query, create, update, delete

Auth: Bearer token (private app).
Pagination: cursor `paging.next.after` from `/crm/v3/objects/{type}/search`.
Search accepts a JSON filter DSL (max 10 filter groups per call) and a sort.

The connector's `query()` wraps HubSpot's `/search` endpoint for any object
that supports it (contacts, companies, deals, tickets, ...). Each record is
flat — HubSpot returns `properties` as a nested dict that we flatten for the
LLM (so queries reference `firstname` not `properties.firstname`).
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformConnector, PlatformError

logger = logging.getLogger(__name__)

# Hardcoded list of common CRM objects. The "describe" endpoint validates
# against the actual HubSpot account, so users only see types they query.
_DEFAULT_OBJECT_TYPES = [
    "contacts",
    "companies",
    "deals",
    "tickets",
    "line_items",
    "quotes",
    "products",
]


class HubSpotConnector(PlatformConnector):
    platform = "hubspot"
    default_api_version = "v3"
    default_base_url = "https://api.hubapi.com"
    max_pagination_pages = 50

    # ── identity / metadata ───────────────────────────────────────

    def whoami(self) -> dict:
        # HubSpot doesn't have a /me — use the owners endpoint as a cheap
        # identity check. We pass `limit=1` to keep payload tiny.
        resp = self._request(
            "GET", "/crm/v3/owners/", params={"limit": 1}
        )
        data = resp.json()
        first = (data.get("results") or [{}])[0]
        return {
            "platform": "hubspot",
            "first_owner": first.get("email") or first.get("id", "unknown"),
            "owner_count_returned": len(data.get("results", [])),
            "has_more_owners": bool(data.get("paging")),
        }

    def list_objects(self) -> list[dict]:
        # HubSpot doesn't expose a list-objects endpoint in the public CRM
        # v3 API. We return the canonical set; users will discover missing
        # types via API errors and refine.
        return [{"name": t, "searchable": True, "label": t.replace("_", " ")} for t in _DEFAULT_OBJECT_TYPES]

    def describe(self, object_name: str) -> dict:
        # Use the properties endpoint to surface createable/updateable fields
        resp = self._request(
            "GET", f"/crm/v3/properties/{object_name}"
        )
        data = resp.json()
        return {
            "object": object_name,
            "label": object_name,
            "fields": [
                {
                    "name": p["name"],
                    "label": p.get("label", p["name"]),
                    "type": p.get("type", "string"),
                    "createable": True,
                    "updateable": True,
                    "nillable": True,
                }
                for p in data.get("results", [])
            ],
        }

    # ── queries ───────────────────────────────────────────────────

    def query(self, expr: str, *, max_pages: int = 10) -> pd.DataFrame:
        """Execute a HubSpot CRM search.

        `expr` is a JSON string with shape:
            {
              "object": "deals",
              "filter_groups": [{"filters": [{"propertyName": "dealstage",
                "operator": "EQ", "value": "closedwon"}]}],
              "sorts": [{"propertyName": "amount", "direction": "DESCENDING"}],
              "limit": 100
            }

        Returns a DataFrame of records with `properties` flattened.
        """
        import json as _json

        try:
            spec = _json.loads(expr) if isinstance(expr, str) else expr
        except _json.JSONDecodeError as e:
            raise PlatformError(
                f"HubSpot query must be JSON-encoded: {e}"
            ) from e

        object_name = spec.get("object")
        if not object_name:
            raise PlatformError("HubSpot query requires 'object' (e.g. 'deals')")

        body: dict[str, Any] = {
            "filterGroups": spec.get("filter_groups", []),
            "sorts": spec.get("sorts", []),
            "limit": min(int(spec.get("limit", 100)), 100),
        }

        # HubSpot search has a 10,000-record-per-search limit per object.
        # We paginate using the response's `paging.next.after` cursor.
        api_path = f"/crm/v3/objects/{object_name}/search"

        def _first():
            return self._request("POST", api_path, json_body=body)

        def _next_extractor(data):
            return (data.get("paging") or {}).get("next", {}).get("after")

        def _page_caller(prev_data):
            cursor = (prev_data.get("paging") or {}).get("next", {}).get("after")
            if not cursor:
                return None  # Signal "stop" — base paginate breaks on None
            new_body = dict(body)
            new_body["after"] = cursor
            return lambda: self._request("POST", api_path, json_body=new_body)

        records = self._paginate(
            first_call=_first,
            next_extractor=_next_extractor,
            page_caller=_page_caller,
            max_pages=max_pages,
            records_extractor=lambda d: d.get("results", []),
        )
        if not records:
            return pd.DataFrame()
        df = pd.DataFrame(records)
        # Flatten the `properties` sub-dict that HubSpot wraps every record in
        # (e.g. `{"properties": {"dealname": "Acme", ...}}` → `{"dealname": "Acme"}`).
        # This must happen BEFORE _flatten_relationship_columns, which would
        # otherwise turn it into dotted columns like `properties.dealname`.
        if "properties" in df.columns:
            prop_df = pd.json_normalize(df["properties"].tolist())
            prop_df.index = df.index
            df = pd.concat([df.drop(columns=["properties"]), prop_df], axis=1)
        # Then flatten any remaining nested dicts (rare; e.g. `createdBy`).
        df = self._flatten_relationship_columns(df)
        return df

    # ── CRUD ──────────────────────────────────────────────────────

    def create(self, object_name: str, fields: dict) -> dict:
        body = {"properties": self._normalize_properties(fields)}
        resp = self._request(
            "POST", f"/crm/v3/objects/{object_name}", json_body=body
        )
        data = resp.json()
        record_id = data.get("id")
        success = bool(record_id)
        return {
            "success": success,
            "id": record_id,
            "object": object_name,
            "_audit": self._audit_write(
                action="create",
                object_name=object_name,
                record_id=record_id,
                field_names=list(fields.keys()),
                success=success,
                error=str(data.get("message")) if not success else None,
            ),
        }

    def update(self, object_name: str, record_id: str, fields: dict) -> dict:
        body = {"properties": self._normalize_properties(fields)}
        # HubSpot's v3 endpoint is PATCH /crm/v3/objects/{type}/{id}
        resp = self._request(
            "PATCH", f"/crm/v3/objects/{object_name}/{record_id}", json_body=body
        )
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
        resp = self._request(
            "DELETE", f"/crm/v3/objects/{object_name}/{record_id}"
        )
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

    # ── helpers ───────────────────────────────────────────────────

    @staticmethod
    def _normalize_properties(fields: dict) -> dict:
        """HubSpot's `properties` accepts lowercase names. Strip whitespace."""
        return {str(k).strip(): v for k, v in fields.items() if v is not None}
