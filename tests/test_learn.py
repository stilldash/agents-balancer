import os
import subprocess
import sys
import time
import unittest

from helpers import make_queue
from agents_balancer import config as cfgmod
from agents_balancer import learn
from agents_balancer.slots import classify


def rule(name):
    return next(r for r in cfgmod.DEFAULTS["rules"] if r["name"] == name)


class KeyTests(unittest.TestCase):
    def test_volatile_arguments_are_dropped(self):
        r = rule("blender-cli")
        a = learn.command_key(r, "cd /tmp/x && blender -b scene.blend -P render.py -- --out /tmp/run-123 --seed 7")
        b = learn.command_key(r, "blender -b /abs/path/scene.blend -P ./render.py -- --out /tmp/run-999")
        self.assertEqual(a, "blender scene.blend render.py")
        self.assertEqual(a, b)

    def test_script_and_subcommand(self):
        self.assertEqual(learn.command_key(rule("python-gen"), "FOO=1 python3 -u tools/gen_terrain.py 512 --seed 3"),
                         "python3 gen_terrain.py")
        self.assertEqual(learn.command_key(rule("rust"), "cargo build --release -p app 2>&1 | tail -5"), "cargo build")
        self.assertEqual(learn.command_key(rule("js"), "npm run test -- --watch=false"), "npm run test")
        self.assertEqual(learn.command_key(rule("build"), "make -j8 all"), "make")

    def test_key_includes_rule_and_cwd(self):
        r = rule("python-gen")
        k1 = learn.key_for(r, "python3 gen.py 1", "/p/a")
        self.assertEqual(k1, learn.key_for(r, "python3 gen.py 2", "/p/a/"))
        self.assertNotEqual(k1, learn.key_for(r, "python3 gen.py 1", "/p/b"))
        self.assertTrue(k1.startswith("python-gen|/p/a|"))

    def test_mcp_tool_without_command(self):
        self.assertEqual(learn.key_for(rule("blender-mcp"), "", "/p", "mcp__blender__render"),
                         "blender-mcp|/p|mcp__blender__render")


class EstimateTests(unittest.TestCase):
    def test_fallback_below_min_samples(self):
        self.assertIsNone(learn.estimate(None))
        self.assertIsNone(learn.estimate({"n": 1, "recent": [1.0]}))
        self.assertIsNone(learn.learned_mem({"n": 1, "recent": [1.0]}, 3))
        self.assertEqual(learn.estimate({"n": 2, "recent": [1.0, 1.4]}), 1.4)

    def test_old_peaks_age_out(self):
        p = {"n": 0, "recent": []}
        for peak in [5.0] + [1.0] * learn.RECENT:
            p["recent"] = (p["recent"] + [peak])[-learn.RECENT:]
            p["n"] += 1
        self.assertEqual(learn.estimate(p), 1.0)

    def test_margin_and_clamping(self):
        self.assertEqual(learn.learned_mem({"n": 3, "recent": [1.0, 1.2]}, 3), 1.5)  # 1.2 x 1.25
        self.assertEqual(learn.learned_mem({"n": 3, "recent": [0.01, 0.02]}, 3), learn.FLOOR_GB)
        self.assertEqual(learn.learned_mem({"n": 3, "recent": [9.0]}, 3), 6.0)  # rule default x 2

    def test_store_and_demand(self):
        q = make_queue()
        r = rule("python-gen")
        d, info = learn.demand_for(q.cfg, q.home, r, "python3 gen.py", "/p")
        self.assertEqual(d["mem_gb"], 3)
        self.assertFalse(info.get("learned"))
        prof = learn.Profiles(q.home)
        prof.record(info["key"], 0.8, 3)
        self.assertEqual(learn.demand_for(q.cfg, q.home, r, "python3 gen.py", "/p")[0]["mem_gb"], 3)
        prof.record(info["key"], 1.0, 3)
        d, info = learn.demand_for(q.cfg, q.home, r, "python3 gen.py --seed 9", "/p")
        self.assertEqual(d["mem_gb"], 1.25)
        self.assertEqual(d["cpu_heavy"], 1)
        self.assertTrue(info["learned"])
        self.assertIn("learned 1.0 GB from 2 runs (rule default 3 GB)", learn.describe(info["key"], prof.load()[info["key"]]))

    def test_switch_off(self):
        q = make_queue(general={"learn_demands": False})
        learn.Profiles(q.home).record(learn.key_for(rule("rust"), "cargo build", "/p"), 0.5, 3)
        learn.Profiles(q.home).record(learn.key_for(rule("rust"), "cargo build", "/p"), 0.5, 3)
        d, info = learn.demand_for(q.cfg, q.home, rule("rust"), "cargo build", "/p")
        self.assertEqual(d["mem_gb"], 3)
        self.assertIsNone(info)


class QueueLearningTests(unittest.TestCase):
    """The queue samples the call's processes while the lease is held and stores the peak on a normal end."""

    def setUp(self):
        self.q = make_queue(capacity={"mem_gb": 10, "cpu_heavy": 2})
        self.me = os.getpid()

    def _run(self, lid, *, pause=False):
        info = {"key": "python-gen|/p|python3 hog.py", "rule_mem": 3}
        self.assertTrue(self.q.try_acquire(lid, {"mem_gb": 3}, self.me, learn=info)["granted"])
        child = subprocess.Popen([sys.executable, "-c", "import time; b = b'x' * (80 * 2**20); print('ok', flush=True); "
                                  "time.sleep(30)"], stdout=subprocess.PIPE, text=True)
        try:
            child.stdout.readline()  # the memory is allocated
            time.sleep(0.2)
            if pause:
                self.q.mark_paused(child.pid, {"since": time.time(), "command": "x"})
            with self.q._locked() as st:
                st["sampled"] = 0
            self.q.gc()
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
        self.q.unmark_paused(child.pid)
        return self.q.read()["leases"].get(lid, {}).get("learn", {})

    def test_peak_is_learned_on_release(self):
        lease = self._run("a")
        self.assertGreater(lease.get("peak_gb", 0), 0.05)
        self.q.release("a")
        p = learn.Profiles(self.q.home).load()["python-gen|/p|python3 hog.py"]
        self.assertEqual(p["n"], 1)
        self.assertGreater(p["recent"][0], 0.05)

    def test_paused_run_is_not_learned(self):
        lease = self._run("b", pause=True)
        self.assertEqual(lease.get("skip"), "paused")
        self.q.release("b")
        self.assertEqual(learn.Profiles(self.q.home).load(), {})

    def test_expired_or_orphaned_lease_is_not_learned(self):
        self.q.cfg["general"]["lease_max_seconds"] = 0.5
        info = {"key": "k", "rule_mem": 3, "peak_gb": 1.0}
        self.q.try_acquire("c", {"mem_gb": 1}, self.me, learn=info)
        time.sleep(0.7)
        self.q.gc()
        self.assertNotIn("c", self.q.read()["leases"])
        self.assertEqual(learn.Profiles(self.q.home).load(), {})


class ClassifyStillWorks(unittest.TestCase):
    def test_rule_demand_untouched(self):
        cfg = cfgmod.load()
        r = classify(cfg, "Bash", "python3 gen_x.py")
        learn.demand_for(cfg, make_queue().home, r, "python3 gen_x.py", "/p")
        self.assertEqual(r["demand"]["mem_gb"], 3)


if __name__ == "__main__":
    unittest.main()
