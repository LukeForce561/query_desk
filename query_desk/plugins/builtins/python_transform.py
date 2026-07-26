"""Plugin: Run a user-supplied Python snippet against the last result DataFrame.

The snippet is executed in a sandboxed namespace containing `df` (the last
result), `pd` (pandas), and `np` (numpy). The snippet should set one of:

    - `result`: a pandas DataFrame (becomes the new last_df)
    - `result`: any other value (returned as a JSON-serializable summary)
    - `print(...)` output is captured too

This is a powerful tool — it runs arbitrary Python on the user's own machine.
There is no network sandbox; trust the local user.
"""

from __future__ import annotations

import io
import json
import sys
import traceback

import numpy as np
import pandas as pd

from query_desk.plugins import PluginContext

NAME = "python_transform"
DESCRIPTION = (
    "Run a Python snippet against the last query result. The snippet receives "
    "`df` (the last result DataFrame), `pd` (pandas), and `np` (numpy) in its "
    "namespace. Set `result` to a DataFrame to make it the new working data, "
    "or to any other value to return it directly. Useful for custom "
    "aggregations, statistics, forecasting, or reshaping."
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "code": {
            "type": "string",
            "description": "Python code to execute. Must set `result` to a DataFrame or a value to return.",
        },
        "replace_last": {
            "type": "boolean",
            "description": "If true and result is a DataFrame, replace the last result with it (default true).",
        },
    },
    "required": ["code"],
}

_MAX_OUTPUT_CHARS = 2000


def execute(params: dict, context: PluginContext) -> dict:
    code = params.get("code") or ""
    if not code.strip():
        return {"success": False, "error": "Missing code"}

    if context.last_df is None:
        df = pd.DataFrame()
    else:
        df = context.last_df

    namespace = {
        "df": df.copy(),
        "pd": pd,
        "np": np,
        "result": None,
    }
    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        exec(compile(code, "<python_transform>", "exec"), namespace)
    except Exception:
        sys.stdout = old_stdout
        return {
            "success": False,
            "error": traceback.format_exc(limit=3),
        }
    finally:
        sys.stdout = old_stdout

    captured_output = buf.getvalue()
    result = namespace.get("result")

    replace_last = params.get("replace_last", True)
    payload: dict = {
        "success": True,
        "stdout": captured_output[:_MAX_OUTPUT_CHARS] if captured_output else "",
    }

    if isinstance(result, pd.DataFrame):
        payload["result_type"] = "dataframe"
        payload["row_count"] = len(result)
        payload["columns"] = list(result.columns)
        payload["preview"] = result.head(20).to_dict(orient="records")
        if replace_last:
            context.last_df = result
            if context.extra is not None:
                context.extra["last_df"] = result
    elif result is None:
        payload["result_type"] = "none"
    else:
        try:
            json.dumps(result, default=str)
            payload["result_type"] = type(result).__name__
            payload["result"] = result
        except Exception:
            payload["result_type"] = type(result).__name__
            payload["result"] = str(result)

    return payload
