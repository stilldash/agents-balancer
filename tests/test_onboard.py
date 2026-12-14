"""First run (one Start button) and notifications routed through the desktop app."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents_balancer import notes, onboard, prefs  # noqa: E402
from agents_balancer import config as cfgmod  # noqa: E402


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ab-onb-"))
        self.env = mock.patch.dict(os.environ, {
            "AGENTS_BALANCER_HOME": str(self.tmp / "state"),
            "HERMES_HOME": str(self.tmp / ".hermes"),
            "HOME": str(self.tmp), "USERPROFILE": str(self.tmp),
            "CLAUDE_SETTINGS": str(self.tmp / ".claude" / "settings.json"),
            "PI_EXT_DIR": str(self.tmp / ".pi" / "agent" / "extensions"),
            "OPENCODE_PLUGIN_DIR": str(self.tmp / ".config" / "opencode" / "plugins"),
            "AGENTS_BALANCER_TRASH": str(self.tmp / ".Trash"),
        })
        self.env.start()
        os.environ.pop("AGENTS_BALANCER_NO_NOTIFY", None)

    def tearDown(self):
        self.env.stop()


class OnboardTests(Home):
    def test_finds_only_agents_with_a_config_folder(self):
        self.assertEqual(onboard.present_agents(), [])
        (self.tmp / ".claude").mkdir()
        (self.tmp / ".pi").mkdir()
        self.assertEqual(onboard.present_agents(), ["claude", "pi"])
        (self.tmp / ".gemini").mkdir()
        self.assertNotIn("antigravity", onboard.present_agents())
        self.assertNotIn("gemini", onboard.present_agents())
        (self.tmp / ".gemini" / "antigravity").mkdir()
        self.assertIn("antigravity", onboard.present_agents())
        self.assertNotIn("gemini", onboard.present_agents())
        (self.tmp / ".kimi-code").mkdir()
        (self.tmp / ".qwen").mkdir()
        (self.tmp / ".zcode").mkdir()
        for a in ("kimi", "qwen", "zai"):
            self.assertIn(a, onboard.present_agents())

    def test_not_done_until_start_or_an_agent_is_connected(self):
        self.assertFalse(onboard.status({})["done"])
        self.assertTrue(onboard.status({"claude": True})["done"])
        self.assertFalse(onboard.status({"service": True})["done"])

    def test_start_connects_found_agents_and_turns_on_pausing(self):
        (self.tmp / ".claude").mkdir()
        cfg = cfgmod.load()
        r = onboard.start(cfg)
        self.assertTrue(r["ok"], r)
        self.assertIn("Claude Code", r["message"])
        hooks = json.loads((self.tmp / ".claude" / "settings.json").read_text())["hooks"]
        self.assertTrue(hooks)
        self.assertTrue(prefs.load()["onboarded"])
        self.assertTrue(prefs.enforce(cfg))
        self.assertTrue(onboard.status({})["done"])


class NotesTests(Home):
    def test_without_the_app_nothing_is_spooled(self):
        with mock.patch.object(notes.subprocess, "Popen") as po:
            notes.notify("t", "x")
        self.assertEqual(notes.take(), [])
        self.assertEqual(po.called, sys.platform == "darwin")

    def test_with_the_app_notifications_go_to_it_once(self):
        notes.mark_app(True)
        self.assertTrue(notes.app_running())
        with mock.patch.object(notes.subprocess, "Popen") as po:
            notes.notify("Agents Balancer", "Saved work finished: 2 tasks.")
        po.assert_not_called()
        self.assertEqual(notes.take(), [{"title": "Agents Balancer", "text": "Saved work finished: 2 tasks."}])
        self.assertEqual(notes.take(), [])
        notes.mark_app(False)
        self.assertFalse(notes.app_running())

    def test_old_notifications_are_dropped(self):
        notes.mark_app(True)
        p = cfgmod.home() / "notify.jsonl"
        p.write_text(json.dumps({"title": "a", "text": "old", "t": time.time() - 3600}) + "\n")
        self.assertEqual(notes.take(), [])
        notes.mark_app(False)


class RecentTests(unittest.TestCase):
    def test_keeps_one_point_per_10_s_for_30_min(self):
        from agents_balancer import api
        api._recent.clear()
        t = 1000.0
        for i in range(400):
            api._remember({"free_pct": 40, "swap_gb": 1.5, "cpu_pct": 12}, t + i * 5)
        r = api.recent()
        self.assertEqual(r[-1], {"t": t + 399 * 5 - 5, "mem": 60.0, "swap": 1.5, "cpu": 12})
        self.assertLessEqual(r[-1]["t"] - r[0]["t"], api.RECENT_S)
        self.assertTrue(all(b["t"] - a["t"] >= api.RECENT_STEP_S for a, b in zip(r, r[1:])))
        api._recent.clear()


if __name__ == "__main__":
    unittest.main()
