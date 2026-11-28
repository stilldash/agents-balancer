import os
import tempfile
import unittest
from datetime import datetime

from helpers import make_queue
from agents_balancer import priorities


class PriorityTests(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("AGENTS_BALANCER_HOME")
        os.environ["AGENTS_BALANCER_HOME"] = tempfile.mkdtemp(prefix="ab-prio-")
        self.q = make_queue(capacity={"blender": 1, "mem_gb": 10, "cpu_heavy": 2},
                            night={"start": "23:00", "end": "08:00", "run_when_idle": False})
        self.me = os.getpid()

    def tearDown(self):
        if self._home is None:
            os.environ.pop("AGENTS_BALANCER_HOME", None)
        else:
            os.environ["AGENTS_BALANCER_HOME"] = self._home

    def test_high_jumps_the_queue(self):
        self.assertTrue(self.q.try_acquire("run", {"blender": 1}, self.me)["granted"])
        self.assertFalse(self.q.try_acquire("normal", {"blender": 1}, self.me)["granted"])
        self.assertFalse(self.q.try_acquire("urgent", {"blender": 1}, self.me, priority="high")["granted"])
        self.q.release("run")
        # the earlier normal waiter must not get the slot ahead of the high one
        self.assertFalse(self.q.try_acquire("normal", {"blender": 1}, self.me)["granted"])
        self.assertTrue(self.q.try_acquire("urgent", {"blender": 1}, self.me, priority="high")["granted"])

    def test_night_work_waits_for_window_and_blocks_nobody(self):
        priorities.set_night_override(self.q.cfg, False)
        r = self.q.try_acquire("n", {"cpu_heavy": 1}, self.me, priority="night")
        self.assertFalse(r["granted"])
        self.assertIn("night", r["reason"])
        self.assertTrue(self.q.try_acquire("day", {"cpu_heavy": 1}, self.me)["granted"])
        priorities.set_night_override(self.q.cfg, True)
        self.assertTrue(self.q.try_acquire("n", {"cpu_heavy": 1}, self.me, priority="night")["granted"])

    def test_window_wraps_midnight(self):
        f = priorities._in_window
        self.assertTrue(f(datetime(2026, 1, 1, 23, 30), "23:00", "08:00"))
        self.assertTrue(f(datetime(2026, 1, 1, 3, 0), "23:00", "08:00"))
        self.assertFalse(f(datetime(2026, 1, 1, 12, 0), "23:00", "08:00"))
        self.assertTrue(f(datetime(2026, 1, 1, 12, 0), "09:00", "18:00"))

    def test_resolution_order(self):
        cfg = dict(self.q.cfg)
        cfg["priorities"] = {"default": "normal", "rules": [
            {"harness": "codex", "level": "low"},
            {"project": "render-*", "level": "night"},
            {"command": r"cargo test", "level": "high"},
        ]}
        self.assertEqual(priorities.level_for(cfg, harness="codex", cwd="/w/app"), "low")
        self.assertEqual(priorities.level_for(cfg, harness="claude-code", cwd="/w/render-farm"), "night")
        self.assertEqual(priorities.level_for(cfg, harness="pi", command="cargo test -q"), "high")
        self.assertEqual(priorities.level_for(cfg, harness="pi"), "normal")
        priorities.set_override(cfg, "project:app", "high")
        self.assertEqual(priorities.level_for(cfg, harness="codex", cwd="/w/app"), "high")
        priorities.set_override(cfg, "session:s1", "night")
        self.assertEqual(priorities.level_for(cfg, harness="codex", cwd="/w/app", session="s1"), "night")
        self.assertFalse(priorities.set_override(cfg, "bogus", "high")["ok"])
        self.assertFalse(priorities.set_override(cfg, "project:x", "urgent")["ok"])


if __name__ == "__main__":
    unittest.main()
