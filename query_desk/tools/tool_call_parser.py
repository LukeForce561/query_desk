"""Pure parsing of tool calls out of LLM response text.

No I/O, no Streamlit, no session state — the side-effectful execution of
these calls (`process_tool_calls` / `_exec_tool`) stays in `app.py`.
Single source for the parser: `app.py` re-exports these symbols.

Merged semantics (canvas-first balanced-JSON parser + main's fallbacks):
- the 3 wire formats (`<function=x>{json}</function>` and its
  `<tool=x>` / `<tool_call=x>` aliases, ```json fenced, inline
  `{"tool": ...}`), with balanced-brace extraction so nested params
  work in every format;
- a bare `<function>` tag takes the tool name from the JSON
  (`tool`/`name` key) and `params` is the whole object;
- an unbalanced tagged payload gets one `+ "}"` rescue attempt;
- a tagged payload that still does not parse is skipped entirely
  (never dispatched with empty params).
"""
from __future__ import annotations

import json
import re

_TOOL_TAG = re.compile(r"<(?:function|tool|tool_call)(?:=(\w+))?>", re.DOTALL)
_CLOSE_TAG = re.compile(r"</(?:function|tool|tool_call)>", re.DOTALL)
_CODEBLOCK_TOOL_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _find_balanced_json(text: str, start: int) -> tuple[int, int] | None:
    """Find a balanced {...} JSON object starting at or after ``start``.

    Returns (start_index, end_index_inclusive) of the outer object, or None
    if no balanced object can be found. Skips over characters until a ``{``
    is hit, then tracks brace depth. Handles nesting and ignores braces
    inside JSON string literals.
    """
    i = text.find("{", start)
    if i < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    j = i
    while j < len(text):
        ch = text[j]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i, j
        j += 1
    return None


def _find_enclosing_object(text: str, pos: int) -> tuple[int, int] | None:
    """Find the balanced JSON object that contains position ``pos``.

    Walks backwards from ``pos`` looking for an opening ``{``. Returns
    (open_index, close_index) of the outer object, or None.
    """
    # Walk back to the nearest ``{`` before ``pos``. Since the text is short
    # and we only have a handful of well-formed JSON objects, this heuristic
    # is sufficient.
    open_idx = text.rfind("{", 0, pos)
    if open_idx < 0:
        return None
    # Now scan forward from open_idx to find the matching close.
    depth = 0
    in_str = False
    escape = False
    j = open_idx
    while j < len(text):
        ch = text[j]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return open_idx, j
        j += 1
    return None


def _extract_tagged_json(text: str, pos: int) -> tuple[str | None, str | None]:
    """Extract tool name and balanced-JSON body from a <function=name> tag at pos."""
    open_m = _TOOL_TAG.match(text, pos)
    if not open_m:
        return None, None
    tool_name = open_m.group(1)
    start = open_m.end()
    close_m = _CLOSE_TAG.search(text, start)
    if not close_m:
        # No closing tag — preserve the tool name so the caller can decide.
        return tool_name, None
    body_start = start
    body_end = close_m.start()
    raw = text[body_start:body_end].strip()
    if not raw.startswith("{"):
        return tool_name, None
    pair = _find_balanced_json(raw, 0)
    if pair is None:
        return tool_name, None
    return tool_name, raw[pair[0] : pair[1] + 1]


def _iter_inline_tool_objects(text: str):
    """Yield balanced JSON objects that contain a ``"tool"`` key.

    Walks the text left-to-right, finding each balanced JSON object and
    yielding it if it parses to a dict with a ``"tool"`` field. Supports
    arbitrarily nested params (``{"tool":"x","params":{"y":1}}``).
    """
    pos = 0
    while pos < len(text):
        kw = text.find('"tool"', pos)
        if kw < 0:
            return
        # Find the balanced object that contains this ``"tool"`` key,
        # by walking backward to the enclosing ``{``.
        pair = _find_enclosing_object(text, kw)
        if pair is None:
            return
        s, e = pair
        candidate = text[s : e + 1]
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            pos = kw + len('"tool"')
            continue
        # Only yield if obj actually has a "tool" key
        if isinstance(obj, dict) and "tool" in obj:
            yield s, e, obj
            pos = e + 1
        else:
            # Not a tool call (probably an unrelated JSON whose nested
            # content happened to mention "tool" elsewhere). Skip past
            # the occurrence and keep scanning.
            pos = kw + len('"tool"')


def _extract_tool_calls(text: str) -> list[dict]:
    """Extract tool-call dicts from model text.

    Supports three formats:
    1. Tagged — ``<function=name>{...}</function>``
    2. Code-block — ````json { "tool": ..., "params": ... } ````
    3. Inline — any balanced JSON object containing a ``"tool"`` key.
    """
    seen = set()
    calls = []
    # Spans already claimed by the tagged/code-block passes; the inline
    # pass must not re-match the JSON inside them (a bare <function>
    # tag's whole-object params differ from the inner object's params,
    # so key-based dedup alone would double-dispatch).
    consumed: list[tuple[int, int]] = []

    # 1. Tagged
    pos = 0
    while True:
        match = _TOOL_TAG.search(text, pos)
        if not match:
            break
        tool_name, json_str = _extract_tagged_json(text, match.start())
        close_m = _CLOSE_TAG.search(text, match.end())
        consumed.append((match.start(), close_m.end() if close_m else match.end()))
        if json_str is None:
            # No balanced object in the tag body. One rescue attempt for
            # an unbalanced payload (`{"a": {"b": 1}` → append "}");
            # anything else (no close tag, non-JSON body) is skipped.
            if close_m:
                raw = text[match.end() : close_m.start()].strip()
                if raw.startswith("{"):
                    json_str = raw
        if json_str:
            try:
                params = json.loads(json_str)
            except json.JSONDecodeError:
                try:
                    params = json.loads(json_str.rstrip(" \t\n\r") + "}")
                except json.JSONDecodeError:
                    # Malformed JSON in tag → skip the call entirely
                    pos = match.end()
                    continue
            if not tool_name and isinstance(params, dict):
                tool_name = params.get("tool") or params.get("name", "")
            if tool_name and isinstance(params, dict):
                key = (tool_name, json.dumps(params, sort_keys=True))
                if key not in seen:
                    seen.add(key)
                    calls.append({"tool": tool_name, "params": params})
        pos = match.end()

    # 2. Code-block
    for match in _CODEBLOCK_TOOL_RE.finditer(text):
        consumed.append(match.span())
        try:
            obj = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        tn = obj.get("tool") or obj.get("name", "")
        if not tn:
            continue
        params = obj.get("params", {})
        if not isinstance(params, dict):
            continue
        key = (tn, json.dumps(params, sort_keys=True))
        if key not in seen:
            seen.add(key)
            calls.append({"tool": tn, "params": params})

    # 3. Inline (handles nested JSON)
    for s_idx, _e_idx, obj in _iter_inline_tool_objects(text):
        if any(c_start <= s_idx < c_end for c_start, c_end in consumed):
            continue
        tn = obj.get("tool") or obj.get("name", "")
        if not tn:
            continue
        params = obj.get("params", {})
        if not isinstance(params, dict):
            continue
        key = (tn, json.dumps(params, sort_keys=True))
        if key not in seen:
            seen.add(key)
            calls.append({"tool": tn, "params": params})

    return calls


def _clean_text(text: str) -> str:
    return re.sub(r"<function=\w+>.*?(</function>|$)", "", text, flags=re.DOTALL).strip()
