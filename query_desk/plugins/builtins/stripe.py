"""Plugin: Interact with a registered Stripe connection.

`query` accepts a JSON-encoded spec with `object` and `filters`.
Stripe uses POST for updates (not PATCH); the connector handles this.
"""

from __future__ import annotations

from query_desk.plugins import PluginContext

NAME = "stripe"
DESCRIPTION = (
    "Interact with a registered Stripe connection. Supports:\n"
    "- query: list a Stripe object with filters.\n"
    "         The `soql`-style param is JSON:\n"
    "         {\"object\":\"charges\", \"filters\":{\"customer\":\"cus_...\", \"limit\":100}}\n"
    "- list_objects: list common Stripe object types (charges, customers, subscriptions, invoices, ...)\n"
    "- describe: get a minimal field description for an object\n"
    "- whoami: verify the connection (returns account info)\n"
    "- create: create a single record (uses form-encoded POST)\n"
    "- update: update a single record (Stripe uses POST for updates)\n"
    "- delete: delete a single record"
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "conn_name": {
            "type": "string",
            "description": "Name of the registered Stripe connection.",
        },
        "action": {
            "enum": ["query", "list_objects", "describe", "whoami", "create", "update", "delete"],
            "description": "Action to perform.",
        },
        "soql": {"type": "string", "description": "JSON-encoded query spec (action=query)."},
        "object": {
            "type": "string",
            "description": "Object type — 'charges', 'customers', etc. (action=describe/create/update/delete).",
        },
        "record_id": {
            "type": "string",
            "description": "Stripe object ID (action=update, delete).",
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
    from query_desk.platforms.connectors.stripe import StripeConnector
    from query_desk.platforms.store import resolve_connection

    try:
        conn = resolve_connection(params["conn_name"], platform="stripe")
    except Exception as e:
        return {"success": False, "error": str(e)}

    st = StripeConnector(conn)
    action = params["action"]

    try:
        if action == "whoami":
            return {"success": True, "data": st.whoami()}

        if action == "list_objects":
            return {"success": True, "objects": st.list_objects()}

        if action == "describe":
            return {"success": True, "metadata": st.describe(params["object"])}

        if action == "query":
            import json as _json

            try:
                spec = _json.loads(params["soql"]) if isinstance(params["soql"], str) else params["soql"]
            except _json.JSONDecodeError as e:
                return {"success": False, "error": f"Invalid JSON in `soql`: {e}"}
            df = st.query(spec, max_pages=int(params.get("max_pages") or 10))
            masked_df = st._mask_pii(df)
            if not df.empty:
                context.last_df = masked_df

                if params.get("pin_to_federation"):
                    from query_desk.platforms.federation import pin_platform_result

                    view = params.get("view_name") or f"{conn.name}_results"
                    pinned_name = pin_platform_result(
                        df,
                        view_name=view,
                        platform="stripe",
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
            return st.create(params["object"], params.get("fields") or {})

        if action == "update":
            return st.update(
                params["object"], params["record_id"], params.get("fields") or {}
            )

        if action == "delete":
            return st.delete(params["object"], params["record_id"])

        return {"success": False, "error": f"Unknown action: {action}"}

    except Exception as e:
        return {"success": False, "error": str(e)}
