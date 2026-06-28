from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main():
    args = sys.argv[1:]

    if "--help" in args or "-h" in args:
        print("QueryDesk — Local-first, agentic BI harness")
        print()
        print("Usage:")
        print("  querydesk          Launch the web interface")
        print("  querydesk --help   Show this help")
        print()
        print("After launching, open http://localhost:8501 in your browser.")
        return

    db_dir = Path.home() / ".querydesk"
    db_dir.mkdir(parents=True, exist_ok=True)

    secrets_path = db_dir / "secrets.yaml"
    if not secrets_path.exists():
        secrets_path.write_text("# QueryDesk secrets\n# Add API keys here or use the UI settings panel\n")
        secrets_path.chmod(0o600)

    streamlit_script = Path(__file__).parent / "app.py"

    env = os.environ.copy()
    env["STREAMLIT_SERVER_ADDRESS"] = "127.0.0.1"
    env["STREAMLIT_SERVER_ENABLE_CORS"] = "false"
    env["STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION"] = "true"
    env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    env["STREAMLIT_SERVER_HEADLESS"] = "true"
    env["STREAMLIT_THEME_BASE"] = "dark"
    env["STREAMLIT_CLIENT_TOOLBAR_MODE"] = "minimal"

    print("◈ QueryDesk — Local-First Agentic BI")
    print("   Starting on http://localhost:8501")
    print("   Press Ctrl+C to stop.")

    cmd = [sys.executable, "-m", "streamlit", "run", str(streamlit_script)]

    try:
        subprocess.run(cmd, env=env)
    except KeyboardInterrupt:
        print("\nShutting down QueryDesk.")
    except FileNotFoundError:
        print("Error: streamlit not found. Install with: pip install streamlit")
        sys.exit(1)


if __name__ == "__main__":
    main()
