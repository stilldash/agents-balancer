import os
import subprocess
import sys
import time
import unittest

from helpers import make_queue
from agents_balancer import metrics
from agents_balancer.slots import classify


class SlotTests(unittest.TestCase):
    def setUp(self):
        self.q = make_queue(capacity={"blender": 1, "mem_gb": 10, "cpu_heavy": 2})
        self.me = os.getpid()

    def test_blender_is_exclusive(self):
        a = self.q.try_acquire("a", {"blender": 1}, self.me)
        b = self.q.try_acquire("b", {"blender": 1}, self.me)
        self.assertTrue(a["granted"])
        self.assertFalse(b["granted"])
        self.assertIn("blender", b["reason"])
        self.q.release("a")
        self.assertTrue(self.q.try_acquire("b", {"blender": 1}, self.me)["granted"])

    def test_memory_budget(self):
        self.assertTrue(self.q.try_acquire("a", {"mem_gb": 6}, self.me)["granted"])
        self.assertFalse(self.q.try_acquire("b", {"mem_gb": 6}, self.me)["granted"])
        self.assertTrue(self.q.try_acquire("c", {"mem_gb": 3}, self.me)["granted"] is False,
                        "c must queue behind b (FIFO) since both need mem_gb")

    def test_oversized_request_runs_alone(self):
        self.assertTrue(self.q.try_acquire("big", {"mem_gb": 50}, self.me)["granted"])
        self.assertFalse(self.q.try_acquire("x", {"mem_gb": 1}, self.me)["granted"])

    def test_backfill_other_resource(self):
        self.q.try_acquire("a", {"blender": 1}, self.me)
        self.assertFalse(self.q.try_acquire("b", {"blender": 1}, self.me)["granted"])
        # a build needs no blender: it may pass the waiting blender job
        self.assertTrue(self.q.try_acquire("c", {"cpu_heavy": 1}, self.me)["granted"])

    def test_dead_owner_frees_slot(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertTrue(self.q.try_acquire("a", {"blender": 1}, p.pid)["granted"])
        self.assertTrue(self.q.try_acquire("b", {"blender": 1}, self.me)["granted"])

    def test_soft_release_waits_for_tracked_process(self):
        self.q.try_acquire("a", {"blender": 1}, self.me, track=r"ns_tracked_marker")
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "ns_tracked_marker"])
        try:
            time.sleep(0.3)
            self.q.release("a", soft=True)
            self.assertIn("a", self.q.read()["leases"], "tracked process still running")
            self.assertFalse(self.q.try_acquire("b", {"blender": 1}, self.me)["granted"])
        finally:
            child.kill()
            child.wait()
        self.assertNotIn("a", self.q.read()["leases"])
        self.assertTrue(self.q.try_acquire("b", {"blender": 1}, self.me)["granted"])

    def test_soft_release_ignores_processes_started_after_it(self):
        # an agent that keeps running python (its next tool call, the hook waiting for the next slot)
        # must not keep a finished python lease alive forever
        self.q.try_acquire("a", {"blender": 1}, self.me, track=r"ns_tracked_marker")
        self.q.release("a", soft=True)
        self.assertNotIn("a", self.q.read()["leases"])
        self.q.try_acquire("b", {"blender": 1}, self.me, track=r"ns_tracked_marker")
        with self.q._locked() as st:
            st["leases"]["b"]["soft_released"] = time.time() - 10  # the call returned 10 s ago
        later = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "ns_tracked_marker"])
        try:
            time.sleep(0.3)
            self.assertTrue(self.q.try_acquire("c", {"cpu_heavy": 1}, self.me)["granted"])  # runs the GC
            self.assertNotIn("b", self.q.read()["leases"], "a process started after the call is not its work")
        finally:
            later.kill()
            later.wait()

    def test_soft_release_ignores_our_own_hook(self):
        # the agent's next hook starts a second after the call returns, and it is python too
        from agents_balancer.slots import _OWN_PROCESS
        self.assertTrue(_OWN_PROCESS.search("/usr/bin/python3 -m agents_balancer hook claude"))
        self.assertTrue(_OWN_PROCESS.search("/Users/me/.claude/plugins/ab/bin/agents-balancer hook claude"))
        self.assertFalse(_OWN_PROCESS.search("python3 /Users/me/Projects/agents-balancer/bench/gen_hog.py 1 9"))

    def test_session_ceiling(self):
        q = make_queue(general={"max_active_sessions": 2}, capacity={"cpu_heavy": 10})
        self.assertTrue(q.try_acquire("a", {"cpu_heavy": 1}, self.me, session="s1")["granted"])
        self.assertTrue(q.try_acquire("b", {"cpu_heavy": 1}, self.me, session="s2")["granted"])
        r = q.try_acquire("c", {"cpu_heavy": 1}, self.me, session="s3")
        self.assertFalse(r["granted"])
        self.assertIn("ceiling", r["reason"])
        # an admitted session keeps going
        self.assertTrue(q.try_acquire("d", {"cpu_heavy": 1}, self.me, session="s1")["granted"])

    def test_text_written_to_a_file_is_not_work(self):
        from agents_balancer import config as cfgmod
        from agents_balancer.slots import classify
        cfg = cfgmod.load()
        note = "cd /p && cat >> docs/notes.md <<'EOF'\n## Round 4\nran cargo build --release and xcodebuild test\nEOF"
        self.assertIsNone(classify(cfg, "Bash", note))
        self.assertIsNotNone(classify(cfg, "Bash", note + "\ncargo build --release"))
        self.assertIsNotNone(classify(cfg, "Bash", "bash <<'EOF'\ncargo build --release\nEOF"))

    def test_session_ceiling_frees_idle_sessions(self):
        q = make_queue(general={"max_active_sessions": 2, "session_idle_seconds": 300}, capacity={"cpu_heavy": 10})
        self.assertTrue(q.try_acquire("a", {"cpu_heavy": 1}, self.me, session="s1")["granted"])
        self.assertTrue(q.try_acquire("b", {"cpu_heavy": 1}, self.me, session="s2")["granted"])
        q.release("a"); q.release("b")
        # just finished: both still hold their place
        self.assertFalse(q.try_acquire("c", {"cpu_heavy": 1}, self.me, session="s3")["granted"])
        with q._locked() as st:
            for s in st["sessions"].values():
                s["last"] -= 600
        r = q.try_acquire("c", {"cpu_heavy": 1}, self.me, session="s3")
        self.assertTrue(r["granted"], r)

    def test_gate_blocks_only_when_busy(self):
        low = metrics.Snapshot(time.time(), 2, 5, 0, 0, 100)  # warn + 5% free
        self.assertTrue(self.q.try_acquire("a", {"cpu_heavy": 1}, self.me, snap=low)["granted"],
                        "idle queue must make progress under soft gates")
        r = self.q.try_acquire("b", {"cpu_heavy": 1}, self.me, snap=low)
        self.assertFalse(r["granted"])
        self.assertIn("available memory", r["reason"])

    def test_swap_growth_closes_the_gate(self):
        import json
        now = time.time()
        with open(self.q.home / "samples.log", "w") as f:
            for i, sw in enumerate([3.0, 3.2, 4.0]):
                f.write(json.dumps({"t": now - 300 + 60 * i, "swap_gb": sw}) + "\n")
            f.write(json.dumps({"t": now - 3600, "swap_gb": 0.5}) + "\n")  # older than the window
        grown = metrics.Snapshot(now, 1, 60, 5.0, 0, 100)
        self.assertAlmostEqual(self.q.swap_growth(5.0), 2.0)
        self.assertIn("swap grew 2.0 GB", self.q.gate_reason(grown))
        self.assertIsNone(self.q.gate_reason(metrics.Snapshot(now, 1, 60, 3.5, 0, 100)))

    def test_one_rust_build_at_a_time(self):
        q = make_queue(capacity={"rust": 1, "mem_gb": 100, "cpu_heavy": 4})
        self.assertTrue(q.try_acquire("r1", {"rust": 1, "cpu_heavy": 1}, self.me)["granted"])
        r = q.try_acquire("r2", {"rust": 1, "cpu_heavy": 1}, self.me)
        self.assertFalse(r["granted"])
        self.assertIn("rust", r["reason"])
        self.assertTrue(q.try_acquire("js", {"cpu_heavy": 1}, self.me)["granted"])

    def test_headroom_counts_fresh_grants(self):
        q = make_queue(capacity={"mem_gb": 100}, gates={"min_free_pct": 10})
        ok = metrics.Snapshot(time.time(), 1, 40, 0, 0, 100)  # 40% of RAM available
        ram = __import__("agents_balancer.config", fromlist=["x"]).physical_ram_gb()
        gb = round(ram * 0.12, 2)  # each job takes 12% of RAM
        got = [q.try_acquire(f"j{i}", {"mem_gb": gb}, self.me, snap=ok)["granted"] for i in range(4)]
        # 40% -> 28% -> 16% -> 4% would cross the 10% floor: the third and fourth must wait
        self.assertEqual(got, [True, True, False, False])
        r = q.try_acquire("j2", {"mem_gb": gb}, self.me, snap=ok)
        self.assertIn("headroom", r["reason"])

    def test_critical_pressure_blocks_even_idle(self):
        crit = metrics.Snapshot(time.time(), 4, 5, 0, 0, 100)
        self.assertFalse(self.q.try_acquire("a", {"cpu_heavy": 1}, self.me, snap=crit)["granted"])

    def test_remote_class_skips_gates(self):
        crit = metrics.Snapshot(time.time(), 4, 5, 0, 0, 100)
        self.q.cfg["capacity"]["offload"] = 1
        self.assertTrue(self.q.try_acquire("r", {"offload": 1}, self.me, snap=crit)["granted"])

    def test_acquire_timeout(self):
        self.q.try_acquire("a", {"blender": 1}, self.me)
        t = time.time()
        self.assertIsNone(self.q.acquire({"blender": 1}, self.me, timeout=0.5, poll=0.1))
        self.assertLess(time.time() - t, 3)
        self.assertEqual(self.q.read()["waiters"], {})

    def test_release_session(self):
        self.q.try_acquire("a", {"blender": 1}, self.me, session="s")
        self.q.release_session("s")
        self.assertEqual(self.q.read()["leases"], {})


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_queue().cfg

    def name(self, tool, cmd=""):
        r = classify(self.cfg, tool, cmd)
        return r and r["name"]

    def test_rules(self):
        self.assertEqual(self.name("Bash", "blender -b scene.blend -P gen.py"), "blender-cli")
        self.assertEqual(self.name("bash", "cd x && /opt/homebrew/bin/blender --background"), "blender-cli")
        self.assertEqual(self.name("mcp__blender__execute_blender_code"), "blender-mcp")
        self.assertEqual(self.name("Bash", "python3 tools/procgen_city.py --n 5"), "python-gen")
        self.assertEqual(self.name("Bash", "cargo build --release"), "rust")
        self.assertEqual(self.name("Bash", "cd ~/p/src-tauri && export PATH=x && cargo check -q"), "rust")
        self.assertEqual(self.name("Bash", "npm run tauri build"), "rust")
        self.assertEqual(self.name("Bash", "xcodebuild -scheme App test"), "build")
        self.assertEqual(self.name("Bash", "npx vitest run src/a.test.ts"), "js")
        self.assertEqual(self.name("Bash", "npx tsc --noEmit"), "js")
        self.assertEqual(self.name("Bash", "npm install --silent"), "js")
        self.assertIsNone(self.name("Bash", "npm --version"))
        self.assertIsNone(self.name("Bash", "cat Cargo.toml"))
        self.assertIsNone(self.name("Bash", "ls -la; cat blender.md"))
        self.assertIsNone(self.name("Bash", "grep -r blender_utils src"))
        self.assertIsNone(self.name("Read", "blender -b"))
        self.assertIsNone(self.name("Bash", "agents-balancer run -- blender -b x.blend"))


if __name__ == "__main__":
    unittest.main()
