"""Task ④: shared session-state helpers (query_desk.state) and the pure
tool-call parser (query_desk.tools.tool_call_parser).

Covers:
- parser: the 3 wire formats (`<function=x>{json}</function>`, ```json
  fenced, inline `{"tool": ...}`), dedup, malformed-JSON fallbacks,
  `_clean_text` tag stripping — semantics are PINNED here: changing the
  regexes breaks these tests (ablation-verified). Merged-parser note:
  canvas-first's balanced-brace extraction wins over main's flat inline
  regex (nested inline params match) and its malformed-tag skip wins
  over main's empty-params dispatch; both are pinned below.
- state: per-conversation `_set_last`/`_get_last` isolation, the Ollama
  30s TTL cache (hit/miss/failure-caching), `_refresh_local_schema`
  smoke, and static guards that the app ⇄ sidebar cycle stays broken.
"""
from __future__ import annotations

import sys
import time as _time
import types
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import streamlit as st
from sqlalchemy import text

from query_desk.db import ConversationStore
from query_desk.models import Connection
from query_desk.tools.sql_executor import SQLExecutor
from query_desk.tools.tool_call_parser import _clean_text, _extract_tool_calls
from query_desk.state import (
    _get_last,
    _ollama_models_cached,
    _refresh_local_schema,
    _set_last,
)

TOUCHED_KEYS = (
    "last_df_by_conv",
    "last_sql_by_conv",
    "query_history",
    "ollama_cache",
    "sql_executor",
    "store",
)


@pytest.fixture(autouse=True)
def _clean_session_state():
    """Run each test with a fresh set of the session keys it touches and
    leave no residue for other test modules (works outside a Streamlit
    runtime — same mechanism test_result_fidelity relies on)."""
    for k in TOUCHED_KEYS:
        if k in st.session_state:
            del st.session_state[k]
    yield
    for k in TOUCHED_KEYS:
        if k in st.session_state:
            del st.session_state[k]


# ---------------------------------------------------------------------------
# Parser: the three formats
# ---------------------------------------------------------------------------

def test_extract_tag_format():
    text_in = 'Sure:\n<function=run_sql>{"sql": "SELECT 1", "connection": "_local"}</function>'
    calls = _extract_tool_calls(text_in)
    assert calls == [
        {"tool": "run_sql", "params": {"sql": "SELECT 1", "connection": "_local"}}
    ]


def test_extract_tag_tool_aliases():
    """`<tool=...>` and `<tool_call=...>` are accepted aliases of `<function=...>`."""
    assert _extract_tool_calls('<tool=fetch>{"url": "x"}</tool>') == [
        {"tool": "fetch", "params": {"url": "x"}}
    ]
    assert _extract_tool_calls('<tool_call=fetch>{"url": "x"}</tool_call>') == [
        {"tool": "fetch", "params": {"url": "x"}}
    ]


def test_extract_tag_name_from_params_when_tag_has_none():
    r"""Bare `<function>` with no `=\w+` name: the tool name comes out of
    the JSON (`tool` or `name` key) — and `params` is the WHOLE object."""
    calls = _extract_tool_calls('<function>{"tool": "run_sql", "params": {"a": 1}}</function>')
    assert calls == [
        {"tool": "run_sql", "params": {"tool": "run_sql", "params": {"a": 1}}}
    ]


def test_extract_tag_malformed_json_appends_brace_fallback():
    """Unbalanced braces: first `json.loads` fails, the `+ "}"` retry
    rescues `{"a": {"b": 1}` → `{"a": {"b": 1}}`."""
    calls = _extract_tool_calls('<function=run_sql>{"a": {"b": 1}</function>')
    assert calls == [{"tool": "run_sql", "params": {"a": {"b": 1}}}]


def test_extract_tag_unrecoverable_json_is_skipped():
    """Merged canvas semantics: a tagged payload that does not parse
    (even after the `+ "}"` rescue) is skipped entirely — never
    dispatched with empty params. (Main's parser dispatched
    `params={}`; canvas-first skipped, and test_app_helpers pins the
    skip, so the merged parser keeps the safer behavior.)"""
    assert _extract_tool_calls('<function=run_sql>{not json}</function>') == []


def test_extract_codeblock_format():
    fenced = '```json\n{"tool": "run_sql", "params": {"sql": "SELECT 1"}}\n```'
    calls = _extract_tool_calls(fenced)
    assert calls == [{"tool": "run_sql", "params": {"sql": "SELECT 1"}}]


def test_extract_inline_format():
    """The inline regex matches FLAT objects only (`[^{}]*` cannot cross a
    nested brace) — `{"tool": ...}` with `tool` as a literal key."""
    text_in = 'Run this: {"tool": "list_tables", "connection": "_local"} ok?'
    calls = _extract_tool_calls(text_in)
    # No "params" key in the object → params defaults to {}.
    assert calls == [{"tool": "list_tables", "params": {}}]


def test_extract_inline_nested_params_matched():
    """Merged canvas semantics: inline extraction is balanced-brace
    based, so a NESTED params dict IS matched. (Main's flat
    _INLINE_TOOL_RE could not see it; canvas-first could, and
    test_app_helpers pins the nested match.)"""
    calls = _extract_tool_calls('Run: {"tool": "x", "params": {"a": 1}} done')
    assert calls == [{"tool": "x", "params": {"a": 1}}]


def test_extract_malformed_codeblock_skipped():
    assert _extract_tool_calls('```json {broken json}\n```') == []


def test_extract_plain_text_returns_no_calls():
    assert _extract_tool_calls("Just prose, no tool calls here.") == []


# ---------------------------------------------------------------------------
# Parser: dedup
# ---------------------------------------------------------------------------

def test_dedup_same_call_across_tag_and_codeblock():
    """The identical (tool, params) emitted in two formats dispatches once."""
    text_in = (
        '<function=run_sql>{"sql": "SELECT 1"}</function>'
        '```json\n{"tool": "run_sql", "params": {"sql": "SELECT 1"}}\n```'
    )
    calls = _extract_tool_calls(text_in)
    assert calls == [{"tool": "run_sql", "params": {"sql": "SELECT 1"}}]


def test_dedup_identical_inline_repeats():
    call = '{"tool": "list_tables"}'
    assert len(_extract_tool_calls(f"{call} and again {call}")) == 1


def test_distinct_params_are_not_deduped():
    text_in = (
        '<function=run_sql>{"sql": "SELECT 1"}</function>'
        '<function=run_sql>{"sql": "SELECT 2"}</function>'
    )
    assert len(_extract_tool_calls(text_in)) == 2


# ---------------------------------------------------------------------------
# Parser: _clean_text
# ---------------------------------------------------------------------------

def test_clean_text_strips_closed_tag():
    raw = 'Here is your answer.\n\n<function=run_sql>{"sql": "SELECT 1"}</function>\n\nDone.'
    assert _clean_text(raw) == "Here is your answer.\n\n\n\nDone."


def test_clean_text_strips_unterminated_tag_to_end():
    """A tag with no closing tag is cut to end-of-string (`$` alternative)."""
    raw = 'Lead-in <function=run_sql>{"sql": "SELECT'
    assert _clean_text(raw) == "Lead-in"


def test_clean_text_leaves_plain_text_alone():
    assert _clean_text("  no tags at all  ") == "no tags at all"


def test_app_reexports_parser_symbols():
    """app.py must keep importing the moved symbols so its call sites
    (and any old references) resolve to the SAME objects."""
    from query_desk import app as app_mod
    from query_desk.tools import tool_call_parser as parser_mod

    assert app_mod._extract_tool_calls is parser_mod._extract_tool_calls
    assert app_mod._clean_text is parser_mod._clean_text


# ---------------------------------------------------------------------------
# State: per-conversation last-result isolation
# ---------------------------------------------------------------------------

def _fresh_conv_dicts():
    st.session_state.last_df_by_conv = {}
    st.session_state.last_sql_by_conv = {}


def test_set_get_last_roundtrip_and_per_conversation_isolation():
    _fresh_conv_dicts()
    df_a = pd.DataFrame({"x": [1, 2]})
    df_b = pd.DataFrame({"y": [3]})

    _set_last(df_a, "SELECT a FROM t", "conv-a")
    _set_last(df_b, "SELECT b FROM t", "conv-b")

    got_a, sql_a = _get_last("conv-a")
    got_b, sql_b = _get_last("conv-b")

    assert got_a.equals(df_a) and sql_a == "SELECT a FROM t"
    assert got_b.equals(df_b) and sql_b == "SELECT b FROM t"
    # Key names unchanged: the per-conv dicts are exactly what app.py inits.
    assert set(st.session_state.last_df_by_conv) == {"conv-a", "conv-b"}
    assert set(st.session_state.last_sql_by_conv) == {"conv-a", "conv-b"}


def test_get_last_unknown_conversation_returns_none_pair():
    _fresh_conv_dicts()
    assert _get_last("nope") == (None, None)


# ---------------------------------------------------------------------------
# State: Ollama TTL cache
# ---------------------------------------------------------------------------

class _FakeOllama:
    """Stub for the `ollama` module with a controllable `.Client().list()`."""

    def __init__(self):
        self.calls = 0
        self.fail = False

    def Client(self):  # noqa: N802 — mirrors ollama.Client
        outer = self

        class _Client:
            def list(self):
                outer.calls += 1
                if outer.fail:
                    raise ConnectionError("ollama down")
                return SimpleNamespace(models=[SimpleNamespace(model="llama3.2")])

        return _Client()


def _install_fake_ollama(monkeypatch) -> _FakeOllama:
    fake = _FakeOllama()
    mod = types.ModuleType("ollama")
    mod.Client = fake.Client
    monkeypatch.setitem(sys.modules, "ollama", mod)
    return fake


def _freeze_clock(monkeypatch, start: float):
    now = {"t": start}
    monkeypatch.setattr(_time, "time", lambda: now["t"])
    return now


def test_ollama_cache_hits_within_ttl_and_refetches_after(monkeypatch):
    fake = _install_fake_ollama(monkeypatch)
    now = _freeze_clock(monkeypatch, 1_000_000.0)

    first = _ollama_models_cached()
    assert first == ["llama3.2"] and fake.calls == 1

    # Inside the 30s TTL: served from cache, Ollama not hit again.
    now["t"] += 29
    assert _ollama_models_cached() == ["llama3.2"]
    assert fake.calls == 1

    # Past the TTL: refetch.
    now["t"] += 2  # t0 + 31 > t0 + 30
    assert _ollama_models_cached() == ["llama3.2"]
    assert fake.calls == 2
    # Cache structure unchanged: {ts, models}.
    assert st.session_state["ollama_cache"]["ts"] == now["t"]


def test_ollama_cache_caches_failures_until_ttl_expires(monkeypatch):
    fake = _install_fake_ollama(monkeypatch)
    now = _freeze_clock(monkeypatch, 500_000.0)
    fake.fail = True

    assert _ollama_models_cached() is None
    assert fake.calls == 1

    # Within TTL even a now-healthy Ollama stays cached as None.
    fake.fail = False
    now["t"] += 10
    assert _ollama_models_cached() is None
    assert fake.calls == 1

    # After TTL it recovers.
    now["t"] += 25
    assert _ollama_models_cached() == ["llama3.2"]
    assert fake.calls == 2


# ---------------------------------------------------------------------------
# State: _refresh_local_schema smoke
# ---------------------------------------------------------------------------

def _local_engine(tmp_path) -> SQLExecutor:
    ex = SQLExecutor()
    ex.register_engine("_local", f"duckdb:///{tmp_path}/local.duckdb", "duckdb")
    eng = ex._engines["_local"]
    with eng.connect() as conn:
        conn.execute(text("CREATE TABLE smoke (id INTEGER, name VARCHAR)"))
        conn.execute(text("INSERT INTO smoke VALUES (1, 'a')"))
        conn.commit()
    return ex


def test_refresh_local_schema_updates_local_connection_snapshot(tmp_path):
    ex = _local_engine(tmp_path)
    store = ConversationStore(db_path=str(tmp_path / "store.duckdb"))
    store.add_connection(
        Connection(
            name="_local",
            dialect="duckdb",
            connection_string=f"duckdb:///{tmp_path}/local.duckdb",
            schema_snapshot=[],
        )
    )
    st.session_state.sql_executor = ex
    st.session_state.store = store

    _refresh_local_schema()

    local = next(c for c in store.list_connections() if c.name == "_local")
    tables = {s.get("table") for s in (local.schema_snapshot or [])}
    assert "smoke" in tables


def test_refresh_local_schema_noop_without_local_engine():
    st.session_state.sql_executor = SQLExecutor()  # no engines registered
    st.session_state.store = ConversationStore(db_path=":memory:")
    # Must return silently, not raise.
    assert _refresh_local_schema() is None


# ---------------------------------------------------------------------------
# Static guards: the app ⇄ sidebar cycle must stay broken
# ---------------------------------------------------------------------------

def _imported_modules(py_file: Path) -> set[str]:
    """Module names from every import statement in a file (AST-based so
    docstrings/comments mentioning module names can't false-positive)."""
    import ast

    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
        elif isinstance(node, ast.Import):
            mods.update(alias.name for alias in node.names)
    return mods


def test_sidebar_never_imports_app():
    import query_desk.ui.sidebar as sidebar_mod

    mods = _imported_modules(Path(sidebar_mod.__file__))
    assert not [m for m in mods if m == "query_desk.app" or m.startswith("query_desk.app.")]
    assert not [m for m in mods if m == "query_desk"]  # `from query_desk import app`
    # It must import its helpers from the new shared module instead.
    import query_desk.state as state_mod

    assert "query_desk.state" in mods
    assert state_mod is not None


def test_state_module_imports_nothing_from_app_or_ui():
    import query_desk.state as state_mod

    mods = _imported_modules(Path(state_mod.__file__))
    assert not [m for m in mods if m.startswith("query_desk.app")]
    assert not [m for m in mods if m.startswith("query_desk.ui")]
    assert not [m for m in mods if m == "query_desk"]


def test_state_imports_resolve_in_app_and_sidebar():
    """The helpers are single-sourced: app and sidebar bind the SAME objects."""
    from query_desk import app as app_mod
    import query_desk.ui.sidebar as sidebar_mod
    import query_desk.state as state_mod

    assert app_mod._set_last is state_mod._set_last
    assert app_mod._get_last is state_mod._get_last
    assert app_mod._refresh_local_schema is state_mod._refresh_local_schema
    assert app_mod._ollama_models_cached is state_mod._ollama_models_cached
    assert sidebar_mod._set_last is state_mod._set_last
    assert sidebar_mod._refresh_local_schema is state_mod._refresh_local_schema
    assert sidebar_mod._ollama_models_cached is state_mod._ollama_models_cached
