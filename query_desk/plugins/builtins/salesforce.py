"""Plugin: Interact with a registered Salesforce connection.

Supports 7 actions via the underlying `SalesforceConnector`:
    whoami, list_objects, describe, query, create, update, delete

The `query` action's DataFrame result is written to `context.last_df` — the
AgentRouter adopts it automatically (see `tools/agent_router.py`), so results
flow into viz, follow-ups, Python transform, and notify with no extra wiring.
"""

from __future__ import annotations

from query_desk.plugins import PluginContext

NAME = "salesforce"
DESCRIPTION = (
    "Interact with a registered Salesforce connection. Supports:\n"
    "- query: run a SOQL query (e.g. SELECT Id, Name FROM Account WHERE ...)\n"
    "- list_objects: list all queryable SObjects\n"
    "- describe: get field metadata for a specific SObject\n"
    "- whoami: verify the connection\n"
    "- create: create a single record (fields = column-value dict)\n"
    "- update: update a single record by ID\n"
    "- delete: delete a single record by ID\n"
    "Use this for Accounts, Opportunities, Contacts, Leads, Cases — anything in Salesforce."
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "conn_name": {
            "type": "string",
            "description": "Name of the registered Salesforce connection.",
        },
        "action": {
            "enum": [
                "query", "list_objects", "describe", "whoami",
                "create", "update", "delete", "federation_views",
            ],
            "description": "Action to perform.",
        },
        "soql": {"type": "string", "description": "SOQL query (action=query)."},
        "object": {
            "type": "string",
            "description": "SObject name (action=describe, create, update, delete).",
        },
        "record_id": {
            "type": "string",
            "description": "18-char Salesforce ID (action=update, delete).",
        },
        "fields": {
            "type": "object",
            "description": "Record fields as JSON object (action=create, update).",
        },
        "max_pages": {
            "type": "integer",
            "description": "Max pagination pages for query (default 10).",
        },
        "pin_to_federation": {
            "type": "boolean",
            "description": "If true, materialize the query result as a SQL table on `_local` for cross-platform JOINs.",
        },
        "view_name": {
            "type": "string",
            "description": "Custom view name when pin_to_federation is true (default: <conn_name>_results).",
        },
        "pinned": {
            "type": "boolean",
            "description": "If true, the view survives conversation switches (default true).",
        },
    },
    "required": ["conn_name", "action"],
}


def execute(params: dict, context: PluginContext) -> dict:
    # Local imports keep the plugin lazy — salesforce.py pulls in pandas
    # via the connector, which we only want to pay for when invoked.
    from query_desk.platforms.connectors.salesforce import SalesforceConnector
    from query_desk.platforms.store import resolve_connection

    try:
        conn = resolve_connection(params["conn_name"], platform="salesforce")
    except Exception as e:
        return {"success": False, "error": str(e)}

    sf = SalesforceConnector(conn)
    action = params["action"]

    try:
        if action == "whoami":
            return {"success": True, "data": sf.whoami()}

        if action == "list_objects":
            return {"success": True, "objects": sf.list_objects()}

        if action == "describe":
            return {"success": True, "metadata": sf.describe(params["object"])}

        if action == "query":
            max_pages = int(params.get("max_pages") or 10)
            df = sf.query(params["soql"], max_pages=max_pages)
            # PII masking before exposing to LLM; preserves the original
            # data shape but masks email/phone/etc.
            masked_df = sf._mask_pii(df)
            if not df.empty:
                context.last_df = masked_df

                # Optional: pin to federation. The LLM opts in by passing
                # pin=True so cross-platform joins are possible.
                if params.get("pin_to_federation"):
                    from query_desk.platforms.federation import pin_platform_result

                    view = params.get("view_name") or f"{conn.name}_results"
                    pinned_name = pin_platform_result(
                        df,
                        view_name=view,
                        platform="salesforce",
                        source_query=params["soql"],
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

        if action == "federation_views":
            # List registered federated platform views — useful for the LLM
            # to know what's JOINable.
            try:
                from query_desk.platforms.federation import get_local_engine

                # Best-effort: use whatever executor the agent router knows about.
                # We don't have a direct executor reference here; the SQL tool
                # already has the same registry. Return placeholder.
                return {"success": True, "views": [], "note": "Federation view listing is best done via run_sql on _local."}
            except Exception as e:
                return {"success": False, "error": str(e)}

        if action == "create":
            return sf.create(params["object"], params.get("fields") or {})

        if action == "update":
            return sf.update(
                params["object"], params["record_id"], params.get("fields") or {}
            )

        if action == "delete":
            return sf.delete(params["object"], params["record_id"])

        return {"success": False, "error": f"Unknown action: {action}"}

    except Exception as e:
        return {"success": False, "error": str(e)}
