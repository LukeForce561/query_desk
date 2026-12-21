"""Tests for the cloud-model provider prefill + key-clone flow.

These cover the pure-Python helpers added when the cloud form was upgraded
to:

  * Auto-prefill the Base URL when the user switches Provider in add mode
  * Refresh the known-models list with the new provider's curated models
  * Offer to clone the API key from any sibling model of the same provider
    (or same base URL for Custom endpoints) without leaking the key into
    the password field
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from query_desk.models import LLMModel
from query_desk.ui.sidebar import (
    _PROVIDER_PRESETS,
    _same_provider_siblings,
)


def _llm(name: str, provider_type: str, *, base_url: str | None = None, key: str = "sk-test") -> LLMModel:
    """Tiny factory that makes a valid LLMModel with the fields the helper cares about."""
    preset = next(
        (cfg for cfg in _PROVIDER_PRESETS.values() if cfg["provider_type"] == provider_type),
        None,
    )
    return LLMModel(
        id=f"id-{name}",
        name=name,
        provider_type=provider_type,
        api_key=key,
        base_url=base_url or (preset["base_url"] if preset else ""),
        model="m",
    )


class TestSameProviderSiblings:
    """Pure helper that drives the "Clone key from sibling" UI."""

    def _store(self, *models: LLMModel) -> MagicMock:
        s = MagicMock()
        s.list_llm_models.return_value = list(models)
        return s

    def test_no_siblings_returns_empty(self):
        store = self._store(_llm("a", "openai_compatible"))
        out = _same_provider_siblings(store, "openai_compatible", "https://api.example.com/v1")
        assert out == []

    def test_excludes_ollama_models(self):
        store = self._store(
            _llm("local", "ollama", key=""),
            _llm("cloud", "openai_compatible", base_url="https://api.openai.com/v1"),
        )
        out = _same_provider_siblings(store, "openai_compatible", "https://api.openai.com/v1")
        assert [m.name for m in out] == ["cloud"]

    def test_matches_same_provider_type(self):
        store = self._store(
            _llm("groq-1", "openai_compatible", base_url="https://api.groq.com/openai/v1"),
            _llm("anthropic", "anthropic", base_url="https://api.anthropic.com/v1"),
        )
        # Provider type "anthropic" should only see anthropic siblings
        out = _same_provider_siblings(store, "anthropic", "https://api.anthropic.com/v1")
        assert [m.name for m in out] == ["anthropic"]
        # openai_compatible at Groq base URL should see groq-1
        out = _same_provider_siblings(store, "openai_compatible", "https://api.groq.com/openai/v1")
        assert [m.name for m in out] == ["groq-1"]

    def test_custom_endpoint_matches_by_base_url(self):
        """Custom openai_compatible matches by normalized base URL, not provider type."""
        store = self._store(
            _llm("llm-stack-1", "openai_compatible", base_url="https://llm.example.com/v1/"),
            _llm("groq-1", "openai_compatible", base_url="https://api.groq.com/openai/v1"),
            _llm("openai-1", "openai_compatible", base_url="https://api.openai.com/v1"),
        )
        # Trailing slash on the new model's URL should still match.
        out = _same_provider_siblings(
            store, "openai_compatible", "https://llm.example.com/v1"
        )
        assert [m.name for m in out] == ["llm-stack-1"]

    def test_url_match_is_case_insensitive(self):
        store = self._store(
            _llm("z", "openai_compatible", base_url="HTTPS://API.OPENAI.COM/V1"),
        )
        out = _same_provider_siblings(store, "openai_compatible", "https://api.openai.com/v1")
        assert [m.name for m in out] == ["z"]

    def test_returns_multiple_siblings(self):
        store = self._store(
            _llm("a", "openai_compatible", base_url="https://api.groq.com/openai/v1"),
            _llm("b", "openai_compatible", base_url="https://api.groq.com/openai/v1"),
            _llm("c", "openai_compatible", base_url="https://api.openai.com/v1"),
        )
        out = _same_provider_siblings(store, "openai_compatible", "https://api.groq.com/openai/v1")
        names = sorted(m.name for m in out)
        assert names == ["a", "b"]


class TestProviderPresetsHaveBaseURL:
    """Sanity check: every non-Custom preset defines a base_url and a default model.

    The cloud form's auto-prefill relies on every preset providing both; a
    missing key would surface as an empty field that confuses the user.
    (The ``Custom`` preset is intentionally blank because users supply
    their own URL and model there.)
    """

    def test_all_presets_have_base_url_and_default_model(self):
        for name, cfg in _PROVIDER_PRESETS.items():
            if name == "Custom":
                # Custom is the user-supplied endpoint; no defaults expected.
                assert cfg.get("provider_type"), f"{name} missing provider_type"
                continue
            assert cfg.get("base_url"), f"{name} missing base_url"
            assert cfg.get("model"), f"{name} missing default model"
            assert cfg.get("provider_type"), f"{name} missing provider_type"


class TestCloudFormImports:
    """Smoke test: the upgraded form imports and accepts the expected signature.

    The form was split into two parts to satisfy Streamlit's "forms may
    only contain form widgets" rule:

    * ``_render_cloud_form_body`` — form-compatible widgets only (input
      boxes, sliders, the Save/Cancel submit buttons).
    * ``_render_cloud_helpers`` — regular ``st.button`` and ``st.selectbox``
      widgets (known-models Use buttons, sibling-key clone UI) that must
      live OUTSIDE the ``with st.form(...)`` block.
    """

    def test_cloud_form_body_importable(self):
        from query_desk.ui.sidebar import _render_cloud_form_body

        assert callable(_render_cloud_form_body)

    def test_cloud_helpers_importable(self):
        from query_desk.ui.sidebar import _render_cloud_helpers

        assert callable(_render_cloud_helpers)

    def test_form_body_has_provider_prefill_branch(self):
        """The form body must reference the previous-preset tracking keys.

        These are written/read to/from st.session_state to detect provider
        switches. If they ever get renamed the auto-prefill behavior will
        silently regress — this test catches that.
        """
        import inspect

        from query_desk.ui.sidebar import _render_cloud_form_body

        source = inspect.getsource(_render_cloud_form_body)
        assert "cloud_prev_preset_" in source, "Provider-change detection missing"
        assert "cloud_url_" in source, "Base URL auto-prefill missing"
        assert "cloud_model_" in source, "Model default-seed missing"
        # The form body must NOT contain regular ``st.button`` calls. Streamlit
        # forbids non-form widgets inside ``with st.form(...)``; the
        # ``st.form_submit_button`` is the only allowed button. We detect any
        # stray ``st.button`` by checking that the only button-shaped call
        # in the source is ``form_primary`` / ``form_secondary`` / a
        # ``form_submit_button`` reference.
        import re

        button_calls = re.findall(r"\bst\.button\s*\(", source)
        assert not button_calls, (
            f"Form body contains forbidden st.button call(s): {button_calls!r}. "
            "Move them to _render_cloud_helpers which renders OUTSIDE the form."
        )

    def test_form_body_uses_form_submit_buttons(self):
        """The Save / Cancel buttons must be ``form_submit_button`` variants."""
        import inspect

        from query_desk.ui.sidebar import _render_cloud_form_body

        source = inspect.getsource(_render_cloud_form_body)
        assert "form_primary(" in source, (
            "Form body must register a primary form-submit button."
        )

    def test_helpers_render_use_and_clone_buttons(self):
        """The helpers function owns the buttons that cannot live in a form."""
        import inspect

        from query_desk.ui.sidebar import _render_cloud_helpers

        source = inspect.getsource(_render_cloud_helpers)
        assert "cloud_known_use_" in source, "Known-models Use button missing"
        assert "cloud_clone_btn_" in source, "Key-clone button missing"
        assert "siblings" in source, "Sibling-key-clone branch missing"


class TestSiblingKeyCloneContract:
    """Verify the helper does not leak sibling keys until the form runs.

    The cloud form is the only place that calls ``get_credential`` for the
    sibling key. We don't exercise Streamlit here — we just confirm the
    helper is decoupled enough that ``store.list_llm_models()`` is the
    only store call it makes.
    """

    def test_helper_only_calls_list_llm_models(self):
        store = MagicMock()
        store.list_llm_models.return_value = []
        _same_provider_siblings(store, "openai_compatible", "https://x")
        store.list_llm_models.assert_called_once()
        # No other store methods should be touched.
        other_calls = [
            c for c in store.method_calls if c[0] != "list_llm_models"
        ]
        assert other_calls == []


if __name__ == "__main__":
    pytest.main([__file__, "-v"])