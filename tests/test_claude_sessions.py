import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401  (sets up a temporary home)
from agents_balancer import claude_sessions as cs
from agents_balancer import config as cfgmod, prefs

DESKTOP_CMD = ("/Users/me/Library/Application Support/Claude/claude-code-fixed/a/claude.app/Contents/MacOS/claude "
               "--output-format stream-json --verbose --input-format stream-json --resume=11111111-2222-3333-4444-555555555555")


class Proc:
    def __init__(self, command):
        self.command = command


def session(**over):
    now = time.time()
    s = {"harness": "claude-code", "id": "11111111-2222-3333-4444-555555555555", "live": True, "pids": [4242],
         "mem_mb": 400, "last_active": now - 3 * 3600, "cwd": "/Users/me/Projects/shop", "project": "shop",
         "title": "shop", "working": False, "working_since": None, "heavy": [], "in_turn": False, "queued": False,
         "desktop": True, "pinned": False, "focused_at": now - 3 * 3600}
    s.update(over)
    return s


class SettingsTests(unittest.TestCase):
    def setUp(self):
        prefs.save(claude_sessions={})

    def test_off_by_default(self):
        st = cs.settings(cfgmod.load())
        self.assertFalse(st["auto_unload"])
        self.assertFalse(st["include_pinned"])

    def test_panel_settings_override_and_lists_split(self):
        cfg = cfgmod.load()
        cs.save_settings(cfg, auto_unload=True, idle_minutes=30, deny="system-hub, memory")
        st = cs.settings(cfg)
        self.assertTrue(st["auto_unload"])
        self.assertEqual(st["idle_minutes"], 30)
        self.assertEqual(st["deny"], ["system-hub", "memory"])


class DesktopMetaTests(unittest.TestCase):
    def test_reads_title_pin_focus_by_claude_code_id(self):
        root = Path(tempfile.mkdtemp())
        d = root / "acct" / "org"
        d.mkdir(parents=True)
        (d / "local_abc.json").write_text(json.dumps({
            "sessionId": "local_abc", "cliSessionId": "cli-1", "priorCliSessionIds": ["cli-0"], "title": "⚙ system",
            "isStarred": True, "isArchived": False, "lastFocusedAt": 1796823885452, "cwd": "/p"}))
        meta = cs.desktop_meta(root)
        self.assertEqual(meta["cli-1"]["app_id"], "local_abc")
        self.assertTrue(meta["cli-1"]["pinned"])
        self.assertAlmostEqual(meta["cli-1"]["focused_at"], 1796823885.452, places=2)
        self.assertIn("cli-0", meta)

    def test_annotate_marks_desktop_process(self):
        cfg = cfgmod.load()
        meta = {"11111111-2222-3333-4444-555555555555": {"app_id": "local_x", "title": "Shop", "pinned": True,
                                                         "focused_at": 1.0}}
        ss = cs.annotate(cfg, [session(desktop=None, pids=[90001])], procs={90001: Proc(DESKTOP_CMD)}, meta=meta)
        self.assertTrue(ss[0]["desktop"])
        self.assertTrue(ss[0]["pinned"])
        self.assertEqual(ss[0]["app_id"], "local_x")
        ss = cs.annotate(cfg, [session(desktop=None, pids=[90002])], procs={90002: Proc("claude --resume x")}, meta={})
        self.assertFalse(ss[0]["desktop"])


class BlockTests(unittest.TestCase):
    def setUp(self):
        self.st = dict(cs.DEFAULTS)
        self.now = time.time()

    def test_idle_desktop_session_qualifies(self):
        self.assertEqual(cs.block_reasons(session(), self.st, self.now), (None, None))

    def test_never_while_working_or_running_something(self):
        for over, why in [({"in_turn": True}, "working"), ({"working": True}, "working"),
                          ({"heavy": ["blender -b x"]}, "background"), ({"queued": True}, "queued"),
                          ({"live": False}, "not_live")]:
            self.assertEqual(cs.block_reasons(session(**over), self.st, self.now), (why, why), over)

    def test_automatic_only_guards(self):
        cases = [({"pinned": True}, "pinned"), ({"focused_at": self.now - 60}, "on_screen"),
                 ({"last_active": self.now - 600}, "not_idle"), ({"desktop": False}, "terminal")]
        for over, why in cases:
            self.assertEqual(cs.block_reasons(session(**over), self.st, self.now), (None, why), over)

    def test_lists(self):
        st = dict(self.st, deny=["shop"])
        self.assertEqual(cs.block_reasons(session(), st, self.now)[1], "denied")
        st = dict(self.st, allow=["other-*"])
        self.assertEqual(cs.block_reasons(session(), st, self.now)[1], "not_allowed")
        st = dict(self.st, allow=["*/projects/shop"])
        self.assertIsNone(cs.block_reasons(session(), st, self.now)[1])

    def test_pinned_with_setting(self):
        st = dict(self.st, include_pinned=True)
        self.assertIsNone(cs.block_reasons(session(pinned=True), st, self.now)[1])


class UnloadTests(unittest.TestCase):
    def setUp(self):
        prefs.save(claude_sessions={})
        self.cfg = cfgmod.load()
        self.ended = []

    def _end(self, pid):
        self.ended.append(pid)
        return True

    def _ss(self, *sessions):
        now = time.time()
        st = cs.settings(self.cfg)
        for s in sessions:
            s["unload_block"], s["unload_auto_block"] = cs.block_reasons(s, st, now)
        return list(sessions)

    def test_manual_frees_pinned_but_never_a_working_one(self):
        ss = self._ss(session(id="a", pids=[1], pinned=True), session(id="b", pids=[2], in_turn=True))
        res = cs.unload(self.cfg, ["a", "b"], sessions=ss, end=self._end)
        self.assertEqual(self.ended, [1])
        self.assertEqual([x["id"] for x in res["unloaded"]], ["a"])
        self.assertEqual(res["skipped"][0]["reason"], "working")

    def test_by_desktop_app_id(self):
        ss = self._ss(session(id="cli", app_id="local_z", pids=[7]))
        cs.unload(self.cfg, ["local_z"], sessions=ss, end=self._end)
        self.assertEqual(self.ended, [7])

    def test_automatic_pass_skips_pinned_and_respects_limit(self):
        now = time.time()
        ss = self._ss(session(id="a", pids=[1], last_active=now - 9000), session(id="b", pids=[2], last_active=now - 8000),
                      session(id="c", pids=[3], pinned=True))
        res = cs.unload(self.cfg, None, auto=True, sessions=ss, limit=1, end=self._end)
        self.assertEqual(self.ended, [1])  # the longest idle first
        self.assertEqual(len(res["unloaded"]), 1)

    def test_dry_run_ends_nothing(self):
        res = cs.unload(self.cfg, None, auto=True, dry_run=True, sessions=self._ss(session()), end=self._end)
        self.assertEqual(self.ended, [])
        self.assertTrue(res["message"].startswith("Would free 1"))

    def test_auto_tick_off_by_default_and_waits_for_pressure(self):
        cs._last_auto["t"] = 0
        self.assertIsNone(cs.auto_tick(self.cfg, 5, sessions=self._ss(session()), end=self._end))
        cs.save_settings(self.cfg, auto_unload=True)
        self.assertIsNone(cs.auto_tick(self.cfg, 60, sessions=self._ss(session()), end=self._end))  # memory is fine
        res = cs.auto_tick(self.cfg, 10, sessions=self._ss(session()), end=self._end)
        self.assertEqual(len(res["unloaded"]), 1)
        self.assertIsNone(cs.auto_tick(self.cfg, 10, sessions=self._ss(session()), end=self._end))  # cooldown

    def test_real_process_ends(self):
        import subprocess
        import sys
        import threading
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        threading.Thread(target=p.wait, daemon=True).start()  # reap it, as the desktop app does
        try:
            self.assertTrue(cs._end(p.pid))
        finally:
            p.kill() if p.poll() is None else None
            p.wait()

    def tearDown(self):
        prefs.save(claude_sessions={})


@unittest.skipIf(os.name == "nt", "the desktop pattern uses POSIX paths here")
class PatternTests(unittest.TestCase):
    def test_terminal_claude_is_not_desktop(self):
        self.assertTrue(cs.DESKTOP_RX.search(DESKTOP_CMD))
        self.assertIsNone(cs.DESKTOP_RX.search("/opt/homebrew/bin/claude --resume 123"))
        self.assertIsNone(cs.DESKTOP_RX.search("node /usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.js"))


if __name__ == "__main__":
    unittest.main()
