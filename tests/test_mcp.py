import io
import json
import os
import tempfile
import unittest

from helpers import cfgmod
from agents_balancer.mcp_server import Server


class McpTests(unittest.TestCase):
    def setUp(self):
        os.environ["AGENTS_BALANCER_HOME"] = tempfile.mkdtemp(prefix="ab-mcp-")
        self.cfg = cfgmod.load()

    def rpc(self, *msgs):
        out = io.StringIO()
        Server(self.cfg, owner_pid=os.getpid()).serve(io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
        return [json.loads(x) for x in out.getvalue().splitlines()]

    def test_handshake_and_tools(self):
        r = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                     {"jsonrpc": "2.0", "method": "notifications/initialized"},
                     {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(len(r), 2)
        self.assertEqual(r[0]["result"]["serverInfo"]["name"], "agents-balancer")
        names = {t["name"] for t in r[1]["result"]["tools"]}
        self.assertIn("balancer_acquire", names)

    def test_acquire_release(self):
        call = lambda i, n, a: {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": n, "arguments": a}}
        s = Server(self.cfg, owner_pid=os.getpid())
        a = json.loads(s.handle(call(1, "balancer_acquire", {"label": "blender -b x.blend", "wait_seconds": 0}))
                       ["result"]["content"][0]["text"])
        self.assertTrue(a["granted"])
        self.assertEqual(a["demand"].get("blender"), 1)
        b = json.loads(s.handle(call(2, "balancer_acquire", {"label": "blender -b y.blend", "wait_seconds": 0}))
                       ["result"]["content"][0]["text"])
        self.assertFalse(b["granted"])
        rel = json.loads(s.handle(call(3, "balancer_release", {"lease": a["lease"]}))["result"]["content"][0]["text"])
        self.assertTrue(rel["ok"])
        err = s.handle(call(4, "nope", {}))
        self.assertIn("error", err)


if __name__ == "__main__":
    unittest.main()
