"""Tests for T1.1 — Runtime error containment."""
import json
from pathlib import Path
from unittest.mock import MagicMock


def test_log_crash_writes_ndjson(tmp_path, monkeypatch):
    """_log_crash appends a JSON line to crashes.ndjson."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from query_desk.app import _log_crash
    exc = ValueError("test error")
    _log_crash(exc, {"context": "test"})
    crash_file = tmp_path / ".querydesk" / "crashes.ndjson"
    assert crash_file.exists()
    line = crash_file.read_text().strip()
    record = json.loads(line)
    assert record["exception_type"] == "ValueError"
    assert record["message"] == "test error"
    assert record["context"]["context"] == "test"
    assert "traceback" in record


def test_log_crash_never_raises(tmp_path, monkeypatch):
    """_log_crash must not raise even if the filesystem is broken."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    crash_dir = tmp_path / ".querydesk"
    crash_dir.mkdir(parents=True)
    crash_file = crash_dir / "crashes.ndjson"
    crash_file.touch()
    crash_file.chmod(0o444)
    from query_desk.app import _log_crash
    # should not raise
    _log_crash(ValueError("test"), {})


def test_agent_router_handles_invalid_sql():
    """When SQL is not read-only, the router returns success=False."""
    from query_desk.tools.agent_router import AgentRouter
    router = AgentRouter(MagicMock())
    # Insert (non-read-only) SQL should be rejected before execution
    result = router.execute_tool("run_sql", {
        "connection": "_local",
        "sql": "INSERT INTO foo VALUES (1)",
    })
    assert result["success"] is False
    assert "error" in result
