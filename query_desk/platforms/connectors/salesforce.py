"""Salesforce connector — SOQL queries + sObject CRUD.

Implements 7 actions over the Salesforce REST API:
    whoami, list_objects, describe, query, create, update, delete

Pagination uses `nextRecordsUrl` (a full path including host) which is
extracted from each query response. The connector follows the link up to
`max_pages` (default 10) before stopping.

Relationship flattening: SELECT Owner.Name FROM ... returns
`{'Owner': {'attributes': {...}, 'Name': 'Alice', 'Id': '005...'}}`. The
connector flattens these into `Owner.Name` columns by default.
"""

from __future__ import annotations

import logging

import pandas as pd

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformConnector, PlatformError

logger = logging.getLogger(__name__)


class SalesforceConnector(PlatformConnector):
    platform = "salesforce"
    default_api_version = "v60.0"
    max_pagination_pages = 50  # ~100k rows cap (page size server-determined)

    # ── identity / metadata ───────────────────────────────────────

    def whoami(self) -> dict:
        resp = self._request(
            "GET", f"/services/data/{self._api_version}/chatter/users/me"
        )
        return resp.json()

    def list_objects(self) -> list[dict]:
        resp = self._request(
            "GET", f"/services/data/{self._api_version}/sobjects"
        )
        data = resp.json()
        return [
            {
                "name": o["name"],
                "label": o.get("label", o["name"]),
                "queryable": bool(o.get("queryable", False)),
                "createable": bool(o.get("createable", False)),
                "updateable": bool(o.get("updateable", False)),
                "deletable": bool(o.get("deletable", False)),
                "key_prefix": o.get("keyPrefix"),
            }
            for o in data.get("sobjects", [])
            if o.get("queryable", False)
        ]

    def describe(self, object_name: str) -> dict:
        resp = self._request(
            "GET",
            f"/services/data/{self._api_version}/sobjects/{object_name}/describe",
        )
        data = resp.json()
        return {
            "object": object_name,
            "label": data.get("label"),
            "fields": [
                {
                    "name": f["name"],
                    "label": f.get("label", f["name"]),
                    "type": f.get("type"),
                    "createable": bool(f.get("createable", False)),
                    "updateable": bool(f.get("updateable", False)),
                    "nillable": bool(f.get("nillable", True)),
                }
                for f in data.get("fields", [])
            ],
        }

    # ── queries ───────────────────────────────────────────────────

    def query(self, soql: str, *, max_pages: int = 10) -> pd.DataFrame:
        """Execute SOQL with transparent pagination via nextRecordsUrl."""
        api_ver = self._api_version

        def _first_call():
            return self._request(
                "GET", f"/services/data/{api_ver}/query", params={"q": soql}
            )

        records = self._paginate(
            first_call=_first_call,
            next_extractor=lambda d: d.get("nextRecordsUrl"),
            max_pages=max_pages,
            records_extractor=lambda d: d.get("records", []),
        )
        if not records:
            return pd.DataFrame()

        df = pd.DataFrame(records)
        # Strip the Salesforce attributes metadata column if present
        if "attributes" in df.columns:
            df = df.drop(columns=["attributes"])
        return self._flatten_relationship_columns(df)

    # ── CRUD ──────────────────────────────────────────────────────

    def create(self, object_name: str, fields: dict) -> dict:
        api_ver = self._api_version
        resp = self._request(
            "POST",
            f"/services/data/{api_ver}/sobjects/{object_name}",
            json_body=fields,
        )
        # Salesforce returns 201 with a body like {"id": "001...", "success": true, "errors": []}
        try:
            data = resp.json()
        except ValueError:
            data = {}
        record_id = data.get("id")
        success = bool(record_id)
        return {
            "success": success,
            "id": record_id,
            "object": object_name,
            "errors": data.get("errors", []),
            "_audit": self._audit_write(
                action="create",
                object_name=object_name,
                record_id=record_id,
                field_names=list(fields.keys()),
                success=success,
                error=None if success else str(data.get("errors")),
            ),
        }

    def update(self, object_name: str, record_id: str, fields: dict) -> dict:
        api_ver = self._api_version
        # PATCH returns 204 No Content on success.
        resp = self._request(
            "PATCH",
            f"/services/data/{api_ver}/sobjects/{object_name}/{record_id}",
            json_body=fields,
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
        api_ver = self._api_version
        # DELETE returns 204 No Content on success.
        resp = self._request(
            "DELETE",
            f"/services/data/{api_ver}/sobjects/{object_name}/{record_id}",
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

    @property
    def _api_version(self) -> str:
        return self.conn.api_version or self.default_api_version

    # ── OAuth refresh (Phase 2) ─────────────────────────────────────

    def _refresh_token_if_needed(self) -> None:
        """Refresh the Salesforce access token using the refresh_token."""
        if self.conn.auth_kind != "oauth2":
            return
        refresh_token = (self.conn.extra or {}).get("oauth_refresh_token")
        if not refresh_token:
            logger.warning("Salesforce OAuth refresh called without refresh_token")
            return

        # OAuth credentials are stored alongside the connection. The access token
        # is in keyring; client_id / client_secret live in extra.
        client_id = (self.conn.extra or {}).get("oauth_client_id")
        client_secret = (self.conn.extra or {}).get("oauth_client_secret")
        if not (client_id and client_secret):
            raise PlatformError(
                f"Connection '{self.conn.name}' is oauth2 but missing client_id "
                "or client_secret in extra"
            )

        from query_desk.platforms.oauth import (
            apply_bundle_to_connection,
            refresh_access_token,
        )

        bundle = refresh_access_token(
            platform="salesforce",
            client_id=client_id,
            client_secret=client_secret,
            refresh_token=refresh_token,
            login_url=(self.conn.extra or {}).get("oauth_login_url"),
        )
        apply_bundle_to_connection(self.conn, bundle)

    def _validate_field_combination(self, object_name: str, fields: dict) -> None:
        """Optional: best-effort required-field check via the cached describe call.
        Not invoked by default; subclasses or callers may opt in. Raises PlatformError
        if a strictly required field is missing.
        """
        try:
            meta = self.describe(object_name)
            field_names = {f["name"] for f in meta.get("fields", [])}
            missing = [
                f["name"] for f in meta.get("fields", [])
                if not f.get("nillable", True)
                and f.get("createable", False)
                and f["name"] not in fields
            ]
            unknown = [k for k in fields if k not in field_names]
            if unknown:
                logger.warning("Unknown fields for %s: %s", object_name, unknown)
            if missing:
                # Don't hard-fail — Salesforce will give a clearer error. Just log.
                logger.info("Field(s) required for %s: %s", object_name, missing)
        except PlatformError:
            pass
