"""Tests for T1.4 — Platform connector gap fixes."""
import pytest
from query_desk.ui.sidebar import _PLATFORM_PRESETS, _platform_connector_class


def test_stripe_in_presets():
    assert "stripe" in _PLATFORM_PRESETS
    assert _PLATFORM_PRESETS["stripe"]["label"] == "Stripe"


def test_all_four_platforms_have_connector_classes():
    for platform in ("salesforce", "hubspot", "stripe", "zendesk"):
        cls = _platform_connector_class(platform)
        assert cls is not None


def test_unknown_platform_raises():
    with pytest.raises(ValueError, match="Unsupported platform"):
        _platform_connector_class("twitter")


def test_hubspot_plugin_has_federation_params():
    from query_desk.plugins.builtins import hubspot
    props = hubspot.PARAMETERS_SCHEMA["properties"]
    assert "pin_to_federation" in props
    assert "view_name" in props
    assert "pinned" in props


def test_stripe_plugin_has_federation_params():
    from query_desk.plugins.builtins import stripe
    props = stripe.PARAMETERS_SCHEMA["properties"]
    assert "pin_to_federation" in props
    assert "view_name" in props
    assert "pinned" in props


def test_zendesk_plugin_has_federation_params():
    from query_desk.plugins.builtins import zendesk
    props = zendesk.PARAMETERS_SCHEMA["properties"]
    assert "pin_to_federation" in props
    assert "view_name" in props
    assert "pinned" in props
