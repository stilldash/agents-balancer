"""Harness adapters, live-process mapping and the parse cache.

All data comes from synthetic fake home dirs in tests/fixtures/harnesses (copied to a temp dir).
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import ROOT

from agents_balancer import config as cfgmod
from agents_balancer import harnesses
from agents_balancer.harnesses import common, live
from agents_balancer.harnesses.aider import ADAPTER as AIDER
from agents_balancer.harnesses.antigravity import ADAPTER as ANTIGRAVITY
from agents_balancer.harnesses.claude_code import ADAPTER as CLAUDE
from agents_balancer.harnesses.cli import parse_duration
from agents_balancer.harnesses.common import Ctx, Index
from agents_balancer.harnesses.cursor import ADAPTER as CURSOR
from agents_balancer.harnesses.kimi import ADAPTER as KIMI
from agents_balancer.harnesses.qwen import ADAPTER as QWEN
from agents_balancer.harnesses.zai import ADAPTER as ZAI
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
               if k not in ("CODEX_HOME", "PI_CODING_AGENT_DIR", "CLAUDE_CONFIG_DIR", "XDG_DATA_HOME",
                            "ANTIGRAVITY_HOME", "HERMES_HOME", "KIMI_CODE_HOME", "QWEN_HOME", "ZCODE_HOME")}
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
        self.assertAlmostEqual(s.started, FIXED - 2 * 3600, delta=1)
        self.assertTrue(s.path.endswith(f"{SID}.jsonl"))
        self.assertFalse(s.live)

    def test_claude_first_prompt_title_skips_injected_text(self):
        s = self.by_id(self.sessions())[SID2]
        self.assertEqual(s.title, "Fix the flaky test")

    def test_codex_session(self):
        s = self.by_id(self.sessions())[CID]
        self.assertEqual((s.harness, s.cwd, s.model), ("codex", "/tmp/demo-beta", "gpt-test-codex"))
        self.assertEqual(s.title, "Parser refactor")  # from session_index.jsonl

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

    def test_pi_agent_dir_env(self):
        alt = self.tmp / "pi-agent"
        shutil.move(str(self.home / ".pi" / "agent"), alt)
        with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(alt)}):
            self.assertIn(PID, self.by_id(self.sessions()))

    def test_experimental_opencode_and_gemini(self):
        ss = self.by_id(harnesses.sessions(self.cfg, since_s=86400, procs={}, cwd_fn=lambda p: None, now=FIXED))
        oc = ss["ses_demo1"]
        self.assertEqual((oc.harness, oc.title, oc.cwd, oc.model), ("opencode", "Opencode demo", "/tmp/demo-delta", "oc-model"))
        g = ss["gem-demo-1"]
        self.assertEqual((g.harness, g.title, g.model), ("gemini", "List the files", "gemini-test"))
        self.assertIsNone(g.cwd)  # project hash unknown without a hint
        ctx = Ctx(self.cfg, Index(None), 0, FIXED, hint_dirs={"/tmp/demo-zeta"})
        from agents_balancer.harnesses.gemini import ADAPTER as GEMINI
        self.assertEqual(GEMINI.scan(ctx)[0].cwd, "/tmp/demo-zeta")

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
        s, = CURSOR.scan(ctx)
        self.assertEqual((s.id, s.title, s.cwd), ("chat-1", "Cursor demo chat", "/tmp/demo-eta"))

    def test_antigravity_session(self):
        ag_root = self.home / ".gemini" / "antigravity"
        logs_dir = ag_root / "brain" / "agy-demo-1" / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        tfile = logs_dir / "transcript.jsonl"
        tfile.write_text(
            json.dumps({
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>\nMigrate Claude setup\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>",
                "created_at": "2026-01-02T10:00:00Z",
            }) + "\n"
            + json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "content": "Working on it."}) + "\n",
            encoding="utf-8",
        )
        os.utime(tfile, (FIXED - 600, FIXED - 600))
        # Second session whose title & cwd come from conversation_summaries.db
        logs2 = ag_root / "brain" / "agy-demo-2" / ".system_generated" / "logs"
        logs2.mkdir(parents=True)
        tfile2 = logs2 / "transcript.jsonl"
        tfile2.write_text(
            json.dumps({"type": "USER_INPUT", "content": "<SYSTEM>ignored</SYSTEM>", "created_at": "2026-01-02T11:00:00Z"}) + "\n",
            encoding="utf-8",
        )
        os.utime(tfile2, (FIXED - 300, FIXED - 300))
        con = sqlite3.connect(ag_root / "conversation_summaries.db")
        con.execute(
            "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, "
            "workspace_uris TEXT, status TEXT, not_fully_idle INTEGER, last_modified_time TEXT)"
        )
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
            ("agy-demo-2", "DB Session Title", json.dumps(["file:///tmp/demo-ag"]), "CASCADE_RUN_STATUS_IDLE", 0,
             "2026-01-02T11:55:00Z"),
        )
        con.commit()
        con.close()
        ctx = Ctx(self.cfg, Index(None), FIXED - 86400, FIXED)
        by = self.by_id(ANTIGRAVITY.scan(ctx))
        s1, s2 = by["agy-demo-1"], by["agy-demo-2"]
        self.assertEqual((s1.harness, s1.id, s1.title, s1.model),
                         ("antigravity", "agy-demo-1", "Migrate Claude setup", "gemini-4-neon-high"))
        self.assertAlmostEqual(s1.started, FIXED - 2 * 3600, delta=1)
        self.assertEqual((s2.title, s2.cwd, s2.project), ("DB Session Title", "/tmp/demo-ag", "demo-ag"))
        ss = self.by_id(self.sessions())
        self.assertIn("agy-demo-1", ss)
        self.assertIn("agy-demo-2", ss)

    def test_kimi_qwen_and_zai_sessions(self):
        import hashlib
        # Kimi: legacy ~/.kimi/sessions/<md5>/<uuid>/context.jsonl + kimi.json + modern ~/.kimi-code/
        proj_k = "/tmp/kimi-proj"
        h_k = hashlib.md5(proj_k.encode()).hexdigest()
        k_leg = self.home / ".kimi" / "sessions" / h_k / "km-leg-1"
        k_leg.mkdir(parents=True)
        (self.home / ".kimi" / "kimi.json").write_text(json.dumps({"work_dirs": [{"path": proj_k}]}), encoding="utf-8")
        kf1 = k_leg / "context.jsonl"
        kf1.write_text(
            json.dumps({"role": "user", "content": "Fix legacy Kimi", "timestamp": "2026-01-02T10:00:00Z"}) + "\n",
            encoding="utf-8",
        )
        os.utime(kf1, (FIXED - 500, FIXED - 500))
        k_mod = self.home / ".kimi-code" / "sessions" / "wd_app_123" / "session_km-mod-2" / "agents" / "main"
        k_mod.mkdir(parents=True)
        (k_mod.parents[1] / "state.json").write_text(
            json.dumps({"title": "Modern Kimi", "cwd": "/tmp/kimi-mod", "model": "kimi-k2"}),
            encoding="utf-8",
        )
        kf2 = k_mod / "wire.jsonl"
        kf2.write_text(json.dumps({"type": "user", "content": "hi", "created_at": "2026-01-02T11:00:00Z"}) + "\n", encoding="utf-8")
        os.utime(kf2, (FIXED - 400, FIXED - 400))

        # Qwen: ~/.qwen/tmp/<sha256>/chats/session-*.json
        proj_q = "/tmp/qwen-proj"
        qh = hashlib.sha256(proj_q.encode()).hexdigest()
        qdir = self.home / ".qwen" / "tmp" / qh / "chats"
        qdir.mkdir(parents=True)
        qf = qdir / "session-qw1.json"
        qf.write_text(json.dumps({
            "sessionId": "qw-1",
            "startTime": "2026-01-02T10:30:00Z",
            "lastUpdated": "2026-01-02T11:30:00Z",
            "messages": [{"type": "user", "content": "Refactor Qwen"}, {"type": "qwen", "model": "qwen3-coder"}],
        }), encoding="utf-8")
        os.utime(qf, (FIXED - 300, FIXED - 300))

        # Z.ai / ZCode: ~/.zcode/cli/rollout/*.jsonl + db.sqlite
        zdir = self.home / ".zcode" / "cli" / "rollout"
        zdir.mkdir(parents=True)
        (self.home / ".zcode" / "cli" / "db").mkdir(parents=True)
        zf = zdir / "model-io-sess_za1.jsonl"
        zf.write_text(
            json.dumps({"role": "user", "content": "Ship GLM build", "cwd": "/tmp/glm-proj", "timestamp": "2026-01-02T11:00:00Z"}) + "\n",
            encoding="utf-8",
        )
        os.utime(zf, (FIXED - 200, FIXED - 200))
        zcon = sqlite3.connect(self.home / ".zcode" / "cli" / "db" / "db.sqlite")
        zcon.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, cwd TEXT, model TEXT, updated_at TEXT)")
        zcon.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)", ("za1", "GLM DB Title", "/tmp/glm-proj", "glm-5", "2026-01-02T11:50:00Z"))
        zcon.commit()
        zcon.close()

        ctx = Ctx(self.cfg, Index(None), FIXED - 86400, FIXED, hint_dirs={proj_q})
        by_k = self.by_id(KIMI.scan(ctx))
        self.assertEqual((by_k["km-leg-1"].cwd, by_k["km-leg-1"].title), (proj_k, "Fix legacy Kimi"))
        self.assertEqual((by_k["km-mod-2"].cwd, by_k["km-mod-2"].title, by_k["km-mod-2"].model),
                         ("/tmp/kimi-mod", "Modern Kimi", "kimi-k2"))
        q_s, = QWEN.scan(ctx)
        self.assertEqual((q_s.harness, q_s.id, q_s.cwd, q_s.title, q_s.model),
                         ("qwen", "qw-1", proj_q, "Refactor Qwen", "qwen3-coder"))
        z_s, = ZAI.scan(ctx)
        self.assertEqual((z_s.harness, z_s.id, z_s.cwd, z_s.title, z_s.model),
                         ("zai", "za1", "/tmp/glm-proj", "GLM DB Title", "glm-5"))

    def test_experimental_aider_only_in_known_dirs(self):
        proj = self.tmp / "aider-proj"
        proj.mkdir()
        (proj / ".aider.chat.history.md").write_text(
            "\n# aider chat started at 2026-01-01 09:00:00\n\n#### old question\n\n"
            "# aider chat started at 2026-01-02 09:00:00\n\n#### add a docstring to main\n\n"
            "> Tokens: 2.5k sent, 1k cache hit, 120 received. Cost: $0.01 message, $0.01 session.\n")
        self.assertEqual(AIDER.scan(Ctx(self.cfg, Index(None), 0, FIXED)), [])
        s, = AIDER.scan(Ctx(self.cfg, Index(None), 0, FIXED, hint_dirs={str(proj)}))
        self.assertEqual(s.title, "add a docstring to main")

    def test_broken_and_unknown_files_never_crash(self):
        d = self.home / ".claude" / "projects" / "-tmp-junk"
        d.mkdir()
        (d / "junk.jsonl").write_bytes(b"\x00\xff garbage\n{\"type\":\"assistant\",\"usage\"\n[1,2]\n")
        (self.home / ".gemini" / "tmp" / "x" / "chats").mkdir(parents=True)
        (self.home / ".gemini" / "tmp" / "x" / "chats" / "session-bad.json").write_text("[]")
        ss = self.by_id(self.sessions())
        self.assertIn("junk", ss)
        self.assertIsNone(ss["junk"].model)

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

    def test_antigravity_live_hub_and_never_touch(self):
        ag_root = self.home / ".gemini" / "antigravity"
        for cid, mtime in (("agy-1", FIXED - 100), ("agy-2", FIXED - 300)):
            d = ag_root / "brain" / cid / ".system_generated" / "logs"
            d.mkdir(parents=True)
            f = d / "transcript.jsonl"
            f.write_text(json.dumps({"type": "USER_INPUT", "content": f"Task {cid}", "created_at": "2026-01-02T11:50:00Z"}) + "\n")
            os.utime(f, (mtime, mtime))
        procs = table(
            proc(910001, 1, "/Applications/Antigravity.app/Contents/MacOS/Antigravity", rss=200, cpu=2, age=3600),
            proc(910002, 910001, "/Applications/Antigravity.app/Contents/Frameworks/Antigravity Helper --type=renderer", rss=400, cpu=5),
            proc(910003, 910001, "/Applications/Antigravity.app/Contents/Resources/bin/language_server --standalone", rss=250, cpu=1),
            proc(910004, 910003, "/opt/fake/blender -b scene.blend", rss=1800, cpu=80),
        )
        with mock.patch.object(live, "_mem", lambda p: float(p.rss_mb)):
            ss = self.sessions(procs=procs, cwd={910001: "/"})
        by = self.by_id(ss)
        self.assertNotIn("pid-910001", by)
        self.assertTrue(by["agy-1"].live)
        self.assertTrue(by["agy-2"].live)
        self.assertEqual(by["agy-1"].heavy, ["/opt/fake/blender -b scene.blend"])
        self.assertEqual(by["agy-1"].mem_mb, 200 + 400 + 250 + 1800)
        self.assertEqual((by["agy-2"].mem_mb, by["agy-2"].cpu_pct), (0.0, 0.0))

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
                "message": {"id": "msg_99", "model": "claude-test-2", "usage": {"input_tokens": 1000, "output_tokens": 1}}}
        with open(main, "a") as f:
            f.write(json.dumps(line) + "\n")
            f.write('{"type":"assistant","partial')  # incomplete line: read next time
        os.utime(main, (FIXED - 60, FIXED - 60))
        idx = Index(idx_path)
        s = self.by_id(self.sessions(index=idx))[SID]
        idx.save()
        self.assertEqual(idx.stats["grow"], 1)
        self.assertEqual(s.model, "claude-test-2")  # read from the appended line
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
        self.assertEqual(idx.files[s.path]["st"]["last"], common.parse_ts("2026-01-02T10:15:00Z"))  # from the tail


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
        self.assertIsInstance(json.loads(self.run_cli("harnesses", "--json"))["harnesses"], list)



if __name__ == "__main__":
    unittest.main()
