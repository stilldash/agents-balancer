import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (sets up sys.path, fake metrics and a temp state folder)
from agents_balancer import config as cfgmod
from agents_balancer import metrics, priorities, today
from agents_balancer.metrics import Proc

MID = time.mktime((2026, 12, 7, 0, 0, 0, 0, 0, -1))  # a local midnight
NOW = MID + 20 * 3600 + 5 * 60                         # 20:05


def at(h, m=0, s=0):
    return MID + h * 3600 + m * 60 + s


def write_logs(home: Path):
    rows = []
    t = at(8)
    while t <= NOW:
        swap, pressure, free = 2.0, 1, 60
        if at(14, 12) <= t <= at(14, 30):
            pressure, free = 4, 8
            swap = 2.0 + min(3.0, (t - at(14, 12)) / 60 * 0.5)  # +3 GB in 6 minutes
        elif at(14, 30) < t:
            swap = 2.1
        rows.append({"t": t, "pressure": pressure, "free_pct": free, "swap_gb": round(swap, 2), "thermal": 0,
                     "disk_free_gb": 118.0})
        t += 10
    (home / "samples.log").write_text("".join(json.dumps(r) + "\n" for r in rows))
    ev = [
        {"t": at(14, 10), "event": "grant", "lease": "r1", "label": "rust: cargo build --release", "waited": 0,
         "session": "cc:s1", "project": "alpha"},
        {"t": at(14, 10, 30), "event": "grant", "lease": "r2", "label": "rust: cargo build", "waited": 0,
         "session": "cc:s1", "project": "alpha"},
        {"t": at(14, 11), "event": "grant", "lease": "x1", "label": "build: xcodebuild -scheme App build",
         "waited": 0, "session": "cc:s2"},
        {"t": at(14, 14), "event": "watchdog-pause", "pid": 999, "mode": "enforce",
         "command": "xcodebuild -scheme App build"},
        {"t": at(14, 32), "event": "watchdog-resume", "pid": 999, "mode": "enforce", "command": ""},
        {"t": at(14, 40), "event": "release", "lease": "r1"},
        {"t": at(14, 41), "event": "release", "lease": "r2"},
        {"t": at(14, 50), "event": "release", "lease": "x1"},
        {"t": at(15), "event": "grant", "lease": "w1", "label": "tests: pytest -q", "waited": 180},
        {"t": at(15, 5), "event": "grant", "lease": "w2", "label": "tests: pytest -q", "waited": 200},
        {"t": at(15, 6), "event": "grant", "lease": "lt", "label": "loadtest: hog 2 GB 12s", "waited": 99},
        {"t": at(19), "event": "away-start"},
        {"t": at(19, 5), "event": "grant", "lease": "b1", "label": "blender: blender -b scene.blend",
         "waited": 0, "priority": "later"},
        {"t": at(19, 20), "event": "release", "lease": "b1"},
        {"t": at(19, 30), "event": "away-end"},
    ]
    (home / "events.log").write_text("".join(json.dumps(e) + "\n" for e in ev))


SESSIONS = [{"id": "s2", "harness": "claude-code", "project": "beta", "live": False}]


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="ab-today-"))
        self.env = mock.patch.dict(os.environ, {"AGENTS_BALANCER_HOME": str(self.home)})
        self.env.start()
        self.cfg = cfgmod.load()
        self.cfg["capacity"]["cpu_heavy"] = 4
        write_logs(self.home)
        snap = metrics.Snapshot(NOW, 1, 60, 2.1, 0, 118.4)
        self.s = today.summary(self.cfg, SESSIONS, now=NOW, snap=snap,
                               leftover_kw={"procs": {}, "env_fn": lambda p: None, "cwd_fn": lambda p: None})

    def tearDown(self):
        self.env.stop()

    def test_series_is_one_point_per_five_minutes_from_eight(self):
        s = self.s
        self.assertEqual(s["from"], at(8))
        self.assertEqual(s["bucket_s"], 300)
        pts = s["series"]
        self.assertEqual(len(pts), 12 * 12 + 2)  # 08:00 .. 20:05
        self.assertEqual(pts[0]["t"], at(8))
        self.assertEqual(pts[0]["level"], "normal")
        self.assertAlmostEqual(pts[0]["pressure"], 0.4)
        hot = next(p for p in pts if p["t"] == at(14, 15))
        self.assertEqual(hot["level"], "critical")
        self.assertGreater(hot["swap_gb"], 3)
        self.assertEqual(json.loads(json.dumps(s)), s)  # JSON-serialisable

    def test_slow_patch_names_what_ran_and_what_the_balancer_did(self):
        slow = [i for i in self.s["incidents"] if i["kind"] == "slow"]
        self.assertEqual(len(slow), 1)
        i = slow[0]
        self.assertEqual(i["t"], "14:12")
        self.assertEqual(i["title"], "Two Rust builds in alpha and an Xcode build in beta started together.")
        self.assertEqual(i["did"], "The balancer paused the Xcode build for 18 min.")

    def test_away_interval_and_away_run(self):
        self.assertEqual(self.s["away"], [{"start": at(19), "end": at(19, 30), "ongoing": False}])
        away = [i for i in self.s["incidents"] if i["kind"] == "away"]
        self.assertEqual(away[0]["title"], "You stepped away.")
        self.assertEqual(away[0]["did"], "Blender render ran and finished by 19:20.")
        self.assertEqual([i["n"] for i in self.s["incidents"]], [1, 2])

    def test_headline_status_and_footer(self):
        self.assertEqual(self.s["headline"], "All calm. One slow patch today, at 14:12.")
        self.assertEqual(self.s["status_line"], "Memory pressure normal · swap 2.1 GB, steady · 118 GB free")
        c = self.s["counts"]
        self.assertEqual((c["tasks"], c["waited"], c["mean_wait_s"], c["capacity"]), (6, 2, 190.0, 4))
        self.assertEqual(self.s["footer"], "Today the balancer ran 6 heavy tasks; 2 waited about 3 min each. "
                                           "Your Mac handles 4 at once without slowing down.")

    def test_headline_wording(self):
        self.assertEqual(today.headline([], "normal"), "All calm. No slow patches today.")
        self.assertEqual(today.headline([{"t": "1"}, {"t": "16:40"}, {"t": "16:40"}], "critical"),
                         "Your Mac is short of memory right now. Three slow patches today, the last at 16:40.")

    def test_away_from_events_still_open(self):
        ev = [{"t": at(9), "event": "away-start"}]
        self.assertEqual(today.away_intervals(ev, MID, NOW), [{"start": at(9), "end": NOW, "ongoing": True}])
        self.assertEqual(today.away_intervals([], MID, NOW, {"since": MID - 60}),
                         [{"start": MID, "end": NOW, "ongoing": True}])

    def test_away_transitions_are_logged(self):
        priorities.set_away_override(self.cfg, True)
        priorities.away_active(self.cfg)
        priorities.set_away_override(self.cfg, False)
        priorities.away_active(self.cfg)
        names = [json.loads(l)["event"] for l in (self.home / "events.log").read_text().splitlines()]
        self.assertEqual(names[-2:], ["away-start", "away-end"])


def P(pid, ppid, cmd, age=3600, rss=100.0):
    return Proc(pid, ppid, rss, 0.0, age, "S", cmd)


def table(*procs):
    t = {p.pid: p for p in procs}
    for p in t.values():
        if p.ppid in t and p.ppid != p.pid:
            t[p.ppid].children.append(p.pid)
    return t


class LeftoverTests(unittest.TestCase):
    def setUp(self):
        self.cfg = cfgmod.load()
        self.now = NOW
        self.procs = table(
            P(1, 0, "/sbin/launchd"),
            P(50, 1, "/bin/zsh -l"),
            P(100, 50, "/usr/local/bin/claude --resume"),               # live agent
            P(101, 100, "node /w/node_modules/.bin/vite"),             # its dev server: belongs to it
            P(200, 1, "node /a/node_modules/.bin/vite", age=3 * 3600, rss=400),  # left by an ended session
            *[P(300 + i, 1, "/x/ms-playwright/chromium/chrome-headless-shell --headless", rss=250) for i in range(4)],
            P(310, 300, "/x/chrome-headless-shell --type=renderer", rss=50),
            P(400, 1, "python -m pytest tests", age=600),              # born while a live session worked in /b
            P(500, 1, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),  # the user's browser
            P(600, 1, "node /u/node_modules/.bin/vite"),               # the user's own server: no agent trace
            P(700, 1, "npx vitest --watch"),                           # in a live session's pid list
        )
        self.cwd = {200: "/a", 300: "/x", 301: "/x", 302: "/x", 303: "/x", 400: "/b", 500: "/", 600: "/u", 700: "/c"}
        self.env = {300: {"CLAUDECODE": "1"}, 301: {"CLAUDECODE": "1"}, 302: {"CLAUDECODE": "1"},
                    303: {"CLAUDECODE": "1"}, 400: {"CLAUDECODE": "1"}, 500: {}, 600: {}}
        self.sessions = [
            {"id": "live1", "harness": "claude-code", "live": True, "pids": [100, 101, 700], "cwd": "/w",
             "project": "w", "started": self.now - 7200},
            {"id": "live2", "harness": "codex", "live": True, "pids": [900], "cwd": "/b", "project": "b",
             "started": self.now - 3600},
            {"id": "old", "harness": "claude-code", "live": False, "cwd": "/a", "project": "alpha",
             "started": self.now - 4 * 3600, "last_active": self.now - 2 * 3600},
        ]

    def kw(self):
        return {"procs": self.procs, "cwd_fn": self.cwd.get, "env_fn": self.env.get,
                "mem_fn": lambda p: p.rss_mb, "ports_fn": lambda pid: [5173] if pid == 200 else [], "now": self.now}

    def test_detects_only_what_agents_left_behind(self):
        found = today.find_leftovers(self.cfg, self.sessions, **self.kw())
        self.assertEqual(sorted(x.pid for x in found), [200, 300, 301, 302, 303])

    def test_groups_and_wording(self):
        r = today.leftovers(self.cfg, self.sessions, **self.kw())
        items = {i["id"]: i for i in r["items"]}
        self.assertEqual(set(items), {"browser", "dev-server"})
        b = items["browser"]
        self.assertEqual(b["title"], "Four browser automation servers in x")
        self.assertEqual(b["detail"], "Their agents are gone")
        self.assertEqual(b["mem_mb"], 1050)
        self.assertEqual(b["harness"], "claude-code")
        d = items["dev-server"]
        self.assertEqual(d["title"], "Dev server on :5173 in alpha")
        self.assertEqual(d["detail"], "Its session ended 2 hours ago")
        self.assertEqual(d["pids"], [200])
        self.assertEqual(r["total_mb"], 1450)
        self.assertEqual(r["total_gb"], 1.4)


class CloseTests(unittest.TestCase):
    """close_leftovers only ever signals children this test started."""

    def setUp(self):
        self.cfg = cfgmod.load()
        self.kids: list[subprocess.Popen] = []

    def tearDown(self):
        for k in self.kids:
            if k.poll() is None:
                k.kill()
                k.wait()

    def spawn(self, ignore_term=False):
        code = ("import signal, sys, time\n"
                + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else "")
                + "print('ready', flush=True)\ntime.sleep(60)\n")
        k = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.kids.append(k)
        self.addCleanup(k.stdout.close)
        self.assertEqual(k.stdout.readline().strip(), "ready")
        return k

    def detect(self, kid, cmd="node /a/node_modules/.bin/vite"):
        # The child looks like an orphaned dev server that an agent started (fake table, real pid).
        return {"procs": table(P(1, 0, "/sbin/launchd"), P(kid.pid, 1, cmd)), "cwd_fn": lambda p: None,
                "env_fn": lambda p: {"CLAUDECODE": "1"} if p == kid.pid else None,
                "mem_fn": lambda p: 300.0, "ports_fn": lambda p: []}

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_terminates_a_leftover(self):
        k = self.spawn()
        r = today.close_leftovers(self.cfg, ["dev-server"], sessions=[], grace=2, **self.detect(k))
        self.assertTrue(r["ok"])
        self.assertEqual(r["closed"], [k.pid])
        self.assertEqual(k.wait(timeout=5), -15)

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_kills_after_the_grace_period(self):
        k = self.spawn(ignore_term=True)
        r = today.close_leftovers(self.cfg, None, sessions=[], grace=0.5, **self.detect(k))
        self.assertEqual(r["killed"], [k.pid])
        self.assertEqual(k.wait(timeout=5), -9)

    def test_revalidates_before_signalling(self):
        k = self.spawn()
        # another kind than the one asked for
        r = today.close_leftovers(self.cfg, "browser", sessions=[], grace=0.5, **self.detect(k))
        self.assertEqual(r["closed"], [])
        # now part of a live session
        live = [{"id": "s", "live": True, "pids": [k.pid], "cwd": "/a", "started": 0}]
        r = today.close_leftovers(self.cfg, ["dev-server"], sessions=live, grace=0.5, **self.detect(k))
        self.assertEqual(r["closed"], [])
        # pids the UI showed that are not leftovers any more
        r = today.close_leftovers(self.cfg, None, [k.pid + 100000], sessions=[], grace=0.5, **self.detect(k))
        self.assertEqual(r["closed"], [])
        time.sleep(0.2)
        self.assertIsNone(k.poll())


class WiringTests(unittest.TestCase):
    def test_action_and_cli(self):
        from agents_balancer import cli
        from agents_balancer.ui import server
        cfg = cfgmod.load()
        with mock.patch.object(today, "close_leftovers", return_value={"ok": True, "message": "x"}) as m:
            r = server.make_dispatcher(cfg)("close_leftovers", {"ids": ["browser"]})
        self.assertTrue(r["ok"])
        m.assert_called_once_with(cfg, ["browser"], None)
        args = cli.build_parser().parse_args(["today", "--json"])
        self.assertIs(args.func, today.cmd_today)


if __name__ == "__main__":
    unittest.main()
