"""Tests for T2.1 — Kaggle dataset plugin."""
import pytest
from pathlib import Path


def test_parse_slug_from_url():
    from query_desk.plugins.builtins.kaggle_dataset import _parse_slug
    assert _parse_slug("https://www.kaggle.com/datasets/ruchi798/taylor-swift-all-lyrics") == "ruchi798/taylor-swift-all-lyrics"


def test_parse_slug_direct():
    from query_desk.plugins.builtins.kaggle_dataset import _parse_slug
    assert _parse_slug("ruchi798/taylor-swift-all-lyrics") == "ruchi798/taylor-swift-all-lyrics"


def test_parse_slug_invalid():
    from query_desk.plugins.builtins.kaggle_dataset import _parse_slug
    with pytest.raises(ValueError, match="Could not parse"):
        _parse_slug("just-a-name")


def test_safe_table_name():
    from query_desk.plugins.builtins.kaggle_dataset import _safe_table_name
    assert _safe_table_name("Taylor Swift All Lyrics!") == "taylor_swift_all_lyrics"
    assert _safe_table_name("data-2024") == "data_2024"
    assert _safe_table_name("") == "kaggle_data"


def test_check_credentials_no_env(monkeypatch):
    from query_desk.plugins.builtins import kaggle_dataset
    monkeypatch.delenv("KAGGLE_USERNAME", raising=False)
    monkeypatch.delenv("KAGGLE_KEY", raising=False)
    nonexistent = Path("/tmp/no_kaggle_creds_here_xyz123")
    monkeypatch.setattr(Path, "home", lambda: nonexistent)
    assert kaggle_dataset._check_credentials() is False


def test_check_credentials_with_env(monkeypatch):
    from query_desk.plugins.builtins import kaggle_dataset
    monkeypatch.setenv("KAGGLE_USERNAME", "testuser")
    monkeypatch.setenv("KAGGLE_KEY", "testkey")
    assert kaggle_dataset._check_credentials() is True


def test_plugin_schema_has_required_fields():
    from query_desk.plugins.builtins import kaggle_dataset
    assert "dataset_slug" in kaggle_dataset.PARAMETERS_SCHEMA["required"]
    assert "dataset_slug" in kaggle_dataset.PARAMETERS_SCHEMA["properties"]
    assert "table_name" in kaggle_dataset.PARAMETERS_SCHEMA["properties"]


def test_plugin_execute_without_slug_returns_error():
    from query_desk.plugins.builtins import kaggle_dataset
    from query_desk.plugins import PluginContext
    ctx = PluginContext(last_df=None, last_sql=None, conversation_id=None, store=None)
    result = kaggle_dataset.execute({}, ctx)
    assert result["success"] is False
    assert "dataset_slug" in result["error"]


def test_plugin_execute_without_kaggle_installed(monkeypatch):
    from query_desk.plugins.builtins import kaggle_dataset
    from query_desk.plugins import PluginContext
    monkeypatch.setattr(kaggle_dataset, "_check_kaggle_installed", lambda: False)
    ctx = PluginContext(last_df=None, last_sql=None, conversation_id=None, store=None)
    result = kaggle_dataset.execute({"dataset_slug": "owner/name"}, ctx)
    assert result["success"] is False
    assert "kaggle" in result["error"].lower()
