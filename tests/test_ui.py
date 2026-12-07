import json
import time
import unittest
import urllib.error
import urllib.request

import helpers  # noqa: F401  (sets sys.path and test env)
from agents_balancer.ui import demo, model, server


def _req(url, data=None, headers=None, method=None):
    r = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.headers, e.read()


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        self.actions = []

        def provider():
            self.calls += 1
            return demo.snapshot()

        def dispatch(name, args):
            self.actions.append((name, args))
            if name == "boom":
                raise RuntimeError("kaboom")
            if name == "missing":
                raise ImportError("no priorities", name="agents_balancer.priorities")
            return {"ok": True, "message": f"did {name}"}

        self.provider = server.CachedProvider(provider, ttl=60)
        self.srv = server.DashboardServer(self.provider, dispatch, port=0).start()
        self.base = f"http://127.0.0.1:{self.srv.port}"
        self.tok = self.srv.token

    def tearDown(self):
        self.srv.stop()

    def test_port_is_random_and_never_8765(self):
        self.assertNotEqual(self.srv.port, 8765)
        self.assertGreater(self.srv.port, 0)
        with self.assertRaises(ValueError):
            server.DashboardServer(self.provider, lambda n, a: {}, port=8765)

    def test_token_required(self):
        for path in ("/", "/api/snapshot", "/api/snapshot?token=wrong"):
            code, _, _ = _req(self.base + path)
            self.assertEqual(code, 403, path)
        code, _, _ = _req(self.base + "/api/action", data=b'{"action":"x"}', method="POST",
                          headers={"Content-Type": "application/json"})
        self.assertEqual(code, 403)
        self.assertEqual(self.actions, [])

    def test_foreign_host_header_rejected(self):
        code, _, _ = _req(f"{self.base}/api/snapshot?token={self.tok}", headers={"Host": "evil.example:80"})
        self.assertEqual(code, 403)

    def test_snapshot_json_and_cache(self):
        code, hdr, body = _req(f"{self.base}/api/snapshot", headers={server.TOKEN_HEADER: self.tok})
        self.assertEqual(code, 200)
        self.assertIn("application/json", hdr["Content-Type"])
        snap = json.loads(body)
        for key in ("machine", "queue", "sessions", "away"):
            self.assertIn(key, snap)
        _req(f"{self.base}/api/snapshot?token={self.tok}")
        self.assertEqual(self.calls, 1)  # second request served from the cache

    def test_post_action(self):
        body = json.dumps({"action": "set_priority", "args": {"target": "project:x", "level": "low"}}).encode()
        code, _, out = _req(f"{self.base}/api/action?token={self.tok}", data=body, method="POST",
                            headers={"Content-Type": "application/json"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(out), {"ok": True, "message": "did set_priority"})
        self.assertEqual(self.actions, [("set_priority", {"target": "project:x", "level": "low"})])

    def test_action_errors_become_messages(self):
        for name, want in (("boom", "kaboom"), ("missing", "not available")):
            body = json.dumps({"action": name, "args": {}}).encode()
            code, _, out = _req(f"{self.base}/api/action", data=body, method="POST",
                                headers={server.TOKEN_HEADER: self.tok})
            res = json.loads(out)
            self.assertEqual(code, 200)
            self.assertFalse(res["ok"])
            self.assertIn(want, res["message"])
        code, _, _ = _req(f"{self.base}/api/action?token={self.tok}", data=b"not json", method="POST")
        self.assertEqual(code, 400)

    def test_index_served(self):
        code, hdr, body = _req(f"{self.base}/?token={self.tok}")
        self.assertEqual(code, 200)
        self.assertIn("text/html", hdr["Content-Type"])
        self.assertIn(b"/api/snapshot", body)
        self.assertIn("frame-ancestors 'none'", hdr["Content-Security-Policy"])
        self.assertNotIn(b"http://", body.replace(b"http://127.0.0.1", b"").replace(b"http://www.w3.org/", b""))  # no CDN


    def test_panel_served(self):
        code, _, body = _req(f"{self.base}/panel?token={self.tok}")
        self.assertEqual(code, 200)
        for needle in (b"Memory pressure", b"Disk free", b"abapp://", b'id="settings"'):
            self.assertIn(needle, body)
        self.assertNotIn(b"Night mode", body)
        self.assertNotIn(b"/*LOGOS*/", body)  # agent logos are inlined
        for logo in (b'"claude":', b'"codex":', b'"gemini":', b'"cursor":', b'"opencode":', b'"kimi":', b'"zai":'):
            self.assertIn(logo, body)
        self.assertNotIn(b"<title>", body.split(b"const LOGOS", 1)[1][:60000])

    def test_open_dashboard_uses_own_url(self):
        from unittest import mock
        with mock.patch("webbrowser.open", return_value=True) as op:
            code, _, body = _req(f"{self.base}/api/action", json.dumps({"action": "open_dashboard"}).encode(),
                                 {"X-AB-Token": self.tok, "Content-Type": "application/json"}, "POST")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        op.assert_called_once_with(self.srv.url)
        self.assertEqual(self.actions, [])  # never reaches the dispatcher


class DispatcherTests(unittest.TestCase):
    def test_disconnect_agent_rejects_unknown(self):
        r = server.safe_dispatch(server.make_dispatcher({}), "disconnect_agent", {"component": "nope"})
        self.assertFalse(r["ok"])
        self.assertIn("unknown component", r["message"])

    def test_unknown_action_and_bad_level(self):
        d = server.make_dispatcher({})
        self.assertFalse(server.safe_dispatch(d, "nope", {})["ok"])
        self.assertIn("unknown level", server.safe_dispatch(d, "set_priority", {"target": "x", "level": "max"})["message"])
        self.assertIn("missing argument", server.safe_dispatch(d, "release_lease", {})["message"])

    def test_pause_all_without_heavy_sessions(self):
        r = server.pause_all({}, {"sessions": [{"live": True, "heavy": []}]})
        self.assertTrue(r["ok"])
        self.assertIn("no live sessions", r["message"])

    def test_cached_provider_ttl(self):
        n = []
        p = server.CachedProvider(lambda: n.append(1) or {"n": len(n)}, ttl=0.1)
        p(), p()
        self.assertEqual(len(n), 1)
        time.sleep(0.2)  # Windows monotonic clock ticks every ~16 ms
        p()
        self.assertEqual(len(n), 2)
        p.invalidate()
        p()
        self.assertEqual(len(n), 3)


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.snap = demo.snapshot()

    def test_task_names(self):
        cases = {"build: cargo build --release": "Rust build", "tests: cargo test -p x": "Rust tests",
                 "tests: pytest -x": "Python tests", "build: xcodebuild -scheme App test": "Xcode tests",
                 "build: pnpm run build": "JS build", "render: blender -b a.blend": "Blender render",
                 "heavy: /opt/bin/whatever --flag": "whatever --flag",
                 "js: npm ci 2>&1 | tail -5": "Installing packages",
                 "/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework/Helpers/Go": "Browser (Chrome)", "build: cd /x && make -j8": "Native build",
                 "heavy: cd /x && ./gen.sh a b": "gen.sh a",
                 "/opt/homebrew/Cellar/python@3.14/3.14.7/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python /opt/homebrew/bin/whisper part1.wav": "Speech transcription",
                 "python3 -u scripts/scrape.py --all": "scrape.py --all", "python -m pkg.worker x": "pkg.worker x",
                 "uv run train.py": "train.py", r"C:\Python312\python.exe C:\work\job.py": "job.py", "": "Heavy task", None: "Heavy task"}
        for label, want in cases.items():
            self.assertEqual(model.task_name(label), want, label)

    def test_enrich_names_agents_and_projects(self):
        from agents_balancer import api
        q = {"running": [{"label": "build: cargo build", "session": "cc:abc"}],
             "waiting": [{"label": "tests: pytest", "session": "pi:zzz"}],
             "paused": {"42": {"command": "xcodebuild build", "session": "claude-code:abc"}}}
        api._enrich(q, [{"id": "abc", "harness": "claude-code", "project": "shop", "title": "Fix cart"}])
        self.assertEqual((q["running"][0]["name"], q["running"][0]["harness"], q["running"][0]["project"]),
                         ("Rust build", "claude-code", "shop"))
        self.assertEqual((q["waiting"][0]["harness"], q["waiting"][0]["project"]), ("pi", ""))
        self.assertEqual((q["paused"]["42"]["name"], q["paused"]["42"]["project"]), ("Xcode build", "shop"))

    def test_swap_trend_needs_a_minute(self):
        from agents_balancer import api
        api._swap_hist.clear()
        self.assertIsNone(api._swap_trend(1000.0, 2.0))
        self.assertEqual(api._swap_trend(1090.0, 4.5), 2.5)
        self.assertEqual(api._swap_trend(1000.0 + api.SWAP_WINDOW_S + 50, 4.5), 0.0)

    def test_icon_state(self):
        self.assertEqual(model.icon_state(None), model.WARN)
        s = {"machine": {"pressure": "normal", "free_pct": 60, "thermal": "nominal"}, "queue": {}}
        self.assertEqual(model.icon_state(s), model.OK)
        s["queue"]["waiting"] = [{"id": "w"}]
        self.assertEqual(model.icon_state(s), model.WARN)
        s["queue"]["paused"] = {"123": {}}
        self.assertEqual(model.icon_state(s), model.CRITICAL)
        self.assertEqual(model.icon_state({"machine": {"pressure": "critical"}}), model.CRITICAL)

    def test_status_line(self):
        self.assertEqual(model.status_line(self.snap), "mem 41% free · 2 running · 2 waiting · 1 later")
        self.assertEqual(model.status_line({}), "no data yet")
        self.assertEqual(model.status_line({"machine": {}, "queue": {}}), "mem ? · 0 running · 0 waiting")

    def test_top_sessions_sorted_by_load(self):
        lines = model.top_session_lines(self.snap)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("Claude · web-shop"))
        self.assertIn("3.8 GB", lines[0])
        self.assertTrue(lines[1].startswith("Codex · data-pipeline"))
        self.assertEqual(model.top_session_lines({"sessions": [{"live": False}]}), [])

    def test_gauge_and_title(self):
        g = model.gauge_levels(self.snap)
        self.assertEqual(len(g), 2)
        self.assertAlmostEqual(g[0], 0.59)
        self.assertEqual(g[1], 1.0)  # someone is waiting
        self.assertEqual(model.gauge_levels(None), [0.0, 0.0])
        self.assertEqual(model.title_text(self.snap), "")

    def test_tray_state(self):
        self.assertEqual(model.tray_state(None), model.CALM)
        s = {"machine": {"pressure": "normal"}, "queue": {"running": [{"id": "r"}]}, "away": {"active": False}}
        self.assertEqual(model.tray_state(s), model.CALM)
        s["away"]["active"] = True
        self.assertEqual(model.tray_state(s), model.AWAY)
        s["queue"]["waiting"] = [{"id": "w"}]
        self.assertEqual(model.tray_state(s), model.WAITING)
        s["queue"]["gate"] = "swap 13.0 GB > 12.0 GB"
        self.assertEqual(model.tray_state(s), model.ALERT)
        s["queue"]["gate"] = "thermal serious"
        self.assertEqual(model.tray_state(s), model.WAITING)
        self.assertEqual(model.tray_state({"machine": {"pressure": "critical"}}), model.ALERT)
        self.assertEqual(model.tray_state({"queue": {"paused": {"1": {}}}}), model.ALERT)
        self.assertEqual(model.tray_state(self.snap), model.WAITING)

    def test_fmt(self):
        self.assertEqual(model.fmt_duration(45), "45s")
        self.assertEqual(model.fmt_duration(2 * 3600 + 13 * 60), "2h 13m")
        self.assertEqual(model.fmt_duration(3 * 86400), "3d")
        self.assertEqual(model.fmt_mem(512), "512 MB")


class TrayIconTests(unittest.TestCase):
    def test_render_icon_if_pillow(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow not installed")
        from agents_balancer.ui import tray
        img = tray.render_icon(demo.snapshot(), size=32)
        self.assertEqual(img.size, (32, 32))
        self.assertEqual(tray.render_icon(None).size, (64, 64))

    def test_tray_without_pystray_exits_2(self):
        try:
            import pystray  # noqa: F401
            import PIL  # noqa: F401
            self.skipTest("tray extras installed")
        except ImportError:
            pass
        from agents_balancer.ui import tray
        self.assertEqual(tray.run({}), 2)


class WorkingTests(unittest.TestCase):
    def test_mark_working(self):
        from agents_balancer import api
        now = 1000.0
        q = {"turns": {"cc:a": 900.0}, "running": [{"session": "cc:b"}], "waiting": [], "paused": {}}
        ss = [{"id": "a", "live": True, "last_active": 0}, {"id": "b", "live": True, "last_active": 0},
              {"id": "c", "live": True, "last_active": 990}, {"id": "d", "live": True, "last_active": 0, "cpu_pct": 1},
              {"id": "e", "live": False, "last_active": 999}]
        got = {s["id"]: (s["working"], s["working_since"]) for s in api.mark_working(q, ss, now)}
        self.assertEqual(got, {"a": (True, 900.0), "b": (True, None), "c": (True, None), "d": (False, None), "e": (False, None)})

    def test_limits_from_panel(self):
        from agents_balancer import config
        cfg = config.load()
        config.apply_limits(cfg, {"hold_mem_pct": 85, "max_sessions": 2, "disk_warn": "10%"})
        self.assertEqual(config.limits(cfg)["hold_mem_pct"], 85)
        self.assertEqual(cfg["gates"]["min_free_pct"], 15)
        self.assertEqual(cfg["general"]["max_active_sessions"], 2)
        self.assertEqual(config.limits(cfg)["disk_warn"], "10%")


if __name__ == "__main__":
    unittest.main()

