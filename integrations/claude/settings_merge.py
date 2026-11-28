"""Add or remove agents-balancer hooks in a Claude Code settings.json without touching anything else.

    python3 settings_merge.py install|uninstall SETTINGS_JSON "COMMAND"

Thin wrapper around agents_balancer.integrations_claude (`agents-balancer install` uses the same code).
"""
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
if (SRC / "agents_balancer").is_dir():
    sys.path.insert(0, str(SRC))

from agents_balancer.integrations_claude import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
