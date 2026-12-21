"""Plugin: Call an arbitrary HTTP/HTTPS endpoint from a conversation.

Uses the `requests` library. JSON list responses are returned as a preview
plus a serialized sample; non-list JSON is returned as text.
"""

from __future__ import annotations

import json

import pandas as pd
import requests

from query_desk.plugins import PluginContext

NAME = "rest_api"
DESCRIPTION = (
    "Call an external HTTP API and return the response. Useful for pulling "
    "data from services that are not registered as a database connection. "
    "Supports GET, POST, PUT, DELETE with optional JSON body and headers."
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "Fully qualified URL to call, e.g. https://api.example.com/v1/orders",
        },
        "method": {
            "type": "string",
            "enum": ["GET", "POST", "PUT", "DELETE", "PATCH"],
            "description": "HTTP method (default GET)",
        },
        "headers": {
            "type": "object",
            "description": "Optional headers as a JSON object (e.g. Authorization)",
        },
        "body": {
            "type": "object",
            "description": "Optional JSON body for POST/PUT/PATCH",
        },
        "timeout": {
            "type": "integer",
            "description": "Timeout in seconds (default 30)",
        },
    },
    "required": ["url"],
}


def execute(params: dict, context: PluginContext) -> dict:
    url = (params.get("url") or "").strip()
    if not url:
        return {"success": False, "error": "Missing url"}
    method = (params.get("method") or "GET").upper()
    headers = params.get("headers") or {}
    body = params.get("body")
    timeout = int(params.get("timeout") or 30)

    try:
        resp = requests.request(
            method=method,
            url=url,
            headers=headers,
            json=body,
            timeout=timeout,
        )
    except requests.RequestException as e:
        return {"success": False, "error": f"Request failed: {e}"}

    result = {
        "success": True,
        "status_code": resp.status_code,
        "content_type": resp.headers.get("Content-Type", ""),
    }
    text = resp.text or ""
    result["body_length"] = len(text)

    if "application/json" in result["content_type"] or text.lstrip().startswith(("{", "[")):
        try:
            data = resp.json()
        except Exception:
            data = None
        if data is None:
            result["preview"] = text[:1000]
        elif isinstance(data, list):
            preview = data[:10]
            result["row_count"] = len(data)
            result["preview"] = json.dumps(preview, indent=2, default=str)[:1500]
            try:
                df = pd.DataFrame(data)
                result["columns"] = list(df.columns)
                result["rows"] = df.head(20).to_dict(orient="records")
            except Exception:
                pass
        else:
            result["preview"] = json.dumps(data, indent=2, default=str)[:1500]
    else:
        result["preview"] = text[:1000]

    if resp.status_code >= 400:
        result["success"] = False
        result["error"] = f"HTTP {resp.status_code}: {text[:300]}"
    return result
