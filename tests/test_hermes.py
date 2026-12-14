import os
import runpy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agents_balancer import onboard, service
from agents_balancer.harnesses.registry import get
from agents_balancer.ui.server import connect


class HermesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, HERMES_HOME=tmp.name, AGENTS_BALANCER_HOME=tmp.name))

    def test_store(self):
        adapter = get("hermes")
        assert adapter is not None
        self.assertEqual(list(adapter.iter_sessions(0)), [])
        db = sqlite3.connect(self.home / "state.db")
        db.execute("CREATE TABLE sessions(id, started_at, last_activity_at, cwd, title, model)")
        db.execute("INSERT INTO sessions VALUES ('abc', 1, 5, '/work/demo', 'Build', 'm')")
        db.commit()
        db.close()
        session, = adapter.iter_sessions(4)
        self.assertEqual((session.id, session.project, session.title), ("abc", "demo", "Build"))
        self.assertEqual(list(adapter.iter_sessions(6)), [])
        self.assertEqual(adapter.detect()["sessions_count"], 1)

    def test_failed_activation_and_foreign_files(self):
        with patch.object(service, "hermes_toggle", return_value=False):
            self.assertFalse(connect("hermes")["ok"])
        self.assertFalse(service.hermes_owned())
        folder = service.hermes_plugin()
        folder.mkdir(parents=True, exist_ok=True)
        manifest = folder / "plugin.yaml"
        manifest.write_text("name: other", encoding="utf-8")
        self.assertFalse(connect("hermes")["ok"])
        self.assertEqual(manifest.read_text(encoding="utf-8"), "name: other")

    def test_plugin(self):
        self.assertIn("hermes", onboard.present_agents())
        plugin = self.home / "plugins/agents-balancer/__init__.py"
        service.install_component("hermes", dry_run=True)
        self.assertFalse(plugin.exists())
        with patch.object(service, "hermes_toggle", return_value=True):
            self.assertTrue(connect("hermes")["ok"])
            self.assertTrue(service.integration_status()["hermes"])
            hooks = {}
            class Context:
                register_hook = staticmethod(hooks.__setitem__)
            runpy.run_path(str(plugin))["register"](Context())
            event = dict(tool_name="terminal", args={"command": "blender -b -P gen.py"},
                         session_id="abc", tool_call_id="one")
            from agents_balancer import config, slots
            queue = slots.Queue(config.load())
            self.assertIsNone(hooks["pre_tool_call"](**event))
            self.assertTrue(queue.read()["leases"])
            hooks["post_tool_call"](**event)
            self.assertFalse(queue.read()["leases"])
            hooks["pre_tool_call"](**event)
            hooks["on_session_end"](session_id="abc")
            self.assertFalse(queue.read()["leases"])
            with patch("subprocess.run") as run:
                run.return_value.stdout = '{"granted":false,"reason":"busy"}'
                self.assertEqual(hooks["pre_tool_call"](**event), {"action": "block", "message": "busy"})
            service.uninstall_component("hermes")
            self.assertFalse(plugin.exists())