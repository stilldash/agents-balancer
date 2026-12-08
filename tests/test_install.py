import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT

# integrations_claude.main is the `install|uninstall SETTINGS_JSON COMMAND` entry point.
MERGE = ["-c", "import sys; from agents_balancer.integrations_claude import main; sys.exit(main(sys.argv[1:]))"]


class SettingsMergeTests(unittest.TestCase):
    def test_roundtrip_keeps_everything_else(self):
        d = Path(tempfile.mkdtemp())
        p = d / "settings.json"
        original = {"permissions": {"allow": ["Bash(ls)"], "defaultMode": "auto"},
                    "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}],
                              "SessionStart": [{"hooks": [{"type": "command", "command": "other"}]}]}}
        p.write_text(json.dumps(original))
        for _ in range(2):  # idempotent
            subprocess.run([sys.executable, *MERGE, "install", str(p), "/x/agents-balancer hook claude"], check=True,
                           capture_output=True)
        s = json.loads(p.read_text())
        self.assertEqual(s["permissions"], original["permissions"])
        self.assertEqual(len(s["hooks"]["PreToolUse"]), 2)
        ours = s["hooks"]["PreToolUse"][1]
        self.assertEqual(ours["matcher"], "Bash|mcp__blender__.*")
        self.assertEqual(ours["hooks"][0]["timeout"], 3600)
        for ev in ("PostToolUse", "PostToolUseFailure", "SessionEnd", "Stop", "UserPromptSubmit"):
            self.assertIn(ev, s["hooks"])
        self.assertTrue((d / "settings.json.bak-agents-balancer").exists())
        subprocess.run([sys.executable, *MERGE, "uninstall", str(p)], check=True, capture_output=True)
        self.assertEqual(json.loads(p.read_text()), original)


if __name__ == "__main__":
    unittest.main()
