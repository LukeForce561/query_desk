"""Plugin: Interact with a registered HubSpot connection.

`query` accepts a JSON-encoded search spec with the HubSpot filter DSL.
`create`, `update` accept a flat `fields` dict; the connector wraps them in
the platform's expected `properties` envelope.
"""

from __future__ import annotations

from query_desk.plugins import PluginContext

NAME = "hubspot"
DESCRIPTION = (
    "Interact with a registered HubSpot connection. Supports:\n"
    "- query: search CRM objects (deals, contacts, companies, tickets, ...).\n"
    "         The `soql`-style param is a JSON search spec:\n"
    "         {\"object\":\"deals\", \"filter_groups\":[{\"filters\":[{\"propertyName\":\"dealstage\",\"operator\":\"EQ\",\"value\":\"closedwon\"}]}], \"limit\":100}\n"
    "- list_objects: list queryable CRM object types\n"
    "- describe: get field metadata for a specific object type\n"
    "- whoami: verify the connection\n"
    "- create: create a single record (fields = column-value dict)\n"
    "- update: update a single record by ID\n"
    "- delete: delete a single record by ID"
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "conn_name": {
            "type": "string",
            "description": "Name of the registered HubSpot connection.",
        },
        "action": {
            "enum": ["query", "list_objects", "describe", "whoami", "create", "update", "delete"],
            "description": "Action to perform.",
        },
        "soql": {
            "type": "string",
            "description": "JSON-encoded search spec (action=query).",
        },
        "object": {
            "type": "string",
            "description": "Object type — 'deals', 'contacts', etc. (action=describe/create/update/delete).",
        },
        "record_id": {
            "type": "string",
            "description": "HubSpot record ID (action=update, delete).",
        },
        "fields": {
            "type": "object",
            "description": "Record fields (action=create, update).",
        },
        "max_pages": {"type": "integer", "description": "Max pagination pages (default 10)."},
        "pin_to_federation": {
            "type": "boolean",
            "description": "Pin results to local DuckDB as a SQL view for cross-source joins.",
        },
        "view_name": {
            "type": "string",
            "description": "Name for the federated view (default: {conn_name}_results).",
        },
        "pinned": {
            "type": "boolean",
            "description": "If true, view persists across conversations. If false, cleared on conv switch.",
        },
    },
    "required": ["conn_name", "action"],
}


def execute(params: dict, context: PluginContext) -> dict:
    from query_desk.platforms.connectors.hubspot import HubSpotConnector
    from query_desk.platforms.store import resolve_connection

    try:
        conn = resolve_connection(params["conn_name"], platform="hubspot")
    except Exception as e:
        return {"success": False, "error": str(e)}

    hs = HubSpotConnector(conn)
    action = params["action"]

    try:
        if action == "whoami":
            return {"success": True, "data": hs.whoami()}

        if action == "list_objects":
            return {"success": True, "objects": hs.list_objects()}

        if action == "describe":
            return {"success": True, "metadata": hs.describe(params["object"])}

        if action == "query":
            import json as _json

            try:
                spec = _json.loads(params["soql"]) if isinstance(params["soql"], str) else params["soql"]
            except _json.JSONDecodeError as e:
                return {"success": False, "error": f"Invalid JSON in `soql`: {e}"}
            df = hs.query(spec, max_pages=int(params.get("max_pages") or 10))
            masked_df = hs._mask_pii(df)
            if not df.empty:
                context.last_df = masked_df

                if params.get("pin_to_federation"):
                    from query_desk.platforms.federation import pin_platform_result

                    view = params.get("view_name") or f"{conn.name}_results"
                    pinned_name = pin_platform_result(
                        df,
                        view_name=view,
                        platform="hubspot",
                        source_query=_json.dumps(spec),
                        pinned=bool(params.get("pinned", True)),
                    )
                    return {
                        "success": True,
                        "row_count": len(df),
                        "columns": list(df.columns),
                        "preview": masked_df.head(20).to_dict(orient="records"),
                        "federated_view": pinned_name,
                    }
            return {
                "success": True,
                "row_count": len(df),
                "columns": list(df.columns),
                "preview": masked_df.head(20).to_dict(orient="records"),
            }

        if action == "create":
            return hs.create(params["object"], params.get("fields") or {})

        if action == "update":
            return hs.update(
                params["object"], params["record_id"], params.get("fields") or {}
            )

        if action == "delete":
            return hs.delete(params["object"], params["record_id"])

        return {"success": False, "error": f"Unknown action: {action}"}

    except Exception as e:
        return {"success": False, "error": str(e)}
