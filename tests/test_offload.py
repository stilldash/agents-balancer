import unittest

from helpers import make_queue
from agents_balancer import offload


class OffloadTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_queue().cfg
        self.cfg["offload"].update(enabled=True, host="user@example-host", min_free_gb=10)

    def test_substitute(self):
        self.assertEqual(offload.substitute(["{blender}", "-P", "{gen.py}", "--", "{out}"],
                                            {"blender": "B", "gen.py": "/w/gen.py", "out": "/w/out"}),
                         ["B", "-P", "/w/gen.py", "--", "/w/out"])

    def test_remote_ok(self):
        d = {"blender": 1, "mem_gb": 6}
        ok = {"reachable": True, "free_gb": 30, "blender_ok": True, "blender_running": 0}
        self.assertTrue(offload.remote_ok(self.cfg, d, ok)[0])
        self.assertFalse(offload.remote_ok(self.cfg, d, {**ok, "free_gb": 12})[0])
        self.assertFalse(offload.remote_ok(self.cfg, d, {**ok, "blender_running": 1})[0])
        self.assertFalse(offload.remote_ok(self.cfg, d, {**ok, "blender_ok": False})[0])
        self.assertFalse(offload.remote_ok(self.cfg, d, {"reachable": False, "error": "timeout"})[0])

    def test_decide(self):
        d = {"blender": 1, "mem_gb": 6}
        good = {"reachable": True, "free_gb": 30, "blender_ok": True, "blender_running": 0}
        self.assertEqual(offload.decide(self.cfg, d, "auto", info=good)[0], "remote")
        self.assertEqual(offload.decide(self.cfg, d, "auto", info={"reachable": False})[0], "local")
        self.assertEqual(offload.decide(self.cfg, d, "local", info=good)[0], "local")
        q = make_queue()
        self.assertEqual(offload.decide(self.cfg, d, "spill", q=q, info=good)[0], "local")  # local slot free
        q.try_acquire("busy", {"blender": 1}, __import__("os").getpid())
        self.assertEqual(offload.decide(self.cfg, d, "spill", q=q, info=good)[0], "remote")

    def test_windows_command_is_encoded(self):
        cmd = offload._ps("Write-Output 'a b'")
        self.assertTrue(cmd.startswith("powershell"))
        self.assertNotIn("'", cmd)


if __name__ == "__main__":
    unittest.main()
