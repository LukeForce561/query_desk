"""Plugin: Interact with a registered Zendesk connection.

`query` accepts a Zendesk search query string
(e.g. `"type:ticket status:open priority:high"`).
`create`, `update` accept a flat `fields` dict.
"""

from __future__ import annotations

from query_desk.plugins import PluginContext

NAME = "zendesk"
DESCRIPTION = (
    "Interact with a registered Zendesk connection. Supports:\n"
    "- query: run a Zendesk search query (e.g. 'type:ticket status:open priority:high')\n"
    "- list_objects: list queryable Zendesk objects (tickets, users, organizations, groups)\n"
    "- describe: get field metadata for tickets (use 'tickets' as object)\n"
    "- whoami: verify the connection (returns the authenticated user)\n"
    "- create: create a single ticket (or other object) — fields = column-value dict\n"
    "- update: update a single record by ID\n"
    "- delete: delete a single record by ID"
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "conn_name": {
            "type": "string",
            "description": "Name of the registered Zendesk connection.",
        },
        "action": {
            "enum": ["query", "list_objects", "describe", "whoami", "create", "update", "delete"],
            "description": "Action to perform.",
        },
        "soql": {
            "type": "string",
            "description": "Zendesk search query string (action=query).",
        },
        "object": {
            "type": "string",
            "description": "Object type — 'tickets', 'users', etc. (action=describe/create/update/delete).",
        },
        "record_id": {
            "type": "string",
            "description": "Zendesk record ID (action=update, delete).",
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
    from query_desk.platforms.connectors.zendesk import ZendeskConnector
    from query_desk.platforms.store import resolve_connection

    try:
        conn = resolve_connection(params["conn_name"], platform="zendesk")
    except Exception as e:
        return {"success": False, "error": str(e)}

    zd = ZendeskConnector(conn)
    action = params["action"]

    try:
        if action == "whoami":
            return {"success": True, "data": zd.whoami()}

        if action == "list_objects":
            return {"success": True, "objects": zd.list_objects()}

        if action == "describe":
            return {"success": True, "metadata": zd.describe(params["object"])}

        if action == "query":
            df = zd.query(params["soql"], max_pages=int(params.get("max_pages") or 10))
            masked_df = zd._mask_pii(df)
            if not df.empty:
                context.last_df = masked_df

                if params.get("pin_to_federation"):
                    from query_desk.platforms.federation import pin_platform_result

                    view = params.get("view_name") or f"{conn.name}_results"
                    pinned_name = pin_platform_result(
                        df,
                        view_name=view,
                        platform="zendesk",
                        source_query=params.get("soql", ""),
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
            return zd.create(params["object"], params.get("fields") or {})

        if action == "update":
            return zd.update(
                params["object"], params["record_id"], params.get("fields") or {}
            )

        if action == "delete":
            return zd.delete(params["object"], params["record_id"])

        return {"success": False, "error": f"Unknown action: {action}"}

    except Exception as e:
        return {"success": False, "error": str(e)}
