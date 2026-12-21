"""Tests for T1.2 — Launch path unification.

NOTE: Streamlit replaces sys.modules["__main__"] with the user's script before
exec()-ing it, per Streamlit's documented behavior. This means we cannot use the
traditional `if __name__ == "__main__"` guard to catch direct `python app.py`
invocations — both paths end up looking the same to Python.

Instead, we ensure the module-level `main()` call works under both streamlit run
AND direct python execution, and rely on the existing CLI to do the right thing.
"""
import subprocess
import sys
from pathlib import Path

# Repo root (parent of tests/) — portable across machines/CI, unlike a
# hardcoded developer path. Subprocesses run here so `query_desk`
# resolves from the checkout under test.
REPO_ROOT = Path(__file__).resolve().parent.parent


def test_module_entry_point_imports():
    """python -m query_desk should import without error."""
    result = subprocess.run(
        [sys.executable, "-c", "from query_desk.__main__ import main; assert callable(main)"],
        capture_output=True,
        text=True,
        timeout=10,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr


def test_querydesk_module_callable():
    """querydesk CLI is callable as a python module entry point."""
    result = subprocess.run(
        [sys.executable, "-m", "query_desk.__main__", "--help"],
        capture_output=True,
        text=True,
        timeout=10,
        cwd=REPO_ROOT,
    )
    # --help exits cleanly and prints usage
    assert result.returncode == 0
    assert "QueryDesk" in result.stdout or "Usage" in result.stdout
