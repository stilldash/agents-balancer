import json
import os
import runpy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agents_balancer import api, config, harnesses, night, onboard, service
from agents_balancer.harnesses import live
from agents_balancer.harnesses.registry import get
from agents_balancer.metrics import Proc
from agents_balancer.ui.server import connect


def _proc(pid, ppid, command, rss=100.0, cpu=1.0, age=600):
    return Proc(pid=pid, ppid=ppid, rss_mb=rss, cpu=cpu, age_s=age, state="S", command=command)


def _table(*ps):
    t = {p.pid: p for p in ps}
    for p in t.values():
        if p.ppid in t:
            t[p.ppid].children.append(p.pid)
    return t


class HermesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, HOME=tmp.name, USERPROFILE=tmp.name,
                                     HERMES_HOME=tmp.name, AGENTS_BALANCER_HOME=tmp.name))

    def test_store_filters_subagents_and_cron_and_keeps_active_registry(self):
        adapter = get("hermes")
        assert adapter is not None
        self.assertEqual(list(adapter.iter_sessions(0)), [])
        db = sqlite3.connect(self.home / "state.db")
        db.execute(
            "CREATE TABLE sessions(id, started_at, last_activity_at, ended_at, cwd, title, model, "
            "source, parent_session_id, hidden, session_key, chat_id)"
        )
        db.execute(
            "INSERT INTO sessions VALUES ('abc', 1, 5, 100, '/work/demo', 'Build', 'm', "
            "'desktop', NULL, 0, 'agent:main:local:dm:abc', 'abc')"
        )
        db.execute(
            "INSERT INTO sessions VALUES ('old_open', 1, 2, NULL, '/work/open', 'Open Chat', 'm', "
            "'desktop', NULL, 0, 'agent:main:local:dm:old_open', 'old_open')"
        )
        db.execute(
            "INSERT INTO sessions VALUES ('sub1', 1, 90, 95, '/work/demo', 'Subagent: x', 'm', "
            "'subagent', 'abc', 0, NULL, NULL)"
        )
        db.execute(
            "INSERT INTO sessions VALUES ('cron1', 1, 90, 95, '/work/demo', 'Cron run', 'm', "
            "'cron', NULL, 0, NULL, NULL)"
        )
        db.commit()
        db.close()
        (self.home / "runtime").mkdir(parents=True)
        (self.home / "runtime" / "active_sessions.json").write_text(json.dumps({
            "entries": [{
                "lease_id": "l1",
                "pid": 70001,
                "session_id": "agent:main:local:dm:old_open",
                "metadata": {"chat_id": "old_open", "live_session_id": "agent:main:local:dm:old_open"},
            }]
        }), encoding="utf-8")
        # ended_at=100 does not inflate last_active (which stays 5), while old_open stays visible via active_sessions.json
        by_id = {s.id: s for s in adapter.iter_sessions(4)}
        self.assertEqual(set(by_id), {"abc", "old_open"})
        self.assertEqual((by_id["abc"].project, by_id["abc"].title, by_id["abc"].last_active), ("demo", "Build", 5))
        self.assertEqual([s.id for s in adapter.iter_sessions(6)], ["old_open"])
        self.assertEqual(adapter.detect()["sessions_count"], 2)

    def test_live_gateway_and_desktop_hub_mapping(self):
        now = 2000.0
        db = sqlite3.connect(self.home / "state.db")
        db.execute(
            "CREATE TABLE sessions(id, started_at, last_activity_at, ended_at, cwd, title, model, "
            "source, parent_session_id, hidden, session_key, chat_id)"
        )
        db.execute(
            "INSERT INTO sessions VALUES ('local-1', 1000, 1990, NULL, '/work/alpha', 'Alpha chat', 'm', "
            "'desktop', NULL, 0, 'agent:main:local:dm:local-1', 'local-1')"
        )
        db.execute(
            "INSERT INTO sessions VALUES ('local-2', 1000, 1400, 1800, '/work/beta', 'Beta chat', 'm', "
            "'desktop', NULL, 0, 'agent:main:local:dm:local-2', 'local-2')"
        )
        db.commit()
        db.close()
        (self.home / "runtime").mkdir(parents=True)
        (self.home / "runtime" / "active_sessions.json").write_text(json.dumps({
            "entries": [{
                "lease_id": "l1",
                "pid": 80002,
                "session_id": "agent:main:local:dm:local-1",
                "metadata": {"chat_id": "local-1"},
            }]
        }), encoding="utf-8")
        gw_cmd = (
            "/opt/hermes/python3 -I -c \"import hermes_bootstrap\\012from hermes_cli.main import main\\012"
            "sys.exit(main())\"\\012 gateway run --external-supervisor"
        )
        upd_cmd = (
            "/opt/hermes/python3 -I -c \"import hermes_bootstrap\\012from hermes_cli.main import main\\012"
            "sys.exit(main())\"\\012 update --yes --gateway"
        )
        procs = _table(
            _proc(80001, 1, gw_cmd, rss=10, cpu=0.0, age=900),
            _proc(80002, 80001, gw_cmd, rss=400, cpu=22.0, age=900),
            _proc(80003, 80002, "/opt/hermes/python3 /tmp/hermes_kernel_1/hermes_kernel_runner.py", rss=250, cpu=1.0),
            _proc(80004, 80002, "/opt/fake/blender -b scene.blend", rss=1500, cpu=80.0),
            _proc(80005, 80002, "/opt/fake/tsrs --lsp --stdio", rss=600, cpu=12.0),
            _proc(80006, 80002, "/usr/bin/mcp-safari", rss=20, cpu=0.0),
            _proc(80010, 1, "/Applications/Hermes.app/Contents/MacOS/Hermes", rss=120, cpu=4.0, age=900),
            _proc(80011, 80010, "/Applications/Hermes.app/Contents/Frameworks/Hermes Helper --type=renderer", rss=450, cpu=15.0),
            _proc(80020, 1, upd_cmd, rss=90, cpu=2.0, age=30),
        )
        cfg = config.load()
        cwd = {
            80001: str(self.home),
            80003: "/work/beta/sub",
            80004: "/tmp/render",
            80005: "/work/alpha",
            80006: str(self.home),
            80010: "/",
            80020: str(self.home),
        }
        envs = {80004: {"HERMES_SESSION_ID": "local-1"}}
        with patch.object(live, "_mem", lambda p: float(p.rss_mb)), \
                patch.object(live, "env_of", lambda pid: envs.get(pid, {})):
            ss = harnesses.sessions(cfg, since_s=3600, procs=procs, cwd_fn=lambda pid: cwd.get(pid), now=now)
        by_id = {s.id: s for s in ss}
        self.assertNotIn("pid-80001", by_id)
        self.assertNotIn("pid-80010", by_id)
        self.assertNotIn("pid-80020", by_id)  # admin `hermes update` is ignored
        s1, s2 = by_id["local-1"], by_id["local-2"]
        self.assertTrue(s1.live)
        self.assertTrue(s2.live)
        # Per-session attribution: local-1 owns blender (via HERMES_SESSION_ID) + tsrs (via /work/alpha cwd);
        # local-2 owns its python kernel (via /work/beta/sub cwd); shared gateway + Electron + MCP RAM is NOT
        # dumped onto either session, and neither session carries shared_mem / (app).
        self.assertFalse(s1.shared_mem)
        self.assertFalse(s2.shared_mem)
        self.assertEqual(set(s1.heavy), {"/opt/fake/blender -b scene.blend", "/opt/fake/tsrs --lsp --stdio"})
        self.assertEqual(s1.mem_mb, 1500.0 + 600.0)
        self.assertEqual(s1.pids, [80004, 80005])
        self.assertEqual(s2.heavy, [])
        self.assertEqual(s2.mem_mb, 250.0)
        self.assertEqual(s2.pids, [80003])

        # mark_working marks local-1 working (active + heavy), not quiet local-2 (kernel is in never_touch)
        marked = {s["id"]: s["working"] for s in api.mark_working({}, [s.to_dict() for s in ss], now)}
        self.assertTrue(marked["local-1"])
        self.assertFalse(marked["local-2"])

        # night.send freezes a Hermes session's own local subprocesses, and refuses cleanly when a chat has none
        s_empty = harnesses.SessionInfo(harness="hermes", id="local-empty", live=True, pids=[])
        with patch("agents_balancer.actions._find_session", return_value=s_empty), \
                patch("agents_balancer.metrics.process_table", return_value=procs), \
                patch("agents_balancer.night.next_night", return_value=(now + 3600, False)):
            res = night.send(cfg, "hermes", "local-empty", now=now)
            self.assertFalse(res["ok"])
            self.assertIn("no local subprocesses", res["message"])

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
            from agents_balancer import slots
            queue = slots.Queue(config.load())
            hooks["pre_llm_call"](session_id="abc")
            self.assertIn("hm:abc", queue.read()["turns"])
            # Subagent turns do not register as top-level turns
            hooks["pre_llm_call"](session_id="sub1", parent_session_id="abc")
            self.assertNotIn("hm:sub1", queue.read()["turns"])
            # After context compression, conversation_id keeps the root chat ID
            event = dict(tool_name="terminal", args={"command": "blender -b -P gen.py"},
                         session_id="abc_compressed", conversation_id="abc", tool_call_id="one")
            self.assertIsNone(hooks["pre_tool_call"](**event))
            leases = queue.read()["leases"]
            self.assertTrue(leases)
            self.assertEqual(next(iter(leases.values()))["session"], "hm:abc")
            hooks["post_tool_call"](**event)
            self.assertFalse(queue.read()["leases"])
            hooks["pre_tool_call"](**event)
            hooks["on_session_end"](session_id="abc")
            st = queue.read()
            self.assertFalse(st["leases"])
            self.assertNotIn("hm:abc", st["turns"])
            with patch("subprocess.run") as run:
                run.return_value.stdout = '{"granted":false,"reason":"busy"}'
                self.assertEqual(hooks["pre_tool_call"](**event), {"action": "block", "message": "busy"})
            service.uninstall_component("hermes")
            self.assertFalse(plugin.exists())
