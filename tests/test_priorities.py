import os
import json
import tempfile
import unittest

from helpers import make_queue
from agents_balancer import priorities


class PriorityTests(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("AGENTS_BALANCER_HOME")
        os.environ["AGENTS_BALANCER_HOME"] = tempfile.mkdtemp(prefix="ab-prio-")
        self.q = make_queue(capacity={"blender": 1, "mem_gb": 10, "cpu_heavy": 2})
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

    def test_later_work_waits_until_away_and_blocks_nobody(self):
        priorities.set_away_override(self.q.cfg, False)
        r = self.q.try_acquire("n", {"cpu_heavy": 1}, self.me, priority="later")
        self.assertFalse(r["granted"])
        self.assertIn("step away", r["reason"])
        self.assertTrue(self.q.try_acquire("day", {"cpu_heavy": 1}, self.me)["granted"])
        priorities.set_away_override(self.q.cfg, True)
        # `night` is the old name and still works
        self.assertTrue(self.q.try_acquire("n", {"cpu_heavy": 1}, self.me, priority="night")["granted"])
        self.assertEqual(self.q.read()["leases"]["n"]["priority"], "later")

    def test_away_follows_lock_and_idle(self):
        cfg = self.q.cfg
        cases = [("1,0", True), ("0,60", False), ("0,900", True)]
        for fake, want in cases:
            os.environ["AGENTS_BALANCER_FAKE_PRESENCE"] = fake
            self.assertEqual(priorities.away_active(cfg), want, fake)
        priorities.set_away_prefs(cfg, on_lock=False, idle_min=0)
        os.environ["AGENTS_BALANCER_FAKE_PRESENCE"] = "1,9999"
        self.assertFalse(priorities.away_active(cfg))
        os.environ["AGENTS_BALANCER_FAKE_PRESENCE"] = "0,0"
        st = priorities.load_state()["away"]
        self.assertIsNotNone(st["last_start"])
        self.assertIsNone(st["since"])

    def test_night_window(self):
        import time as _t
        def at(h, m=0):
            return _t.mktime((2026, 12, 9, h, m, 0, 0, 0, -1))
        p = {"night": True, "night_from": "23:30", "night_to": "07:00"}
        self.assertTrue(priorities.in_night(p, at(23, 45)))
        self.assertTrue(priorities.in_night(p, at(3)))
        self.assertFalse(priorities.in_night(p, at(7)))
        self.assertFalse(priorities.in_night(p, at(12)))
        self.assertFalse(priorities.in_night({**p, "night": False}, at(3)))
        self.assertTrue(priorities.in_night({"night": True, "night_from": "01:00", "night_to": "05:00"}, at(2)))
        cfg = self.q.cfg
        self.assertFalse(priorities.set_away_prefs(cfg, night_from="25:00")["ok"])
        r = priorities.set_away_prefs(cfg, on_lock=False, idle_min=0, night=True, night_from="0:00", night_to="0:00")
        self.assertEqual(r["away"]["night_from"], "00:00")
        os.environ["AGENTS_BALANCER_FAKE_PRESENCE"] = "0,0"
        self.assertTrue(priorities.away_active(cfg))   # from == to: all day
        priorities.set_away_prefs(cfg, night=False)
        self.assertFalse(priorities.away_active(cfg))
        os.environ.pop("AGENTS_BALANCER_FAKE_PRESENCE", None)

    def test_old_night_override_migrates(self):
        priorities._path().write_text(json.dumps({"overrides": {}, "night_override": True}))
        self.assertTrue(priorities.away_active(self.q.cfg))

    def test_project_order_breaks_ties(self):
        self.assertTrue(self.q.try_acquire("run", {"blender": 1}, self.me)["granted"])
        self.assertFalse(self.q.try_acquire("a", {"blender": 1}, self.me, project="alpha")["granted"])
        self.assertFalse(self.q.try_acquire("b", {"blender": 1}, self.me, project="beta")["granted"])
        priorities.set_order(self.q.cfg, ["beta", "alpha"])
        self.q.release("run")
        self.assertFalse(self.q.try_acquire("a", {"blender": 1}, self.me, project="alpha")["granted"])
        self.assertTrue(self.q.try_acquire("b", {"blender": 1}, self.me, project="beta")["granted"])

    def test_one_event_when_later_work_is_done(self):
        priorities.set_away_override(self.q.cfg, True)
        for i in range(2):
            self.assertTrue(self.q.try_acquire(f"l{i}", {"cpu_heavy": 1}, self.me, priority="later")["granted"])
        self.q.release("l0")
        self.q.release("l1")
        with open(self.q.log_path, encoding="utf-8") as f:
            done = [json.loads(x) for x in f if '"later-done"' in x]
        self.assertEqual([d["tasks"] for d in done], [2])

    def test_resolution_order(self):
        cfg = dict(self.q.cfg)
        cfg["priorities"] = {"default": "normal", "rules": [
            {"harness": "codex", "level": "low"},
            {"project": "render-*", "level": "night"},  # old name, read as `later`
            {"command": r"cargo test", "level": "high"},
        ]}
        self.assertEqual(priorities.level_for(cfg, harness="codex", cwd="/w/app"), "low")
        self.assertEqual(priorities.level_for(cfg, harness="claude-code", cwd="/w/render-farm"), "later")
        self.assertEqual(priorities.level_for(cfg, harness="pi", command="cargo test -q"), "high")
        self.assertEqual(priorities.level_for(cfg, harness="pi"), "normal")
        priorities.set_override(cfg, "project:app", "high")
        self.assertEqual(priorities.level_for(cfg, harness="codex", cwd="/w/app"), "high")
        priorities.set_override(cfg, "session:s1", "later")
        self.assertEqual(priorities.level_for(cfg, harness="codex", cwd="/w/app", session="s1"), "later")
        self.assertFalse(priorities.set_override(cfg, "bogus", "high")["ok"])
        self.assertFalse(priorities.set_override(cfg, "project:x", "urgent")["ok"])


if __name__ == "__main__":
    unittest.main()
