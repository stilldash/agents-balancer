"""Harness adapters, live-process mapping, limits, statusline tap, usage and the parse cache.

All data comes from synthetic fake home dirs in tests/fixtures/harnesses (copied to a temp dir).
"""
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import ROOT

from agents_balancer import config as cfgmod
from agents_balancer import harnesses
from agents_balancer.harnesses import common, live, statusline
from agents_balancer.harnesses.aider import ADAPTER as AIDER
from agents_balancer.harnesses.claude_code import ADAPTER as CLAUDE
from agents_balancer.harnesses.cli import parse_duration
from agents_balancer.harnesses.codex import ADAPTER as CODEX
from agents_balancer.harnesses.common import Ctx, Index
from agents_balancer.harnesses.cursor import ADAPTER as CURSOR
from agents_balancer.metrics import Proc

FIX = ROOT / "tests" / "fixtures" / "harnesses" / "home"
FIXED = 1767355200.0  # 2026-01-02T12:00:00Z, the fixtures' "now"
SID = "11111111-1111-4111-8111-111111111111"
SID2 = "11111111-2222-4111-8111-111111111111"
CID = "22222222-2222-4222-8222-222222222222"
PID = "33333333-3333-4333-8333-333333333333"
BIN = str(ROOT / "bin" / "agents-balancer")
# bin/agents-balancer is a POSIX shell script; Windows runs the module (or the installed .exe)
CLI = [BIN] if os.name != "nt" else [sys.executable, "-m", "agents_balancer"]


def proc(pid, ppid, command, rss=100.0, cpu=1.0, age=600):
    return Proc(pid=pid, ppid=ppid, rss_mb=rss, cpu=cpu, age_s=age, state="S", command=command)


def table(*ps):
    t = {p.pid: p for p in ps}
    for p in t.values():
        if p.ppid in t:
            t[p.ppid].children.append(p.pid)
    return t


class FakeHome(unittest.TestCase):
    """Each test gets a fresh copy of the fixture home (mtimes set to FIXED - 10 min) and state dir."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ab-harness-"))
        self.home = self.tmp / "home"
        shutil.copytree(FIX, self.home, copy_function=shutil.copy)
        for dp, dn, fn in os.walk(self.home):
            for f in fn + dn:
                os.utime(os.path.join(dp, f), (FIXED - 600, FIXED - 600))
        self.state = self.tmp / "state"
        env = {k: v for k, v in os.environ.items()
               if k not in ("CODEX_HOME", "PI_CODING_AGENT_DIR", "CLAUDE_CONFIG_DIR", "XDG_DATA_HOME")}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), AGENTS_BALANCER_HOME=str(self.state))
        self.env = env
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = cfgmod.load()

    def sessions(self, procs=None, cwd=None, since_s=86400, **kw):
        cwd = cwd or {}
        return harnesses.sessions(self.cfg, since_s=since_s, procs=procs or {}, cwd_fn=lambda pid: cwd.get(pid),
                                  now=FIXED, **kw)

    def by_id(self, ss):
        return {s.id: s for s in ss}


class ParserTests(FakeHome):
    def test_claude_session(self):
        s = self.by_id(self.sessions())[SID]
        self.assertEqual(s.harness, "claude-code")
        self.assertEqual(s.cwd, "/tmp/demo-alpha")
        self.assertEqual(s.project, "demo-alpha")
        self.assertEqual(s.title, "Demo: hello endpoint")  # custom title beats ai title and first prompt
        self.assertEqual(s.model, "claude-test-1")
        # duplicate (message id, request id) counted once; the subagent file counts under the parent
        self.assertEqual((s.tokens_in, s.tokens_out, s.tokens_cache), (16, 72, 3207))
        self.assertAlmostEqual(s.started, FIXED - 2 * 3600, delta=1)
        self.assertTrue(s.path.endswith(f"{SID}.jsonl"))
        self.assertFalse(s.live)

    def test_claude_first_prompt_title_skips_injected_text(self):
        s = self.by_id(self.sessions())[SID2]
        self.assertEqual(s.title, "Fix the flaky test")
        self.assertEqual((s.tokens_in, s.tokens_out, s.tokens_cache), (100, 200, 700))

    def test_codex_session(self):
        s = self.by_id(self.sessions())[CID]
        self.assertEqual((s.harness, s.cwd, s.model), ("codex", "/tmp/demo-beta", "gpt-test-codex"))
        self.assertEqual(s.title, "Parser refactor")  # from session_index.jsonl
        self.assertEqual((s.tokens_in, s.tokens_out, s.tokens_cache), (1600, 300, 1400))

    def test_codex_title_falls_back_to_first_prompt(self):
        os.unlink(self.home / ".codex" / "session_index.jsonl")
        self.assertEqual(self.by_id(self.sessions())[CID].title, "Refactor the parser module")

    def test_codex_home_env(self):
        alt = self.tmp / "alt-codex"
        shutil.move(str(self.home / ".codex"), alt)
        self.assertNotIn(CID, self.by_id(self.sessions()))
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(alt)}):
            self.assertIn(CID, self.by_id(self.sessions()))

    def test_pi_session(self):
        s = self.by_id(self.sessions())[PID]
        self.assertEqual((s.harness, s.cwd, s.model, s.title), ("pi", "/tmp/demo-gamma", "qwen-test", "Readme summary"))
        self.assertEqual((s.tokens_in, s.tokens_out, s.tokens_cache), (110, 35, 50))

    def test_pi_agent_dir_env(self):
        alt = self.tmp / "pi-agent"
        shutil.move(str(self.home / ".pi" / "agent"), alt)
        with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(alt)}):
            self.assertIn(PID, self.by_id(self.sessions()))

    def test_experimental_opencode_and_gemini(self):
        ss = self.by_id(harnesses.sessions(self.cfg, since_s=86400, procs={}, cwd_fn=lambda p: None, now=FIXED))
        oc = ss["ses_demo1"]
        self.assertEqual((oc.harness, oc.title, oc.cwd, oc.model), ("opencode", "Opencode demo", "/tmp/demo-delta", "oc-model"))
        self.assertEqual((oc.tokens_in, oc.tokens_out, oc.tokens_cache), (7, 10, 10))
        g = ss["gem-demo-1"]
        self.assertEqual((g.harness, g.title, g.model), ("gemini", "List the files", "gemini-test"))
        self.assertEqual((g.tokens_in, g.tokens_out, g.tokens_cache), (30, 10, 20))
        self.assertIsNone(g.cwd)  # project hash unknown without a hint
        ctx = Ctx(self.cfg, Index(None), 0, FIXED, hint_dirs={"/tmp/demo-zeta"})
        from agents_balancer.harnesses.gemini import ADAPTER as GEMINI
        self.assertEqual(GEMINI.scan(ctx)[0][0].cwd, "/tmp/demo-zeta")

    def test_experimental_cursor(self):
        chat = self.home / ".cursor" / "chats" / hashlib.md5(b"/tmp/demo-eta").hexdigest() / "chat-1"
        chat.mkdir(parents=True)
        con = sqlite3.connect(chat / "store.db")
        meta = json.dumps({"name": "Cursor demo chat", "createdAt": int((FIXED - 900) * 1000)})
        con.execute("CREATE TABLE meta (key TEXT, value TEXT)")
        con.execute("INSERT INTO meta VALUES ('0', ?)", (meta.encode().hex(),))
        con.commit()
        con.close()
        ctx = Ctx(self.cfg, Index(None), FIXED - 86400, FIXED, hint_dirs={"/tmp/demo-eta"})
        (s, _), = CURSOR.scan(ctx)
        self.assertEqual((s.id, s.title, s.cwd), ("chat-1", "Cursor demo chat", "/tmp/demo-eta"))

    def test_experimental_aider_only_in_known_dirs(self):
        proj = self.tmp / "aider-proj"
        proj.mkdir()
        (proj / ".aider.chat.history.md").write_text(
            "\n# aider chat started at 2026-01-01 09:00:00\n\n#### old question\n\n"
            "# aider chat started at 2026-01-02 09:00:00\n\n#### add a docstring to main\n\n"
            "> Tokens: 2.5k sent, 1k cache hit, 120 received. Cost: $0.01 message, $0.01 session.\n")
        self.assertEqual(AIDER.scan(Ctx(self.cfg, Index(None), 0, FIXED)), [])
        (s, _), = AIDER.scan(Ctx(self.cfg, Index(None), 0, FIXED, hint_dirs={str(proj)}))
        self.assertEqual((s.title, s.tokens_in, s.tokens_out, s.tokens_cache), ("add a docstring to main", 2500, 120, 1000))

    def test_broken_and_unknown_files_never_crash(self):
        d = self.home / ".claude" / "projects" / "-tmp-junk"
        d.mkdir()
        (d / "junk.jsonl").write_bytes(b"\x00\xff garbage\n{\"type\":\"assistant\",\"usage\"\n[1,2]\n")
        (self.home / ".gemini" / "tmp" / "x" / "chats").mkdir(parents=True)
        (self.home / ".gemini" / "tmp" / "x" / "chats" / "session-bad.json").write_text("[]")
        ss = self.by_id(self.sessions())
        self.assertIn("junk", ss)
        self.assertEqual(ss["junk"].tokens_in, 0)

    def test_since_window_uses_mtime(self):
        self.assertEqual(self.sessions(since_s=60), [])
        self.assertGreaterEqual(len(self.sessions(since_s=3600)), 5)

    def test_detect(self):
        d = {h["name"]: h for h in harnesses.detect(self.cfg, procs={})}
        self.assertTrue(d["claude-code"]["installed"])
        self.assertEqual(d["claude-code"]["sessions_count"], 2)
        self.assertEqual(d["codex"]["sessions_count"], 1)
        self.assertEqual(d["pi"]["sessions_count"], 1)
        self.assertTrue(d["opencode"]["experimental"])
        self.assertFalse(d["cursor"]["installed"] and not shutil.which("cursor-agent"))
        self.assertIn("orca", d)


class LimitTests(FakeHome):
    def test_codex_limits_and_expiry(self):
        lims = {x.name: x for x in CODEX.limits(self.cfg, index=Index(None), now=FIXED)}
        self.assertEqual(set(lims), {"5h", "weekly"})
        self.assertEqual((lims["5h"].used_pct, lims["5h"].plan, lims["5h"].source), (20.0, "plus", "codex-log"))
        self.assertEqual(lims["weekly"].window_minutes, 10080)
        self.assertEqual(lims["5h"].resets_at, FIXED + 3600)
        later = {x.name for x in CODEX.limits(self.cfg, index=Index(None), now=FIXED + 7200)}
        self.assertEqual(later, {"weekly"})  # the 5h window rolled over

    def test_statusline_record_and_expiry(self):
        now = time.time()
        payload = {"session_id": "s-1", "model": {"id": "claude-test-1"}, "cost": {"total_cost_usd": 1.25},
                   "rate_limits": {"five_hour": {"used_percentage": 23.4, "resets_at": now + 3600},
                                   "seven_day": {"used_percentage": 41, "resets_at": now + 86400},
                                   "seven_day_opus": {"used_percentage": 5, "resets_at": now - 10}}}
        statusline.record(payload)
        stored = json.loads(statusline.store_path().read_text())
        self.assertEqual(stored["sessions"]["s-1"]["cost_usd"], 1.25)
        lims = {x.name: x for x in harnesses.limits(self.cfg) if x.harness == "claude-code"}
        self.assertEqual(set(lims), {"5h", "weekly"})  # the expired window is dropped
        self.assertEqual(lims["5h"].used_pct, 23.4)
        self.assertEqual(lims["5h"].source, "claude-statusline")
        # ISO resets_at works too
        statusline.record({"rate_limits": {"five_hour": {"used_percentage": 1, "resets_at": "2000-01-01T00:00:00Z"}}})
        self.assertEqual([x.name for x in harnesses.limits(self.cfg) if x.harness == "claude-code"], [])

    def test_statusline_default_line_and_queue(self):
        now = time.time()
        (self.state).mkdir(parents=True, exist_ok=True)
        (self.state / "state.json").write_text(json.dumps({"waiters": {"w1": {}}, "leases": {}}))
        out = io.StringIO()
        data = {"rate_limits": {"five_hour": {"used_percentage": 23, "resets_at": now + 600},
                                "seven_day": {"used_percentage": 41.2, "resets_at": now + 6000}}}
        rc = statusline.run(self.cfg, stdin=io.BytesIO(json.dumps(data).encode()), stdout=out)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "5h 23% · 7d 41% · queue 1 waiting")

    def test_statusline_garbage_input_is_quiet(self):
        out = io.StringIO()
        self.assertEqual(statusline.run(self.cfg, stdin=io.BytesIO(b"\xff not json"), stdout=out), 0)
        self.assertEqual(out.getvalue().strip(), "agents-balancer")

    def test_statusline_chain(self):
        cfg = dict(self.cfg, harnesses={"claude-code": {"statusline_chain":
                                                       f"{sys.executable} -c \"import sys,json;"
                                                       f"print('mine', json.load(sys.stdin)['session_id'])\""}})
        out = io.StringIO()
        data = {"session_id": "abc", "rate_limits": {"five_hour": {"used_percentage": 9, "resets_at": time.time() + 99}}}
        statusline.run(cfg, stdin=io.BytesIO(json.dumps(data).encode()), stdout=out)
        self.assertEqual(out.getvalue().strip(), "mine abc")
        self.assertEqual([x.used_pct for x in statusline.limits()], [9.0])  # still recorded

    def test_statusline_cli_end_to_end(self):
        conf = self.tmp / "config.toml"
        conf.write_text('[harnesses.claude-code]\nstatusline_chain = "echo chained"\n')
        env = dict(self.env, AGENTS_BALANCER_CONFIG=str(conf))
        data = {"session_id": "x", "rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": time.time() + 99}}}
        t = time.time()
        r = subprocess.run([*CLI, "statusline"], input=json.dumps(data), capture_output=True, text=True, encoding="utf-8", env=env, timeout=20)
        self.assertLess(time.time() - t, 5)
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, "chained", ""))
        r = subprocess.run([*CLI, "limits", "--json"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=20)
        self.assertEqual([x["used_pct"] for x in json.loads(r.stdout) if x["harness"] == "claude-code"], [50])


class LiveTests(FakeHome):
    def test_program_of(self):
        no = lambda p: False  # noqa: E731
        self.assertEqual(live.program_of("/opt/x/bin/claude --resume=abc", exists=no), "/opt/x/bin/claude")
        self.assertEqual(live.program_of("node /opt/x/bin/codex resume", exists=no), "/opt/x/bin/codex")
        app = "/A B/Support/claude.app/Contents/MacOS/claude"
        self.assertEqual(live.program_of(app + " --output-format x", exists=lambda p: p == app), app)
        self.assertEqual(live.program_of("pi"), "pi")

    def test_program_of_windows(self):
        no = lambda p: False  # noqa: E731
        claude = r"C:\Users\u\AppData\Local\Claude-Data\c\claude-code\2.1\x\claude.exe"
        self.assertTrue(live.program_of(claude + " --output-format stream-json", exists=no).endswith("/x/claude"))
        pi = (r"C:\Users\u\AppData\Local\pi-node\current\node.exe "
              r"C:\Users\u\.pi\agent\node_modules\@earendil-works\pi-coding-agent\dist\bundle\cli")
        self.assertIn("/pi-coding-agent/", live.program_of(pi, exists=no))
        quoted = r'"C:\Program Files\nodejs\node.exe" C:\x\@openai\codex\bin\codex.js resume'
        self.assertEqual(live.program_of(quoted, exists=no), "C:/x/@openai/codex/bin/codex.js")

    def test_mapping(self):
        procs = table(
            proc(900001, 1, "/Applications/Fake.app/Contents/MacOS/Fake"),
            proc(900002, 900001, f"/opt/fake/bin/claude --output-format stream-json --resume={SID}", rss=300, cpu=2.5),
            proc(900003, 900002, "/bin/zsh -c blender -b scene.blend", rss=5),
            proc(900004, 900003, "/opt/fake/blender -b scene.blend", rss=2048, cpu=90),
            # codex: node shim -> native binary, matched by cwd
            proc(900010, 1, "node /opt/fake/lib/node_modules/@openai/codex/bin/codex.js", rss=50, age=1200),
            proc(900011, 900010, "/opt/fake/vendor/codex/codex", rss=150, cpu=4),
            # pi under Orca
            proc(900020, 1, "/Applications/Orca.app/Contents/MacOS/Orca"),
            proc(900021, 900020, "/Applications/Orca.app/Contents/MacOS/orca-provider-exec -- /opt/fake/bin/pi --mode rpc"),
            proc(900022, 900021, "pi", rss=80),
            # a claude nobody knows about
            proc(900030, 1, "claude -p hello", rss=60, age=30),
            # not agents
            proc(900040, 1, "/usr/bin/vim pi"),
            proc(900041, 1, "/opt/fake/Claude.app/Contents/MacOS/Claude"),
        )
        cwd = {900002: "/elsewhere", 900011: "/tmp/demo-beta", 900010: "/tmp/demo-beta", 900022: "/tmp/demo-gamma",
               900030: "/tmp/new-project"}
        with mock.patch.object(live, "_mem", lambda p: float(p.rss_mb)):
            ss = self.sessions(procs=procs, cwd=cwd)
        by = self.by_id(ss)
        cc = by[SID]  # by session id on the command line, even though the cwd differs
        self.assertTrue(cc.live)
        self.assertEqual(cc.pids, [900002, 900003, 900004])
        self.assertEqual(cc.mem_mb, 300 + 5 + 2048)
        self.assertAlmostEqual(cc.cpu_pct, 2.5 + 1 + 90)
        self.assertEqual(cc.heavy, ["/opt/fake/blender -b scene.blend"])
        cx = by[CID]  # by cwd; the shim and the native binary are one session
        self.assertTrue(cx.live)
        self.assertEqual(sorted(cx.pids), [900010, 900011])
        pi = by[PID]
        self.assertEqual((pi.harness, pi.live, pi.pids), ("orca", True, [900022]))
        new = by["pid-900030"]
        self.assertEqual((new.harness, new.cwd, new.project, new.live), ("claude-code", "/tmp/new-project", "new-project", True))
        self.assertEqual(sum(1 for s in ss if s.live), 4)
        self.assertEqual(ss[0].live, True)  # live first
        self.assertEqual([s.id for s in self.sessions(procs=procs, cwd=cwd, live_only=True)
                          if not s.live], [])

    def test_cwd_match_requires_recent_activity(self):
        # a process started after the session's last activity in that cwd is a new, unwritten session
        procs = table(proc(900050, 1, "/opt/fake/bin/codex", age=60))
        ss = self.sessions(procs=procs, cwd={900050: "/tmp/demo-beta"})
        self.assertFalse(self.by_id(ss)[CID].live)
        self.assertIn("pid-900050", self.by_id(ss))

    def test_live_session_older_than_window_is_loaded_by_id(self):
        procs = table(proc(900060, 1, f"/opt/fake/bin/claude --resume {SID2}"))
        ss = self.sessions(procs=procs, since_s=1)  # nothing is recent, but the live one is found
        self.assertEqual([s.id for s in ss], [SID2])
        self.assertTrue(ss[0].live)

    def test_real_process_table_smoke(self):
        ss = harnesses.sessions(self.cfg, since_s=60)  # real ps, no psutil needed
        self.assertIsInstance(ss, list)


class CacheTests(FakeHome):
    def test_cache_hit_grow_and_forget(self):
        idx_path = self.state / "cache" / "harness-index.json"
        self.sessions()
        self.assertTrue(idx_path.exists())
        idx = Index(idx_path)
        self.sessions(index=idx)
        self.assertEqual(idx.stats["full"], 0)
        self.assertGreater(idx.stats["hit"], 3)
        main = self.home / ".claude" / "projects" / "-tmp-demo-alpha" / f"{SID}.jsonl"
        line = {"type": "assistant", "requestId": "req_99", "timestamp": "2026-01-02T11:50:00Z",
                "message": {"id": "msg_99", "model": "claude-test-1", "usage": {"input_tokens": 1000, "output_tokens": 1}}}
        with open(main, "a") as f:
            f.write(json.dumps(line) + "\n")
            f.write('{"type":"assistant","partial')  # incomplete line: read next time
        os.utime(main, (FIXED - 60, FIXED - 60))
        idx = Index(idx_path)
        s = self.by_id(self.sessions(index=idx))[SID]
        idx.save()
        self.assertEqual(idx.stats["grow"], 1)
        self.assertEqual(s.tokens_in, 1016)
        os.unlink(self.home / ".claude" / "projects" / "-tmp-demo-epsilon" / f"{SID2}.jsonl")
        idx = Index(idx_path)
        self.sessions(index=idx)
        self.assertFalse(any(SID2 in k for k in idx.files))

    def test_narrow_window_keeps_cache_of_older_files(self):
        idx = Index(None)
        self.sessions(index=idx)
        n = len(idx.files)
        self.assertEqual(self.sessions(index=idx, since_s=1), [])
        self.assertEqual(len(idx.files), n)

    def test_big_file_reads_head_and_tail(self):
        with mock.patch.object(common, "BIG_FILE_BYTES", 100), mock.patch.object(common, "HEAD_BYTES", 600), \
                mock.patch.object(common, "TAIL_BYTES", 800):
            idx = Index(None)
            s = self.by_id(self.sessions(index=idx))[CID]
        self.assertGreater(idx.stats["partial"], 0)
        self.assertEqual(s.cwd, "/tmp/demo-beta")  # from the head
        self.assertEqual(s.tokens_out, 300)  # cumulative total from the tail


class UsageTests(FakeHome):
    def test_usage_by_day_and_blocks(self):
        u = harnesses.usage(self.cfg, since_s=86400, now=FIXED)
        rows = {(r["harness"], r["model"]): r for r in u["by_day"]}
        cc = rows[("claude-code", "claude-test-1")]
        self.assertEqual((cc["in"], cc["out"], cc["cache_read"], cc["cache_write"]), (115, 270, 3300, 600))
        self.assertEqual(rows[("claude-code", "claude-test-small")]["total"], 10)
        self.assertEqual(u["by_harness"]["codex"]["in"], 1600)
        self.assertAlmostEqual(rows[("pi", "qwen-test")]["cost"], 0.012)
        blocks = u["claude_blocks"]
        self.assertEqual([(b["start"], b["end"]) for b in blocks],
                         [(FIXED - 10 * 3600, FIXED - 5 * 3600), (FIXED - 2 * 3600, FIXED + 3 * 3600)])
        self.assertTrue(blocks[1]["active"])
        self.assertEqual(blocks[1]["in"], 16)

    def test_usage_window(self):
        u = harnesses.usage(self.cfg, since_s=1800, now=FIXED)
        self.assertEqual({r["harness"] for r in u["by_day"]}, {"claude-code"})  # only the 11:xx hour


class DeepScanTests(FakeHome):
    def test_deep_scan_and_extra_roots(self):
        alt = self.tmp / "scan" / "work" / "claude-copy"
        shutil.copytree(self.home / ".claude", alt)
        hidden = self.tmp / "scan" / "node_modules" / "pkg" / "codex-home"
        shutil.copytree(self.home / ".codex", hidden)
        other_codex = self.tmp / "scan" / "work" / "codex2"
        shutil.copytree(self.home / ".codex", other_codex)
        found = harnesses.deep_scan([self.tmp / "scan"])
        got = {(d["harness"], d["root"]) for d in found}
        self.assertEqual(got, {("claude-code", str(alt)), ("codex", str(other_codex))})
        stats = {}
        harnesses.deep_scan([self.tmp / "scan"], max_dirs=2, stats=stats)
        self.assertTrue(stats["truncated"])
        cfg = dict(self.cfg, harnesses={"extra_roots": [str(alt)]})
        self.assertIn(str(alt), [str(r) for r in CLAUDE.roots(cfg)])
        self.assertNotIn(str(other_codex), [str(r) for r in CLAUDE.roots(cfg)])


class CliTests(FakeHome):
    def run_cli(self, *args):
        r = subprocess.run([*CLI, *args], capture_output=True, text=True, encoding="utf-8", env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_parse_duration(self):
        self.assertEqual(parse_duration("2d"), 172800)
        self.assertEqual(parse_duration("90"), 90)
        self.assertEqual(parse_duration("1w"), 604800)
        with self.assertRaises(ValueError):
            parse_duration("soon")

    def test_commands(self):
        for f in self.home.rglob("*"):
            if f.is_file():
                os.utime(f, None)  # recent for the CLI's real clock
        self.assertIn("claude-code", self.run_cli("harnesses"))
        ss = json.loads(self.run_cli("sessions", "--since", "1d", "--json"))
        self.assertIn(SID, {s["id"] for s in ss})
        self.assertIn("Demo: hello endpoint", self.run_cli("sessions", "--since", "1d"))
        self.assertIsInstance(json.loads(self.run_cli("usage", "--since", "1w", "--json"))["by_day"], list)
        self.run_cli("usage", "--since", "1w")
        self.run_cli("limits")
        self.assertIsInstance(json.loads(self.run_cli("harnesses", "--json"))["harnesses"], list)


if __name__ == "__main__":
    unittest.main()
