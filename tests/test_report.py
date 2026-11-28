import json
import tempfile
import time
import unittest
from pathlib import Path

from helpers import cfgmod
from agents_balancer import report


class ReportTests(unittest.TestCase):
    def test_summary_and_render(self):
        home = Path(tempfile.mkdtemp(prefix="ab-report-"))
        now = time.time()
        ev = [
            {"t": now - 7200, "event": "enqueue", "waiter": "a", "label": "blender-cli: blender -b", "session": "cc:1"},
            {"t": now - 7100, "event": "grant", "lease": "a", "label": "blender-cli: blender -b", "waited": 100,
             "session": "cc:1", "priority": "night"},
            {"t": now - 7000, "event": "enqueue", "waiter": "b", "label": "build: cargo test", "session": "pi:2"},
            {"t": now - 6990, "event": "grant", "lease": "b", "label": "build: cargo test", "waited": 10,
             "session": "pi:2", "priority": "normal"},
            {"t": now - 6000, "event": "enqueue", "waiter": "c", "label": "build: make", "session": "pi:2"},
            {"t": now - 5000, "event": "watchdog-pause", "pid": 1, "command": "python gen.py", "why": "mem"},
            {"t": now - 4000, "event": "watchdog-kill", "pid": 1, "command": "python gen.py", "why": "mem", "mode": "enforce"},
            {"t": now - 3000, "event": "release", "lease": "a", "reason": "owner-dead"},
            {"t": now - 99999, "event": "grant", "lease": "old", "label": "x", "waited": 5000},
        ]
        (home / "events.log").write_text("\n".join(json.dumps(e) for e in ev) + "\n")
        (home / "samples.log").write_text("\n".join(json.dumps({"t": now - 600 + i * 10, "free_pct": 30 - i,
                                                                 "swap_gb": 2 + i, "pressure": 4 if i > 5 else 1,
                                                                 "thermal": 0}) for i in range(10)) + "\n")
        r = report.summary(cfgmod.load(), since=now - 3 * 3600, home=home, with_harnesses=False)
        self.assertEqual(r["tasks"]["granted"], 2)
        self.assertEqual(r["tasks"]["not_granted"], 1)
        self.assertEqual(r["waits"]["max_s"], 100)
        self.assertEqual(r["watchdog"]["kill"], 1)
        self.assertEqual(r["machine"]["min_free_pct"], 21)
        self.assertEqual(r["tasks"]["by_priority"], {"night": 1, "normal": 1})
        text = report.render(r)
        self.assertIn("2 heavy tasks", text)
        self.assertIn("killed at", text)
        self.assertTrue(report.save(cfgmod.load(), r, home=home).exists())

    def test_parse_since(self):
        cfg = cfgmod.load()
        self.assertAlmostEqual(report.parse_since("2h", cfg), time.time() - 7200, delta=2)
        self.assertLessEqual(report.parse_since(None, cfg), time.time())


if __name__ == "__main__":
    unittest.main()
