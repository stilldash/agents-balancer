"""Desktop-app backend: app-server, panel/tray endpoints, Connect/Disconnect, frozen-CLI paths, load test."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from helpers import ROOT
from agents_balancer import loadtest, service
from agents_balancer.ui import demo, server

SRC = str(ROOT / "src")


def _get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.read()


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ab-app-"))
        self.env = mock.patch.dict(os.environ, {
            "AGENTS_BALANCER_HOME": str(self.tmp / "state"),
            "HOME": str(self.tmp), "USERPROFILE": str(self.tmp),
            "CLAUDE_SETTINGS": str(self.tmp / ".claude" / "settings.json"),
            "PI_EXT_DIR": str(self.tmp / ".pi" / "agent" / "extensions"),
            "AGENTS_BALANCER_LABEL": "test.agents-balancer.app",
            "PYTHONPATH": SRC + os.pathsep + os.environ.get("PYTHONPATH", ""),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()


class PanelServerTests(unittest.TestCase):
    def setUp(self):
        self.srv = server.DashboardServer(demo.snapshot, demo.dispatch, port=0).start()
        self.base = f"http://127.0.0.1:{self.srv.port}"

    def tearDown(self):
        self.srv.stop()

    def test_panel_page_needs_token(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            _get(self.base + "/panel")
        self.assertEqual(e.exception.code, 403)
        code, body = _get(f"{self.base}/panel?token={self.srv.token}")
        self.assertEqual(code, 200)
        self.assertIn(b"Agents Balancer", body)

    def test_tray_endpoint(self):
        code, body = _get(f"{self.base}/api/tray?token={self.srv.token}")
        info = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(info["state"], "warn")  # the demo has waiters
        self.assertIn("waiting", info["tooltip"])


class AppServerProcessTests(TempHome):
    def test_prints_urls_and_exits_when_stdin_closes(self):
        p = subprocess.Popen([sys.executable, "-m", "agents_balancer", "app-server", "--demo"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        try:
            info = json.loads(p.stdout.readline())
            self.assertNotEqual(info["port"], 8765)
            code, _ = _get(info["panel"])
            self.assertEqual(code, 200)
            p.stdin.close()
            self.assertEqual(p.wait(timeout=15), 0)
        finally:
            if p.poll() is None:
                p.kill()


class ConnectTests(TempHome):
    def test_connect_and_disconnect(self):
        with mock.patch.object(service, "_run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            r = server.connect("claude,pi")
            self.assertTrue(r["ok"], r)
            st = service.integration_status()
            self.assertTrue(st["claude"])
            self.assertTrue(st["pi"])
            self.assertFalse(st["service"])
            self.assertFalse(server.connect("bogus")["ok"])
            server.disconnect({"general": {}})
            st = service.integration_status()
            self.assertFalse(st["claude"])
            self.assertFalse(st["pi"])

    def test_frozen_cli_paths(self):
        exe = str(self.tmp / "Agents Balancer.app" / "Contents" / "Resources" / "backend" / "agents-balancer")
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(sys, "executable", exe):
            self.assertEqual(service.self_argv(), [exe])
            cmd = service.hook_command()
            self.assertTrue(cmd.startswith('"') and cmd.endswith(" hook claude"), cmd)
            from agents_balancer import integrations_claude
            self.assertTrue(integrations_claude.is_ours(cmd))
            self.assertTrue(service.install_pi())
            dest = Path(os.environ["PI_EXT_DIR"]) / "agents-balancer.ts"
            self.assertFalse(dest.is_symlink())
            self.assertIn(json.dumps(Path(exe).as_posix() if os.name == "nt" else exe)[1:-1].split("/")[-1],
                          dest.read_text(encoding="utf-8"))
            self.assertIn("const PINNED_BIN: string | undefined = \"", dest.read_text(encoding="utf-8"))
            service.uninstall_pi()
            self.assertFalse(dest.exists())

    def test_source_extension_is_not_pinned(self):
        text = service.pi_extension_source().read_text(encoding="utf-8")
        self.assertIn("const PINNED_BIN: string | undefined = undefined;", text)


class ExtensionImportTests(unittest.TestCase):
    def test_missing_own_module_fails_loudly(self):
        from agents_balancer import cli
        import importlib
        real = importlib.import_module

        def fake(name, *a, **k):
            if name == "agents_balancer.loadtest":
                raise ImportError("gone", name="agents_balancer.loadtest")
            return real(name, *a, **k)
        with mock.patch.object(importlib, "import_module", fake), self.assertRaises(ImportError):
            cli.build_parser()

    def test_missing_optional_dependency_is_skipped(self):
        from agents_balancer import cli
        import importlib
        real = importlib.import_module

        def fake(name, *a, **k):
            if name == "agents_balancer.mcp_server":
                raise ImportError("no mcp", name="mcp")
            return real(name, *a, **k)
        with mock.patch.object(importlib, "import_module", fake):
            cli.build_parser()


class LoadTestTests(TempHome):
    def test_plan_sizes_to_free_memory(self):
        p = loadtest.plan(4, 3, None, 10)
        self.assertEqual(len(p["agents"]), 4)
        self.assertTrue(all(len(a["tasks"]) == 3 for a in p["agents"]))
        self.assertTrue(0.5 <= p["gb"] <= 3.0)
        self.assertEqual({a["priority"] for a in p["agents"]}, {"normal", "high", "low"})

    def test_tiny_run_goes_through_the_queue(self):
        r = loadtest.run(agents=2, tasks=1, gb=0.05, seconds=0.2, max_minutes=2, log=lambda *_: None)
        st = r["state"]
        self.assertEqual(st["status"], "finished", st)
        self.assertEqual(st["done"], 2)
        self.assertEqual(st["failed"], 0)
        self.assertEqual(loadtest.read_state()["status"], "finished")
        events = (Path(os.environ["AGENTS_BALANCER_HOME"]) / "events.log").read_text(encoding="utf-8")
        self.assertIn("loadtest-end", events)
        self.assertIn('"event": "grant"', events)

    def test_background_start_and_stop(self):
        r = loadtest.start_background(agents=2, tasks=5, gb=0.05, seconds=5)
        self.assertTrue(r["ok"], r)
        deadline = time.time() + 10
        while loadtest.read_state().get("status") != "running" and time.time() < deadline:
            time.sleep(0.2)
        self.assertEqual(loadtest.read_state()["status"], "running")
        self.assertFalse(loadtest.start_background()["ok"])  # one at a time
        self.assertTrue(loadtest.stop_running()["ok"])
        self.assertEqual(loadtest.read_state()["status"], "aborted")


if __name__ == "__main__":
    unittest.main()
