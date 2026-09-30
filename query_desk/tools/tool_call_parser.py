"""Pure parsing of tool calls out of LLM response text.

No I/O, no Streamlit, no session state — the side-effectful execution of
these calls (`process_tool_calls` / `_exec_tool`) stays in `app.py`.
Extracted from app.py so the parsing rules can be unit-tested in
isolation. Do not alter the regex semantics: they define the exact
`<function=name>{json}</function>` / fenced / inline wire formats the
providers emit.
"""
from __future__ import annotations

import json
import re

_TOOL_TAG_RE = re.compile(
    r'<(?:function|tool|tool_call)(?:=(\w+))?>\s*(\{.*?\})\s*</(?:function|tool|tool_call)>',
    re.DOTALL,
)
_INLINE_TOOL_RE = re.compile(r'\{[^{}]*"tool"[^{}]*\}', re.DOTALL)
_CODEBLOCK_TOOL_RE = re.compile(r'```(?:json)?\s*(\{.*?\})\s*```', re.DOTALL)


def _extract_tool_calls(text: str) -> list[dict]:
    seen = set()
    calls = []

    for match in _TOOL_TAG_RE.finditer(text):
        tool_name = match.group(1)
        try:
            params = json.loads(match.group(2))
        except (json.JSONDecodeError, IndexError):
            try:
                params = json.loads(match.group(2).rstrip(" \t\n\r") + "}")
            except (json.JSONDecodeError, IndexError):
                params = {}
        if not tool_name and isinstance(params, dict):
            tool_name = params.get("tool") or params.get("name", "")
        if tool_name:
            key = (tool_name, json.dumps(params, sort_keys=True))
            if key not in seen:
                seen.add(key)
                calls.append({"tool": tool_name, "params": params})

    for match in _CODEBLOCK_TOOL_RE.finditer(text):
        try:
            obj = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            tn = obj.get("tool") or obj.get("name", "")
            if tn:
                key = (tn, json.dumps(obj.get("params", {}), sort_keys=True))
                if key not in seen:
                    seen.add(key)
                    calls.append({"tool": tn, "params": obj.get("params", {})})

    for match in _INLINE_TOOL_RE.finditer(text):
        try:
            obj = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            tn = obj.get("tool") or obj.get("name", "")
            if tn:
                key = (tn, json.dumps(obj.get("params", {}), sort_keys=True))
                if key not in seen:
                    seen.add(key)
                    calls.append({"tool": tn, "params": obj.get("params", {})})

    return calls


def _clean_text(text: str) -> str:
    return re.sub(r'<function=\w+>.*?(</function>|$)', '', text, flags=re.DOTALL).strip()
