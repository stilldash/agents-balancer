import json
import os
import subprocess
import sys
import time
import unittest

from helpers import make_queue
from agents_balancer import metrics, procctl
from agents_balancer.watchdog import Watchdog

HOG = "import time; b = bytearray(64 * 2**20); b[::4096] = b'x' * len(b[::4096]); time.sleep(60)"


def snap(free=60, pressure=1, swap=0.0, thermal=0):
    return metrics.Snapshot(time.time(), pressure, free, swap, thermal, 100)


def state(pid):
    # through metrics (psutil, ps or /proc) so it also works in containers without `ps`
    p = metrics.process_table().get(pid)
    return p.state if p else ""


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.q = make_queue(watchdog={"heavy_min_rss_mb": 20, "kill_after_seconds": 0, "resume_calm_ticks": 2})
        self.kids = []

    def tearDown(self):
        for k in self.kids:
            try:
                procctl.resume([k.pid])
                k.kill()
                k.wait()
            except (ProcessLookupError, PermissionError):
                pass

    def spawn(self):
        p = subprocess.Popen([sys.executable, "-c", HOG])
        self.kids.append(p)
        time.sleep(0.6)
        # a venv's python.exe on Windows is a launcher: the interpreter holding the memory is its child
        kids = metrics.descendants(metrics.process_table(), p.pid)
        p.hog = kids[-1] if kids else p.pid
        return p

    def test_dry_run_never_signals(self):
        p = self.spawn()
        wd = Watchdog(self.q, enforce=False, only_tree=os.getpid(), log=lambda s: None)
        r = wd.tick(snap(free=3))
        self.assertEqual(r["action"], ("pause", p.hog))
        self.assertNotIn("T", state(p.hog))

    def test_pause_resume_kill_ladder(self):
        old = self.spawn()
        time.sleep(1.1)
        young = self.spawn()
        wd = Watchdog(self.q, enforce=True, only_tree=os.getpid(), log=lambda s: None)
        # 1. youngest is paused first
        self.assertEqual(wd.tick(snap(free=3))["action"], ("pause", young.hog))
        self.assertIn("T", state(young.hog))
        self.assertNotIn("T", state(old.hog))
        # 2. calm: resumed after two calm ticks
        self.assertIsNone(wd.tick(snap(free=40))["action"])
        self.assertEqual(wd.tick(snap(free=40))["action"], ("resume", young.hog))
        self.assertNotIn("T", state(young.hog))
        # 3. sustained pressure: pause both, then kill the youngest paused
        wd.tick(snap(free=3))
        wd.tick(snap(free=3))
        r = wd.tick(snap(free=3))
        self.assertEqual(r["action"][0], "kill")
        self.assertEqual(r["action"][1], young.hog)
        young.wait(timeout=10)
        self.assertFalse(metrics.pid_alive(young.hog))
        self.assertTrue(metrics.pid_alive(old.hog))
        wd.resume_all()
        self.assertNotIn("T", state(old.hog))

    def test_thermal_pauses_but_never_kills(self):
        p = self.spawn()
        wd = Watchdog(self.q, enforce=True, only_tree=os.getpid(), log=lambda s: None)
        self.assertEqual(wd.tick(snap(thermal=2))["action"], ("pause", p.hog))
        self.assertIsNone(wd.tick(snap(thermal=2))["action"])
        self.assertTrue(metrics.pid_alive(p.hog))
        wd.resume_all()

    def test_agents_and_never_touch_are_protected(self):
        q = make_queue(watchdog={"heavy_min_rss_mb": 20, "never_touch": ["ns_protect_me"]})
        p = subprocess.Popen([sys.executable, "-c", HOG, "ns_protect_me"])
        self.kids.append(p)
        time.sleep(0.6)
        wd = Watchdog(q, enforce=True, only_tree=os.getpid(), log=lambda s: None)
        self.assertIsNone(wd.tick(snap(free=3))["action"])

    def test_swap_growth_trigger(self):
        wd = Watchdog(self.q, enforce=False, log=lambda s: None)
        now = time.time()
        wd.record(metrics.Snapshot(now - 60, 1, 50, 1.0, 0, 100))
        wd.record(metrics.Snapshot(now, 1, 50, 4.0, 0, 100))
        self.assertTrue(any("swap +" in t for t in wd.triggers(metrics.Snapshot(now, 1, 50, 4.0, 0, 100))))

    def test_lower_priority_paused_first(self):
        old = self.spawn()
        time.sleep(1.1)
        young = self.spawn()
        # a low lease owned by the older process: it is paused before the younger normal one
        self.assertTrue(self.q.try_acquire("n", {"cpu_heavy": 1}, old.pid, priority="low")["granted"])
        wd = Watchdog(self.q, enforce=False, only_tree=os.getpid(), log=lambda s: None)
        self.assertEqual(wd.tick(snap(free=3))["action"], ("pause", old.hog))

    def test_manual_pause_is_not_resumed_or_killed(self):
        p = self.spawn()
        self.q.mark_paused(p.pid, {"since": time.time() - 999, "manual": True, "command": "x"})
        wd = Watchdog(self.q, enforce=False, only_tree=99999999, log=lambda s: None)
        self.assertIsNone(wd.tick(snap(free=3))["action"])  # memory trigger: no kill
        for _ in range(3):
            self.assertIsNone(wd.tick(snap())["action"])     # calm: no resume
        self.assertIn(str(p.pid), self.q.read()["paused"])

    def test_samples_log(self):
        home = self.q.home
        wd = Watchdog(self.q, enforce=False, only_tree=99999999, log=lambda s: None)
        wd.run(interval=0.01, max_ticks=2)
        rows = (home / "samples.log").read_text().splitlines()
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(json.loads(rows[0])), {"t", "pressure", "free_pct", "swap_gb", "thermal",
                                                    "disk_free_gb", "leases", "waiters", "paused"})


if __name__ == "__main__":
    unittest.main()
