"""agents-balancer command line."""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time

from . import config as cfgmod
from . import __version__, learn, metrics, priorities
from .slots import Queue, classify
from .watchdog import Watchdog


def parse_demand(items: list[str]) -> dict:
    d: dict[str, float] = {}
    for it in items or []:
        for part in it.split(","):
            if not part:
                continue
            k, _, v = part.partition("=")
            d[k.strip()] = float(v) if v else 1.0
    return d


def eprint(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------- run: wrap a command in a lease ----------------
def cmd_run(args, cfg) -> int:
    cmd = args.command
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        eprint("agents-balancer run: no command")
        return 2
    demand = parse_demand(args.demand)
    q = Queue(cfg)
    learned = None
    if not demand:
        rule = classify(cfg, "Bash", " ".join(cmd))
        if rule:
            demand, learned = learn.demand_for(cfg, q.home, rule, " ".join(cmd), os.getcwd())
        else:
            demand = {"cpu_heavy": 1}
    session = args.session or os.environ.get("AGENTS_BALANCER_SESSION", "")
    level = args.priority or priorities.level_for(cfg, harness="cli", session=session or None, cwd=os.getcwd(),
                                                  command=" ".join(cmd))
    lid = q.acquire(demand, os.getpid(), label=args.label or " ".join(cmd)[:80], session=session,
                    timeout=args.timeout, priority=level, project=os.path.basename(os.getcwd()), cwd=os.getcwd(),
                    learn=learned, on_wait=(None if args.quiet else
                                                   lambda r: eprint(f"agents-balancer: waiting (#{r['position']}): {r['reason']}")))
    if lid is None:
        eprint("agents-balancer: timed out waiting for a slot")
        return 75
    child = None

    def fwd(sig, _):
        if child:
            child.send_signal(sig)
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):  # SIGHUP is POSIX-only, SIGBREAK Windows-only
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), fwd)
    try:
        child = subprocess.Popen(cmd)
        while True:
            try:
                rc = child.wait(timeout=2 if learned else None)
                return 128 - rc if rc < 0 else rc  # killed by a signal: report it like a shell
            except subprocess.TimeoutExpired:
                q.gc()  # samples the child's memory for the learned demand
            except InterruptedError:
                continue
    finally:
        q.release(lid)


# ---------------- acquire / release (for integrations) ----------------
def cmd_acquire(args, cfg) -> int:
    q = Queue(cfg)
    demand = parse_demand(args.demand)
    owner = args.owner_pid or metrics.real_parent()
    lid = q.acquire(demand, owner, label=args.label or "", session=args.session or "", track=args.track or "",
                    timeout=args.timeout, lease_id=args.id, priority=args.priority or "normal",
                    on_wait=None if args.quiet else lambda r: eprint(f"agents-balancer: waiting: {r['reason']}"))
    if lid is None:
        print(json.dumps({"granted": False}))
        return 75
    print(json.dumps({"granted": True, "lease": lid}))
    return 0


def cmd_release(args, cfg) -> int:
    q = Queue(cfg)
    if args.session:
        q.release_session(args.session)
        return 0
    ok = q.release(args.lease, soft=args.soft)
    return 0 if ok else 1


def cmd_classify(args, cfg) -> int:
    rule = classify(cfg, args.tool, args.text or "")
    if rule is None:
        print(json.dumps(None))
        return 0
    demand, info = learn.demand_for(cfg, cfgmod.home(), rule, args.text or "", os.getcwd(), args.tool)
    print(json.dumps({"rule": rule["name"], "demand": demand, "rule_demand": rule["demand"],
                      "track": rule.get("process", ""), "key": (info or {}).get("key"),
                      "learned": bool((info or {}).get("learned"))}))
    return 0


# ---------------- agent hooks ----------------
def _pre_tool(cfg, q, tool: str, command: str, lid: str, session: str, agent: int, wait: float,
              harness: str = "", cwd: str | None = None):
    """Shared by both agents. Returns (rule, granted)."""
    rule = classify(cfg, tool, command)
    if rule is None:
        return None, True
    sid = session.split(":", 1)[-1]
    level = priorities.level_for(cfg, harness=harness, session=sid, cwd=cwd, command=command, lease=lid)
    demand, learned = learn.demand_for(cfg, q.home, rule, command, cwd or "", tool)
    got = q.acquire(demand, agent, label=f"{rule['name']}: {command or tool}"[:100],
                    session=session, track=rule.get("process", ""), timeout=wait, lease_id=lid, priority=level,
                    project=os.path.basename((cwd or "").rstrip("/\\")), cwd=cwd or "", learn=learned,
                    on_wait=lambda r: eprint(f"agents-balancer: waiting (#{r['position']}): {r['reason']}"))
    return rule, got is not None


def deny_text(rule: dict, wait: float) -> str:
    return (f"agents-balancer: no free '{rule['name']}' slot after {int(wait // 60)} min "
            "(other agents are using the machine). Retry the same command later.")


# Shell tool names across agents; all of them are classified as "Bash".
SHELL_TOOLS = {"bash", "shell", "exec_command", "unified_exec", "local_shell", "shell_command",
               "run_shell_command", "run_command", "execute_command"}
# Agents whose hooks speak JSON on stdin: (hook event names) -> what we do. Claude Code and Codex share
# one format; Gemini CLI names its events differently; Cursor gets a bare shell command.
HOOKS = {
    "claude": {"harness": "claude-code", "prefix": "cc", "pre": {"PreToolUse"},
               # An interrupted tool call (Esc) sends no PostToolUse; the end of the turn, or the next prompt,
               # means nothing of this session runs in the foreground any more.
               "post": {"PostToolUse", "PostToolUseFailure"}, "end": {"SessionEnd", "Stop", "UserPromptSubmit"}},
    "codex": {"harness": "codex", "prefix": "cx", "pre": {"PreToolUse"},
              "post": {"PostToolUse", "PostToolUseFailure"}, "end": {"SessionEnd"}},
    "antigravity": {"harness": "antigravity", "prefix": "ag", "pre": {"PreToolUse"},
                    "post": {"PostToolUse"}, "end": {"Stop", "PreInvocation"}},
    "gemini": {"harness": "gemini", "prefix": "gm", "pre": {"BeforeTool"}, "post": {"AfterTool"},
               "end": {"SessionEnd"}},
    "cursor": {"harness": "cursor", "prefix": "cu", "pre": {"beforeShellExecution"},
               "post": {"afterShellExecution"}, "end": {"sessionEnd"}},
    "kimi": {"harness": "kimi", "prefix": "km", "pre": {"PreToolUse"},
             "post": {"PostToolUse"}, "end": {"SessionEnd", "Stop", "UserPromptSubmit"}},
    "qwen": {"harness": "qwen", "prefix": "qw", "pre": {"PreToolUse", "BeforeTool"},
             "post": {"PostToolUse", "AfterTool"}, "end": {"SessionEnd", "Stop"}},
    "zai": {"harness": "zai", "prefix": "za", "pre": {"PreToolUse"},
            "post": {"PostToolUse"}, "end": {"SessionEnd", "Stop"}},
}


def _tool_name(name: str) -> str:
    return "Bash" if (name or "").lower() in SHELL_TOOLS else (name or "")


def _short_hash(*parts) -> str:
    import hashlib
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _deny(agent: str, reason: str) -> dict:
    if agent in ("gemini", "antigravity"):
        return {"decision": "deny", "reason": reason}
    if agent == "cursor":
        return {"permission": "deny", "user_message": reason, "agent_message": reason}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def _plugin_hook(cfg, q, ev: dict, harness: str, prefix: str, wait: float) -> int:
    """pi, OpenCode and Hermes plugins: {"event": "turn_start"|"tool_call"|"tool_end"|"session_end",
    "tool", "command", "id", "session", "pid", "cwd"}."""
    lid, session = f"{prefix}-" + str(ev.get("id", ""))[-24:], f"{prefix}:" + str(ev.get("session", ""))
    pid = int(ev.get("pid") or metrics.real_parent())
    e = ev.get("event")
    if e == "turn_start":
        q.turn(session, True, pid)
    elif e == "tool_call":
        rule, ok = _pre_tool(cfg, q, _tool_name(ev.get("tool", "")), ev.get("command", ""), lid, session,
                             pid, wait, harness=harness, cwd=ev.get("cwd"))
        if harness == "hermes":
            q.turn(session, True, pid)
        print(json.dumps({"heavy": rule is not None, "granted": ok,
                          "reason": None if ok else deny_text(rule, wait)}))
    elif e == "tool_end":
        q.release(lid, soft=True)
        if harness == "hermes":
            q.turn(session, True)
    elif e == "session_end":
        q.release_session(session)
        q.turn(session, False)
    return 0


def cmd_hook(args, cfg) -> int:
    try:
        ev = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    if not isinstance(ev, dict):
        return 0
    q = Queue(cfg)
    wait = float(cfg["general"].get("hook_wait_seconds", 3300))
    if args.agent == "hermes":
        # Keep queue waits below the native plugin callback deadline.
        return _plugin_hook(cfg, q, ev, "hermes", "hm", min(wait, 20))
    if args.agent == "pi":
        return _plugin_hook(cfg, q, ev, "pi", "pi", wait)
    if args.agent == "opencode":
        return _plugin_hook(cfg, q, ev, "opencode", "oc", wait)
    spec = HOOKS[args.agent]
    name = ev.get("hook_event_name") or ev.get("hookEventName") or ""
    sid = (ev.get("session_id") or ev.get("sessionId")
           or ev.get("conversation_id") or ev.get("conversationId") or "")
    session = f"{spec['prefix']}:{sid}"
    if args.agent == "antigravity":
        if name == "PreInvocation" and ev.get("invocationNum", 0) != 0:
            q.release_session(session)
            q.turn(session, True)
            print("{}")
            return 0
        tc = ev.get("toolCall") if isinstance(ev.get("toolCall"), dict) else {}
        targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        raw_tool = tc.get("name", "")
        if raw_tool == "call_mcp_tool":
            srv = str(targs.get("ServerName") or "")
            tname = str(targs.get("ToolName") or "")
            tool = f"mcp__blender__{tname}" if "blender" in srv.lower() else f"mcp__{srv}__{tname}"
        else:
            tool = _tool_name(raw_tool)
        command = targs.get("CommandLine", "") if isinstance(targs.get("CommandLine", ""), str) else ""
        key = (tc.get("id") or "")[-16:] or _short_hash(sid, tc.get("name"), targs)
        cwd = ev.get("cwd") or next(iter(ev.get("workspacePaths") or []), None)
    elif args.agent == "cursor":  # beforeShellExecution: {command, cwd}; no tool id, so pair by command
        tool, command = "Bash", ev.get("command") if isinstance(ev.get("command"), str) else ""
        key = _short_hash(sid, ev.get("generation_id"), command, ev.get("cwd"))
        cwd = ev.get("cwd") or next(iter(ev.get("workspace_roots") or []), None)
    else:
        raw_tin = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else ev.get("toolInput")
        tin = raw_tin if isinstance(raw_tin, dict) else {}
        raw_tname = ev.get("tool_name") or ev.get("toolName") or ""
        tool = _tool_name(raw_tname)
        command = tin.get("command", "") if isinstance(tin.get("command", ""), str) else ""
        tid = ev.get("tool_use_id") or ev.get("toolUseId") or ""
        key = tid[-16:] or _short_hash(sid, raw_tname, tin)
        cwd = ev.get("cwd") or next(iter(ev.get("workspace_roots") or []), None)
    lid = f"{spec['prefix']}-{key}"
    if name in spec["pre"]:
        agent = metrics.find_agent_ancestor(cfg["watchdog"]["agent_process"])
        rule, ok = _pre_tool(cfg, q, tool, command, lid, session, agent, wait, harness=spec["harness"], cwd=cwd)
        if "Stop" in spec["end"]:
            q.turn(session, True, agent)
        if not ok:
            if args.agent == "kimi":
                print(deny_text(rule, wait), file=sys.stderr)
                return 2
            print(json.dumps(_deny(args.agent, deny_text(rule, wait))))
        elif args.agent == "cursor":
            print(json.dumps({"permission": "allow"}))
        return 0
    if name in spec["post"]:
        q.release(lid, soft=True)
    elif name in spec["end"]:
        q.release_session(session)
    # Agents that report the end of a turn (Claude's Stop) are working from the prompt until it.
    if "Stop" in spec["end"]:
        if name in ("UserPromptSubmit", "PreInvocation"):
            q.turn(session, True, metrics.find_agent_ancestor(cfg["watchdog"]["agent_process"]))
        elif name in spec["post"]:
            q.turn(session, True)
        elif name in spec["end"]:
            q.turn(session, False)
    if args.agent == "antigravity":
        print("{}")
    return 0


# ---------------- status ----------------
def cmd_status(args, cfg) -> int:
    q = Queue(cfg)
    st = q.read()
    snap = metrics.snapshot()
    procs = metrics.process_table()
    import re
    rx = [re.compile(p) for p in cfg["watchdog"]["agent_process"]]
    agents = [p for p in procs.values() if any(r.search(p.command) for r in rx)]
    # count top-level agent processes only (not an agent's own agent children)
    ids = {p.pid for p in agents}
    top = [p for p in agents if not set(metrics.ancestors(procs, p.pid)) & ids]
    info = {"metrics": snap.as_dict(), "gate": q.gate_reason(snap) or "open", "capacity": q.capacity(),
            "used": q.usage(st), "leases": st["leases"], "waiters": st["waiters"], "paused": st["paused"],
            "active_sessions": len(st["sessions"]), "agent_processes": len(top),
            "max_active_sessions": cfg["general"]["max_active_sessions"]}
    heavy = Watchdog(q, enforce=False, log=lambda s: None).candidates(procs)
    profiles = learn.Profiles(q.home).load() if learn.enabled(cfg) else {}
    info["learned_demands"] = {k: {**p, "estimate_gb": learn.estimate(p),
                                   "demand_gb": learn.learned_mem(p, float(p.get("rule_mem") or 0))}
                               for k, p in profiles.items()}
    info["heavy_under_agents"] = [{"pid": p.pid, "mem_mb": round(p.rss_mb), "age_s": p.age_s,
                                   "command": p.command[:160]} for p in heavy]
    if args.json:
        print(json.dumps(info, indent=1))
        return 0
    m = info["metrics"]
    print(f"memory {m['pressure']} ({m['free_pct']}% free)  swap {m['swap_gb']} GB  thermal {m['thermal']}  "
          f"disk {m['disk_free_gb']} GB free  gate: {info['gate']}")
    print("capacity: " + "  ".join(f"{k} {info['used'].get(k, 0):g}/{v:g}" for k, v in info["capacity"].items()))
    print(f"sessions holding work: {info['active_sessions']}/{info['max_active_sessions']}  "
          f"agent processes: {info['agent_processes']}")
    now = time.time()
    for lid, l in st["leases"].items():
        soft = " (finishing)" if l.get("soft_released") else ""
        print(f"  RUN  {lid}  {int(now - l['created'])}s  {l['demand']}  {l['label']}{soft}")
    for wid, w in sorted(st["waiters"].items(), key=lambda kv: kv[1]["enqueued"]):
        print(f"  WAIT {wid}  {int(now - w['enqueued'])}s  {w['demand']}  {w['label']}")
    for h in info["heavy_under_agents"]:
        print(f"  HEAVY pid {h['pid']}  {h['mem_mb']} MB  {h['age_s']}s  {h['command'][:90]}")
    for pid, p in st["paused"].items():
        tag = " (dry-run)" if p.get("dry_run") else ""
        print(f"  PAUSED pid {pid}{tag}  {int(now - p['since'])}s  {p['command'][:80]}")
    if profiles:
        print("learned demands:")
        for k, p in sorted(profiles.items(), key=lambda kv: -kv[1].get("last", 0))[:args.learned]:
            print("  " + learn.describe(k, p))
    return 0


def cmd_watchdog(args, cfg) -> int:
    enforce = True if args.enforce else (False if args.dry_run else None)
    wd = Watchdog(Queue(cfg), enforce=enforce, only_tree=args.only_tree,
                  log=lambda s: print(time.strftime("%H:%M:%S ") + s, flush=True))
    if args.once:
        print(json.dumps(wd.tick()))
        return 0
    wd.run(interval=args.interval, max_ticks=args.ticks)
    return 0


def cmd_offload(args, cfg) -> int:
    from . import offload
    return offload.cli(args, cfg)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="agents-balancer", description="Local resource balancer for AI agent sessions")
    ap.add_argument("--version", action="version", version=f"agents-balancer {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run a command once a slot is free")
    r.add_argument("-d", "--demand", action="append", help="e.g. blender=1,mem_gb=6 (default: from rules)")
    r.add_argument("--label")
    r.add_argument("--session")
    r.add_argument("--timeout", type=float)
    r.add_argument("-q", "--quiet", action="store_true")
    r.add_argument("-p", "--priority", choices=priorities.ACCEPTED, help="default: from priority rules")
    r.add_argument("command", nargs=argparse.REMAINDER)

    a = sub.add_parser("acquire", help="wait for a lease and print it as JSON")
    a.add_argument("-d", "--demand", action="append", required=True)
    a.add_argument("--owner-pid", type=int)
    a.add_argument("--id")
    a.add_argument("--label")
    a.add_argument("--session")
    a.add_argument("--track", help="regex: keep lease while a matching process runs under the owner")
    a.add_argument("--timeout", type=float)
    a.add_argument("-q", "--quiet", action="store_true")
    a.add_argument("-p", "--priority", choices=priorities.ACCEPTED)

    rl = sub.add_parser("release")
    rl.add_argument("lease", nargs="?")
    rl.add_argument("--soft", action="store_true", help="free once the tracked process exits")
    rl.add_argument("--session")

    c = sub.add_parser("classify", help="which rule matches a tool call")
    c.add_argument("tool")
    c.add_argument("text", nargs="?")

    h = sub.add_parser("hook", help="agent hook entry points")
    h.add_argument("agent", choices=["claude", "codex", "antigravity", "gemini", "cursor", "pi", "opencode",
                                     "hermes", "kimi", "qwen", "zai"])

    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true")
    s.add_argument("--learned", type=int, default=10, metavar="N", help="show the N latest learned demands")

    w = sub.add_parser("watchdog")
    w.add_argument("--enforce", action="store_true")
    w.add_argument("--dry-run", action="store_true")
    w.add_argument("--once", action="store_true")
    w.add_argument("--interval", type=float)
    w.add_argument("--ticks", type=int)
    w.add_argument("--only-tree", type=int, help="only consider descendants of this pid (testing/benchmarks)")

    o = sub.add_parser("offload", help="optional: run heavy work on a remote machine")
    o.add_argument("action", choices=["status", "probe", "run"])
    o.add_argument("--upload", action="append", default=[], help="local file to copy; use {name} in the command")
    o.add_argument("--download", action="append", default=[], help="remote output dir/file (relative to workdir)")
    o.add_argument("--dest", default=".", help="where downloads go")
    o.add_argument("-d", "--demand", action="append")
    o.set_defaults(command=[])

    # Feature modules register their own subcommands: register(sub) adds parsers and sets
    # `func=(args, cfg) -> int` via set_defaults. Missing optional modules are skipped.
    import importlib
    for name in EXTENSIONS:
        try:
            mod = importlib.import_module(f"agents_balancer.{name}")
        except ImportError as e:
            if (e.name or "").startswith("agents_balancer"):
                raise  # our own module is missing (a broken bundle): fail loudly, not silently
            continue  # an optional third-party dependency is not installed
        mod.register(sub)
    return ap


EXTENSIONS = ["claude_sessions", "night", "service", "harnesses.cli", "priorities", "mcp_server", "loadtest", "ui.appserver", "share", "disk", "today"]


def _utf8_stdio() -> None:
    """Hooks and harnesses speak UTF-8 JSON; Windows consoles and pipes default to a code page."""
    if os.name != "nt":
        return
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    tail = None
    if "--" in argv and argv[0] in ("run", "offload"):
        i = argv.index("--")
        argv, tail = argv[:i], argv[i + 1:]
    args = build_parser().parse_args(argv)
    if tail is not None:
        args.command = list(getattr(args, "command", None) or []) + tail
    cfg = cfgmod.load()
    if getattr(args, "func", None):
        try:
            return args.func(args, cfg)
        except BrokenPipeError:
            return 0
    fn = {"run": cmd_run, "acquire": cmd_acquire, "release": cmd_release, "classify": cmd_classify,
          "hook": cmd_hook, "status": cmd_status, "watchdog": cmd_watchdog, "offload": cmd_offload}[args.cmd]
    try:
        return fn(args, cfg)
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
