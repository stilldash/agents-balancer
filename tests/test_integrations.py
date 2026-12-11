import sys
"""Claude Code hook and pi extension, driven end to end through the CLI."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from helpers import ROOT

BIN = str(ROOT / "bin" / "agents-balancer")
# bin/agents-balancer is a POSIX shell script; Windows runs the module (or the installed .exe)
CLI = [BIN] if os.name != "nt" else [sys.executable, "-m", "agents_balancer"]
# the console-script .exe next to this interpreter (venv or not), else whatever is on PATH
WIN_EXE = next((str(x) for x in (Path(sys.executable).parent / "agents-balancer.exe",
                                 Path(sys.executable).parent / "Scripts" / "agents-balancer.exe") if x.exists()),
               shutil.which("agents-balancer") or BIN)


class HookTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(os.environ, AGENTS_BALANCER_HOME=tempfile.mkdtemp(prefix="ns-hook-"))

    def hook(self, agent, payload, timeout=20):
        r = subprocess.run([*CLI, "hook", agent], input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                           env=self.env, timeout=timeout)
        return r

    def status(self):
        return json.loads(subprocess.run([*CLI, "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                                         env=self.env).stdout)

    def test_claude_light_command_passes_silently(self):
        r = self.hook("claude", {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s",
                                 "tool_use_id": "toolu_1", "tool_input": {"command": "ls"}})
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(self.status()["leases"], {})

    def test_claude_heavy_lease_and_release(self):
        pre = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s", "tool_use_id": "toolu_A",
               "tool_input": {"command": "blender -b -P gen.py"}}
        r = self.hook("claude", pre)
        self.assertEqual(r.stdout, "")
        self.assertEqual(len(self.status()["leases"]), 1)
        self.hook("claude", {**pre, "hook_event_name": "PostToolUse"})
        self.assertEqual(self.status()["leases"], {})

    def test_claude_interrupted_call_is_freed_at_the_next_prompt(self):
        pre = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s", "tool_use_id": "toolu_B",
               "tool_input": {"command": "blender -b -P gen.py"}}
        self.hook("claude", pre)
        self.assertEqual(len(self.status()["leases"]), 1)
        # Esc: no PostToolUse; the user's next message ends the old turn
        self.hook("claude", {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": "go on"})
        self.assertEqual(self.status()["leases"], {})

    def turns(self):
        st = Path(self.env["AGENTS_BALANCER_HOME"]) / "state.json"
        return json.loads(st.read_text()).get("turns", {}) if st.exists() else {}

    def test_claude_turn_runs_from_prompt_to_stop(self):
        self.hook("claude", {"hook_event_name": "UserPromptSubmit", "session_id": "t", "prompt": "hi"})
        self.assertIn("cc:t", self.turns())
        self.hook("claude", {"hook_event_name": "Stop", "session_id": "t"})
        self.assertNotIn("cc:t", self.turns())

    def test_claude_second_blender_waits_then_denies(self):
        # Hook processes are short-lived; the lease owner is the long-lived agent (here: this test).
        cfg = Path(self.env["AGENTS_BALANCER_HOME"]) / "config.toml"
        cfg.write_text("[general]\nhook_wait_seconds = 2\n")
        self.env["AGENTS_BALANCER_CONFIG"] = str(cfg)
        holder = subprocess.Popen([*CLI, "acquire", "-d", "blender=1", "--owner-pid", str(os.getpid()), "-q"],
                                  env=self.env, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.assertTrue(json.loads(holder.communicate(timeout=10)[0])["granted"])
        t = time.time()
        r = self.hook("claude", {"hook_event_name": "PreToolUse", "tool_name": "mcp__blender__execute_blender_code",
                                 "session_id": "s2", "tool_use_id": "toolu_B", "tool_input": {}})
        self.assertGreaterEqual(time.time() - t, 1.5)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("blender", out["permissionDecisionReason"])

    def heavy_cycle(self, agent, pre, post, expect_allow=""):
        r = self.hook(agent, pre)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, expect_allow), r.stderr)
        leases = self.status()["leases"]
        self.assertEqual(len(leases), 1, leases)
        self.hook(agent, post)
        self.assertEqual(self.status()["leases"], {})

    def test_codex_heavy_lease_and_release(self):
        pre = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "c1", "tool_use_id": "call_9",
               "tool_input": {"command": "cargo build --release"}, "cwd": "/tmp/shop"}
        self.heavy_cycle("codex", pre, {**pre, "hook_event_name": "PostToolUse"})

    def test_gemini_heavy_lease_and_release_without_tool_id(self):
        pre = {"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "session_id": "g1",
               "tool_input": {"command": "npm test"}, "cwd": "/tmp/web"}
        self.heavy_cycle("gemini", pre, {**pre, "hook_event_name": "AfterTool", "tool_response": {}})

    def test_antigravity_heavy_lease_and_turn_lifecycle(self):
        self.hook("antigravity", {"hookEventName": "PreInvocation", "conversationId": "ag1", "invocationNum": 0})
        self.assertIn("ag:ag1", self.turns())
        pre = {"hookEventName": "PreToolUse", "conversationId": "ag1", "cwd": "/tmp/web",
               "toolCall": {"id": "toolu_ag1", "name": "run_command", "args": {"CommandLine": "npm test"}}}
        self.heavy_cycle("antigravity", pre, {**pre, "hookEventName": "PostToolUse"})
        # Follow-up PreInvocation (invocationNum > 0) does not clear the active turn
        self.hook("antigravity", {"hookEventName": "PreInvocation", "conversationId": "ag1", "invocationNum": 1})
        self.assertIn("ag:ag1", self.turns())
        self.hook("antigravity", {"hookEventName": "Stop", "conversationId": "ag1"})
        self.assertNotIn("ag:ag1", self.turns())

    def test_antigravity_canceled_call_freed_on_next_invocation(self):
        self.hook("antigravity", {"hookEventName": "PreInvocation", "conversationId": "ag_cancel", "invocationNum": 0})
        pre = {"hookEventName": "PreToolUse", "conversationId": "ag_cancel", "cwd": "/tmp/app",
               "toolCall": {"id": "toolu_ag_c", "name": "run_command", "args": {"CommandLine": "cargo build"}}}
        self.hook("antigravity", pre)
        self.assertEqual(len(self.status()["leases"]), 1)
        # Canceled / restarted before PostToolUse: next PreInvocation frees stale lease while keeping turn
        self.hook("antigravity", {"hookEventName": "PreInvocation", "conversationId": "ag_cancel", "invocationNum": 1})
        self.assertEqual(self.status()["leases"], {})
        self.assertIn("ag:ag_cancel", self.turns())

    def test_antigravity_duplicate_pre_tool_use_is_idempotent(self):
        pre = {"hookEventName": "PreToolUse", "conversationId": "ag_dup", "cwd": "/tmp/app",
               "toolCall": {"id": "toolu_dup1", "name": "run_command", "args": {"CommandLine": "cargo build"}}}
        r1 = self.hook("antigravity", pre)
        r2 = self.hook("antigravity", pre)
        self.assertEqual((r1.returncode, r1.stdout), (0, ""))
        self.assertEqual((r2.returncode, r2.stdout), (0, ""))
        st = self.status()
        self.assertEqual(len(st["leases"]), 1)
        self.assertEqual(st["waiters"], {})
        self.hook("antigravity", {**pre, "hookEventName": "PostToolUse"})
        self.assertEqual(self.status()["leases"], {})

    def test_antigravity_mcp_blender_lease(self):
        pre = {
            "hookEventName": "PreToolUse",
            "conversationId": "ag2",
            "workspacePaths": ["/tmp/scene"],
            "toolCall": {
                "id": "toolu_mcp_1",
                "name": "call_mcp_tool",
                "args": {"ServerName": "migrated-settings_blender", "ToolName": "execute_blender_code"},
            },
        }
        self.heavy_cycle("antigravity", pre, {**pre, "hookEventName": "PostToolUse"})

    def test_antigravity_hooks_install_roundtrip(self):
        from unittest import mock
        from agents_balancer import integrations_agents, service
        home = Path(self.env["AGENTS_BALANCER_HOME"])
        hooks_path = home / "hooks.json"
        original = {
            "user-lint": {
                "enabled": True,
                "PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "./lint.sh", "timeout": 10}]}],
            }
        }
        hooks_path.write_text(json.dumps(original), encoding="utf-8")
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_HOOKS": str(hooks_path)}):
            self.assertFalse(integrations_agents.installed("antigravity"))
            self.assertFalse(service.integration_status()["antigravity"])
            changed = integrations_agents.apply("antigravity", "install", "/opt/ab/agents-balancer hook antigravity", log=lambda *_: None)
            self.assertTrue(changed)
            self.assertTrue(integrations_agents.installed("antigravity"))
            self.assertTrue(service.integration_status()["antigravity"])
            data = json.loads(hooks_path.read_text(encoding="utf-8"))
            self.assertEqual(data["user-lint"], original["user-lint"])
            ab = data["agents-balancer"]
            self.assertEqual(ab["PreToolUse"][0]["matcher"], "run_command|call_mcp_tool|mcp__blender__.*")
            self.assertEqual(ab["PreToolUse"][0]["hooks"][0]["timeout"], integrations_agents.WAIT_S)
            self.assertEqual(ab["PreInvocation"][0]["command"], "/opt/ab/agents-balancer hook antigravity")
            self.assertEqual(ab["Stop"][0]["command"], "/opt/ab/agents-balancer hook antigravity")
            integrations_agents.apply("antigravity", "uninstall", log=lambda *_: None)
            self.assertFalse(integrations_agents.installed("antigravity"))
            self.assertFalse(service.integration_status()["antigravity"])
            self.assertEqual(json.loads(hooks_path.read_text(encoding="utf-8")), original)

    def test_kimi_qwen_zai_hooks_and_installers(self):
        import tomllib
        from unittest import mock
        from agents_balancer import integrations_agents, service
        # CLI hooks: Kimi returns exit 2 + stderr on deny; Qwen/ZCode share heavy cycle
        for agent, tool in (("qwen", "execute_command"), ("zai", "Bash")):
            pre = {"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": f"{agent}1",
                   "tool_use_id": f"call_{agent}", "tool_input": {"command": "cargo build"}, "cwd": "/tmp/p"}
            self.heavy_cycle(agent, pre, {**pre, "hook_event_name": "PostToolUse"})

        cfg_path = Path(self.env["AGENTS_BALANCER_HOME"]) / "config.toml"
        cfg_path.write_text("[general]\nhook_wait_seconds = 1\n", encoding="utf-8")
        env2 = dict(self.env, AGENTS_BALANCER_CONFIG=str(cfg_path))
        holder = subprocess.Popen([*CLI, "acquire", "-d", "blender=1", "--owner-pid", str(os.getpid()), "-q"],
                                  env=env2, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.assertTrue(json.loads(holder.communicate(timeout=10)[0])["granted"])
        r = subprocess.run(
            [*CLI, "hook", "kimi"],
            input=json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "km1",
                              "tool_use_id": "call_km", "tool_input": {"command": "blender -b"}}),
            capture_output=True, text=True, encoding="utf-8", env=env2, timeout=20,
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("blender", r.stderr)
        subprocess.run([*CLI, "release", "--session", "default"], env=env2, capture_output=True)

        # Install/uninstall roundtrip for Kimi (TOML), Qwen (JSON), ZCode (nested JSON)
        home = Path(self.env["AGENTS_BALANCER_HOME"])
        kimi_cfg = home / "kimi-config.toml"
        kimi_orig = 'model = "kimi-k2"\n\n[[hooks]]\nevent = "Notification"\ncommand = "echo user"\n'
        kimi_cfg.write_text(kimi_orig, encoding="utf-8")
        qwen_cfg = home / "qwen-settings.json"
        qwen_cfg.write_text('{"vimMode": true}', encoding="utf-8")
        zcode_cfg = home / "zcode-config.json"
        zcode_cfg.write_text('{"theme": "dark"}', encoding="utf-8")
        with mock.patch.dict(os.environ, {"KIMI_CONFIG": str(kimi_cfg), "QWEN_SETTINGS": str(qwen_cfg),
                                          "ZCODE_CONFIG": str(zcode_cfg)}):
            for a in ("kimi", "qwen", "zai"):
                self.assertFalse(integrations_agents.installed(a))
                self.assertTrue(integrations_agents.apply(a, "install", f"/opt/ab/agents-balancer hook {a}", log=lambda *_: None))
                self.assertTrue(integrations_agents.installed(a))
                self.assertTrue(service.integration_status()[a])
            kd = tomllib.loads(kimi_cfg.read_text(encoding="utf-8"))
            self.assertEqual(kd["model"], "kimi-k2")
            self.assertEqual(kd["hooks"][0]["command"], "echo user")
            self.assertTrue(any(h["event"] == "PreToolUse" for h in kd["hooks"]))
            zd = json.loads(zcode_cfg.read_text(encoding="utf-8"))
            self.assertTrue(zd["hooks"]["enabled"])
            self.assertIn("PreToolUse", zd["hooks"]["events"])
            for a in ("kimi", "qwen", "zai"):
                integrations_agents.apply(a, "uninstall", log=lambda *_: None)
                self.assertFalse(integrations_agents.installed(a))
            self.assertEqual(tomllib.loads(kimi_cfg.read_text(encoding="utf-8")), tomllib.loads(kimi_orig))
            self.assertEqual(json.loads(qwen_cfg.read_text(encoding="utf-8")), {"vimMode": True})
            self.assertEqual(json.loads(zcode_cfg.read_text(encoding="utf-8")), {"theme": "dark"})

    def test_cursor_allows_light_and_pairs_heavy_by_command(self):
        r = self.hook("cursor", {"hook_event_name": "beforeShellExecution", "command": "ls", "cwd": "/tmp",
                                 "conversation_id": "k"})
        self.assertEqual(json.loads(r.stdout), {"permission": "allow"})
        pre = {"hook_event_name": "beforeShellExecution", "command": "cargo test", "cwd": "/tmp/x",
               "conversation_id": "k", "generation_id": "g"}
        self.heavy_cycle("cursor", pre, {**pre, "hook_event_name": "afterShellExecution", "output": "", "duration": 5},
                         expect_allow=json.dumps({"permission": "allow"}))

    def test_opencode_protocol(self):
        r = self.hook("opencode", {"event": "tool_call", "tool": "bash", "command": "cargo check", "id": "c1",
                                   "session": "ses_1", "pid": os.getpid(), "cwd": "/tmp/p"})
        self.assertEqual(json.loads(r.stdout)["granted"], True)
        self.assertEqual(len(self.status()["leases"]), 1)
        self.hook("opencode", {"event": "tool_end", "id": "c1", "session": "ses_1"})
        self.assertEqual(self.status()["leases"], {})

    def test_pi_protocol(self):
        r = self.hook("pi", {"event": "tool_call", "tool": "bash", "command": "make -j8", "id": "c1",
                             "session": "x", "pid": os.getpid()})
        self.assertEqual(json.loads(r.stdout), {"heavy": True, "granted": True, "reason": None})
        self.assertEqual(len(self.status()["leases"]), 1)
        self.hook("pi", {"event": "tool_end", "id": "c1", "session": "x"})
        self.assertEqual(self.status()["leases"], {})
        r = self.hook("pi", {"event": "tool_call", "tool": "bash", "command": "echo hi", "id": "c2",
                             "session": "x", "pid": os.getpid()})
        self.assertFalse(json.loads(r.stdout)["heavy"])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PiExtensionTests(unittest.TestCase):
    """Loads src/agents_balancer/assets/pi/agents-balancer.ts in node (type stripping) with a fake pi API."""

    def test_extension_blocks_and_releases(self):
        home = tempfile.mkdtemp(prefix="ns-pi-")
        harness = Path(home) / "harness.mjs"
        harness.write_text(f"""
import ext from {json.dumps((ROOT / 'src' / 'agents_balancer' / 'assets' / 'pi' / 'agents-balancer.ts').as_uri())};
const h = {{}};
ext({{ on: (n, f) => {{ h[n] = f; }} }});
const status = [];
const ctx = {{ ui: {{ setStatus: (k, v) => status.push(v) }} }};
const light = await h.tool_call({{ toolName: 'bash', toolCallId: 'l1', input: {{ command: 'ls' }} }}, ctx);
const heavy = await h.tool_call({{ toolName: 'bash', toolCallId: 'h1', input: {{ command: 'blender -b -P x.py' }} }}, ctx);
const skipped = await h.tool_call({{ toolName: 'read', toolCallId: 'r1', input: {{ path: 'blender' }} }}, ctx);
const t = Date.now();
const second = await h.tool_call({{ toolName: 'mcp__blender__look', toolCallId: 'h2', input: {{}} }}, ctx);
const waited = Date.now() - t;
await h.tool_execution_end({{ toolCallId: 'h1' }});
const third = await h.tool_call({{ toolName: 'bash', toolCallId: 'h3', input: {{ command: 'blender -b' }} }}, ctx);
await h.tool_execution_end({{ toolCallId: 'h3' }});
console.log(JSON.stringify({{ light, heavy, skipped, second, waited, third, status }}));
""")
        Path(home, "config.toml").write_text("[general]\nhook_wait_seconds = 2\n")
        env = dict(os.environ, AGENTS_BALANCER_HOME=home, AGENTS_BALANCER_BIN=BIN if os.name != "nt" else WIN_EXE,
                   AGENTS_BALANCER_CONFIG=str(Path(home, "config.toml")))
        r = subprocess.run(["node", str(harness)], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertIsNone(out.get("light"))
        self.assertIsNone(out.get("heavy"))
        self.assertIsNone(out.get("skipped"))
        self.assertIn("second", out, f"heavy call was not blocked: {out}\n{r.stderr}")
        self.assertTrue(out["second"]["block"])
        self.assertIn("blender", out["second"]["reason"])
        self.assertGreaterEqual(out["waited"], 1500)
        self.assertIsNone(out.get("third"))
        self.assertTrue(any(s and "waiting" in s for s in out["status"]))


if __name__ == "__main__":
    unittest.main()
