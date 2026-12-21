"""Zendesk connector — Support tickets, users, organizations.

Auth: HTTP Basic with `<email>/token` as the user and the api_token as the
password. The email lives in `PlatformConnection.extra["email"]`; the api
token lives in the keyring.

Implements 7 actions over the Zendesk v2 API:
    whoami, list_objects, describe, query, create, update, delete

Pagination: cursor via the `next_page` link in the search response, or
the `?page=` parameter for list endpoints.
"""

from __future__ import annotations

import logging

import pandas as pd

from query_desk.models import PlatformConnection
from query_desk.platforms.base import PlatformConnector, PlatformError

logger = logging.getLogger(__name__)

_DEFAULT_OBJECT_TYPES = ["tickets", "users", "organizations", "groups"]


class ZendeskConnector(PlatformConnector):
    platform = "zendesk"
    default_api_version = "v2"
    max_pagination_pages = 50

    # ── identity / metadata ───────────────────────────────────────

    def whoami(self) -> dict:
        resp = self._request("GET", "/api/v2/users/me.json")
        data = resp.json().get("user", {})
        return {
            "platform": "zendesk",
            "id": data.get("id"),
            "name": data.get("name"),
            "email": data.get("email"),
            "role": data.get("role"),
        }

    def list_objects(self) -> list[dict]:
        return [
            {"name": t, "label": t.replace("_", " ").title(), "queryable": True, "createable": True, "updateable": True, "deletable": True}
            for t in _DEFAULT_OBJECT_TYPES
        ]

    def describe(self, object_name: str) -> dict:
        # Tickets: use ticket_fields. Other types: minimal static description.
        if object_name == "tickets":
            resp = self._request("GET", "/api/v2/ticket_fields.json")
            data = resp.json()
            return {
                "object": "tickets",
                "label": "Tickets",
                "fields": [
                    {
                        "name": f["name"],
                        "label": f.get("label", f["name"]),
                        "type": f.get("type"),
                        "createable": True,
                        "updateable": True,
                        "nillable": True,
                    }
                    for f in data.get("ticket_fields", [])
                ],
            }
        # Generic describe for users / organizations / groups
        return {
            "object": object_name,
            "label": object_name,
            "fields": [
                {"name": "id", "type": "integer", "createable": False, "updateable": False, "nillable": False},
                {"name": "name", "type": "string", "createable": True, "updateable": True, "nillable": False},
                {"name": "created_at", "type": "datetime", "createable": False, "updateable": False, "nillable": True},
            ],
        }

    # ── queries ───────────────────────────────────────────────────

    def query(self, expr: str, *, max_pages: int = 10) -> pd.DataFrame:
        """Execute a Zendesk Search API query.

        `expr` is the Zendesk search query string (e.g. `"type:ticket status:open"`).
        Returns a DataFrame of `results` items.
        """
        # URL-encode the query
        from urllib.parse import quote

        encoded = quote(expr, safe="")

        def _first():
            return self._request(
                "GET", "/api/v2/search.json", params={"query": expr}
            )

        # Search results include pagination via `next_page` or `before_cursor`/`after_cursor`.
        # We rely on the `next_page` URL inside the response.
        def _next_extractor(data):
            return data.get("next_page")

        records = self._paginate(
            first_call=_first,
            next_extractor=_next_extractor,
            max_pages=max_pages,
            records_extractor=lambda d: d.get("results", []),
        )
        if not records:
            return pd.DataFrame()
        df = pd.DataFrame(records)
        return df

    # ── CRUD ──────────────────────────────────────────────────────

    def create(self, object_name: str, fields: dict) -> dict:
        if object_name == "tickets":
            body = {"ticket": fields}
        else:
            body = {object_name[:-1] if object_name.endswith("s") else object_name: fields}
        resp = self._request(
            "POST", f"/api/v2/{object_name}.json", json_body=body
        )
        try:
            data = resp.json()
        except ValueError:
            data = {}
        record_id = (data.get(object_name[:-1]) or data.get("ticket") or {}).get("id")
        success = bool(record_id)
        return {
            "success": success,
            "id": record_id,
            "object": object_name,
            "_audit": self._audit_write(
                action="create",
                object_name=object_name,
                record_id=str(record_id) if record_id else None,
                field_names=list(fields.keys()),
                success=success,
                error=str(data.get("error") or data.get("description")),
            ),
        }

    def update(self, object_name: str, record_id: str, fields: dict) -> dict:
        if object_name == "tickets":
            body = {"ticket": fields}
        else:
            body = {object_name[:-1] if object_name.endswith("s") else object_name: fields}
        resp = self._request(
            "PUT", f"/api/v2/{object_name}/{record_id}.json", json_body=body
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
            "DELETE", f"/api/v2/{object_name}/{record_id}.json"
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

    # ── Basic auth hooks ───────────────────────────────────────────

    def _basic_auth_user(self) -> str | None:
        """Zendesk expects `<email>/token` as the Basic auth user."""
        email = (self.conn.extra or {}).get("email")
        if not email:
            return None
        return f"{email}/token"

    def _basic_auth_password(self) -> str | None:
        return self._token()

    # ── URL resolver ──────────────────────────────────────────────

    def _base_url(self) -> str:
        """Zendesk uses per-account subdomains: https://{subdomain}.zendesk.com"""
        subdomain = (self.conn.extra or {}).get("subdomain")
        if not subdomain:
            raise PlatformError(
                f"Zendesk connection '{self.conn.name}' requires a subdomain"
            )
        return f"https://{subdomain}.zendesk.com"

    # ── ensure auth_kind ───────────────────────────────────────────

    def __init__(self, conn: PlatformConnection):
        if not conn.auth_kind or conn.auth_kind == "access_token":
            conn.auth_kind = "basic"
        super().__init__(conn)
