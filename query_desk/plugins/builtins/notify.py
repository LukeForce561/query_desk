"""Plugin: Send a notification to an external endpoint (webhook, Slack-compatible)."""

from __future__ import annotations

import pandas as pd
import requests

from query_desk.plugins import PluginContext

NAME = "notify"
DESCRIPTION = (
    "Send a notification to an external HTTP endpoint. Works with any "
    "webhook receiver, including Slack-compatible incoming webhooks. The "
    "message body is sent as JSON with `text` (and optional `title` and "
    "`summary`). For safety, PII columns in the last result are masked to "
    "'***' before being included in the preview."
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "webhook_url": {
            "type": "string",
            "description": "HTTPS URL that will receive the POST.",
        },
        "message": {
            "type": "string",
            "description": "Message text to send.",
        },
        "title": {
            "type": "string",
            "description": "Optional title.",
        },
        "summary": {
            "type": "string",
            "description": "Optional summary (e.g. table preview or chart link).",
        },
        "include_preview": {
            "type": "boolean",
            "description": (
                "If true and last result exists, include a masked 5-row preview. "
                "Default false — the LLM must explicitly opt in."
            ),
        },
    },
    "required": ["webhook_url", "message"],
}


_PII_MASK = "***"


def _mask_pii_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of df with PII columns replaced by ***."""
    from query_desk.data.suggestions import has_pii

    pii_cols = set(has_pii([{"name": c} for c in df.columns]))
    if not pii_cols:
        return df
    masked = df.copy()
    for col in pii_cols:
        if col in masked.columns:
            masked[col] = _PII_MASK
    return masked


def execute(params: dict, context: PluginContext) -> dict:
    url = (params.get("webhook_url") or "").strip()
    message = (params.get("message") or "").strip()
    title = (params.get("title") or "").strip()
    summary = (params.get("summary") or "").strip()
    include_preview = bool(params.get("include_preview", False))

    if not url:
        return {"success": False, "error": "Missing webhook_url"}
    if not message:
        return {"success": False, "error": "Missing message"}

    body: dict = {"text": message}
    if title:
        body["title"] = title
    if summary:
        body["summary"] = summary

    if context.last_df is not None and include_preview and not summary:
        try:
            masked_df = _mask_pii_columns(context.last_df)
            preview = masked_df.head(5).to_string(index=False)
            pii_note = ""
            from query_desk.data.suggestions import has_pii

            pii_cols = has_pii([{"name": c} for c in context.last_df.columns])
            if pii_cols:
                pii_note = f" (PII columns masked: {', '.join(pii_cols)})"
            body["summary"] = (
                f"Last result ({len(context.last_df)} rows){pii_note}:\n```\n{preview}\n```"
            )
        except Exception:
            pass

    try:
        resp = requests.post(url, json=body, timeout=20)
    except requests.RequestException as e:
        return {"success": False, "error": f"Webhook failed: {e}"}

    if resp.status_code >= 400:
        return {
            "success": False,
            "error": f"Webhook returned HTTP {resp.status_code}: {resp.text[:200]}",
            "status_code": resp.status_code,
        }
    return {
        "success": True,
        "status_code": resp.status_code,
        "sent_body": body,
    }
