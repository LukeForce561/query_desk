# QueryDesk Plugins

QueryDesk ships with a plugin system that lets you add custom tools without forking the codebase. Plugins are written in plain Python and can be enabled by dropping a file into a directory or installed as part of a built-in.

## How Plugins Work

A plugin is a Python module that exposes:

- `NAME` (str) — unique identifier (used as the tool call name)
- `DESCRIPTION` (str) — human-readable description (the LLM reads this to decide when to use the tool)
- `PARAMETERS_SCHEMA` (dict) — JSON Schema describing the tool's input parameters
- `execute(params, context)` — function that runs the tool

When the LLM decides to call a plugin, QueryDesk's `AgentRouter` looks up the plugin in its `PluginRegistry`, validates the params against the schema, and calls `execute(params, context)`. The result is returned to the LLM and persisted in the conversation.

## Two Discovery Paths

### 1. Built-in plugins (always loaded)

`query_desk/plugins/builtins/*.py` are automatically discovered at startup. They ship with QueryDesk and are always available.

### 2. User plugins (drop in ~/.querydesk/plugins/)

Any `.py` file in `~/.querydesk/plugins/` is loaded as a plugin at startup. Files starting with `_` are skipped. To disable a plugin, rename it with a `_` prefix or move it out of the directory.

The plugins directory is created automatically the first time you launch QueryDesk.

## Plugin Context

`execute(params, context)` receives a `PluginContext`:

```python
from dataclasses import dataclass
from typing import Any
import pandas as pd

@dataclass
class PluginContext:
    last_df: pd.DataFrame | None      # The last result from run_sql or a prior plugin
    last_sql: str | None             # The SQL that produced last_df
    conversation_id: str | None
    store: Any                        # ConversationStore (use for audit logging)
    extra: dict[str, Any] | None = None
```

Plugins can read `context.last_df` to operate on the previous result, and can **replace** it by assigning `context.last_df = new_df`. Subsequent tools (including `generate_chart`) will see the new value.

## Writing Your First Plugin

Create `~/.querydesk/plugins/hello.py`:

```python
"""Plugin: Count rows in the last result."""
from query_desk.plugins import Plugin, PluginContext

NAME = "row_count"
DESCRIPTION = "Return the number of rows in the last query result."

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {},
    "required": [],
}


def execute(params, context: PluginContext) -> dict:
    if context.last_df is None:
        return {"success": False, "error": "No data available. Run a query first."}
    return {
        "success": True,
        "row_count": len(context.last_df),
        "columns": list(context.last_df.columns),
    }
```

Restart QueryDesk. The `row_count` tool is now available to the LLM.

## Built-in Plugins

### `rest_api`

Call an arbitrary HTTP/HTTPS endpoint.

```json
{
  "url": "https://api.example.com/v1/orders",
  "method": "GET",
  "headers": {"Authorization": "Bearer ..."},
  "body": {...},
  "timeout": 30
}
```

Returns: status code, content type, body preview (truncated to 1500 chars), and a `row_count` for JSON list responses.

### `python_transform`

Run a Python snippet against the last result DataFrame. The snippet receives `df`, `pd`, and `np` in its namespace.

```json
{
  "code": "result = df.groupby('category')['value'].sum().to_dict()",
  "replace_last": true
}
```

If `result` is a DataFrame, it replaces the last result. If it's any other value, it's returned directly. `print()` output is captured in `stdout`.

**Security note:** The snippet runs arbitrary Python on your machine. By default, the LLM can call this autonomously. A collapsible "⚠️ Code executed" panel in the chat shows the code that was run. All plugin executions are logged in the audit log (source="plugin").

### `notify`

POST a message to an external HTTP endpoint (Slack-compatible incoming webhook, etc.).

```json
{
  "webhook_url": "https://hooks.slack.com/services/...",
  "message": "Daily report ready!",
  "title": "Q1 Report",
  "summary": "Optional summary text",
  "include_preview": false
}
```

**Safety:** If `include_preview` is true and the last result contains PII columns, those columns are masked to `***` before being sent.

### `render_viz`

Render a custom visualization from a Plotly JSON spec.

```json
{
  "title": "Sankey of user flow",
  "plotly_spec": {
    "data": [{"type": "sankey", "node": {"label": ["A", "B", "C"]}, "link": {"source": [0, 1], "target": [1, 2], "value": [10, 5]}}]
  },
  "pin": true
}
```

Pins the chart to the gallery by default. Column-name references in trace `x`/`y`/`values`/`labels` are auto-substituted with the column arrays from the last result.

## Plugin API Reference

```python
from query_desk.plugins import Plugin, PluginContext, PluginRegistry

# Class-based style
class MyPlugin(Plugin):
    NAME = "my_plugin"
    DESCRIPTION = "Does something useful"
    PARAMETERS_SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}
    
    def execute(self, params: dict, context: PluginContext) -> dict:
        # `params` is the LLM-provided dict (validated against PARAMETERS_SCHEMA)
        # `context` provides access to the last result and other state
        return {"success": True, "result": "..."}

# Module style (no class needed)
NAME = "..."
DESCRIPTION = "..."
PARAMETERS_SCHEMA = {...}
def execute(params, context):
    return {...}
```

Both styles work. The class style is preferred for plugins with state or complex setup.

## Security

Plugins run in the same process as QueryDesk with full local permissions. This is appropriate for a local-first single-user tool but means:

- **Don't load plugins from untrusted sources.** A malicious plugin can read your files, make network calls, or modify your DuckDB.
- The `python_transform` plugin is the most powerful — it runs arbitrary Python. All executions are logged in the audit log.
- Plugin executions are sandboxed only by your operating system's user permissions.

## Troubleshooting

- **Plugin not loading:** Check the `🧩 Plugins` sidebar panel for the plugin name. Check the terminal/console for `Failed to load plugin` errors. Check that the file doesn't start with `_`.
- **Plugin not being called by the LLM:** The LLM reads `DESCRIPTION` to decide when to use the tool. Make it specific and clear.
- **Plugin errors silently:** Check the audit log in the sidebar. Plugin errors are returned to the LLM as `{"success": false, "error": "..."}` and may cause the agent to retry.
