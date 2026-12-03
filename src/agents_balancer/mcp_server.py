"""MCP server (stdio, JSON-RPC 2.0, stdlib only): `agents-balancer mcp`.

For harnesses without hooks (Codex CLI, Cursor, Gemini CLI, any MCP client) this is the
cooperative path: the agent calls `balancer_acquire` before heavy work and `balancer_release`
after. Hooks remain the enforced path where a harness has them (Claude Code, pi).
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid

from . import __version__, actions, api, priorities
from .slots import Queue

INSTRUCTIONS = (
    "agents-balancer shares this machine's heavy-work capacity between all agent sessions. Before a heavy "
    "command (Blender, builds, full test suites, data generation, training, rendering), call balancer_acquire "
    "with what it needs; if it is queued, keep doing light work and call it again with the same lease id. Call "
    "balancer_release when the command finishes. Use balancer_status to see memory, the queue and other sessions."
)

TOOLS = [
    {"name": "balancer_status",
     "description": "Machine health (memory, swap, thermal), the heavy-work queue, live agent sessions and "
                    "subscription limits.",
     "inputSchema": {"type": "object", "properties": {
         "sections": {"type": "array", "items": {"type": "string",
                                                 "enum": ["machine", "queue", "sessions", "limits", "away"]}}}}},
    {"name": "balancer_acquire",
     "description": "Ask for a heavy-work slot. Returns granted=true with a lease id, or granted=false with the "
                    "queue position and reason; call again with the same lease id to keep your place.",
     "inputSchema": {"type": "object", "required": ["label"], "properties": {
         "label": {"type": "string", "description": "the command or a short description"},
         "mem_gb": {"type": "number", "description": "expected peak memory in GB (default from rules or 2)"},
         "cpu_heavy": {"type": "integer", "minimum": 0, "maximum": 8},
         "blender": {"type": "integer", "minimum": 0, "maximum": 1},
         "lease": {"type": "string", "description": "lease id from a previous queued answer"},
         "wait_seconds": {"type": "number", "minimum": 0, "maximum": 600,
                          "description": "block up to this long before answering (default 60)"},
         "priority": {"type": "string", "enum": list(priorities.LEVELS)}}}},
    {"name": "balancer_release",
     "description": "Release a lease after the heavy command finished.",
     "inputSchema": {"type": "object", "required": ["lease"], "properties": {"lease": {"type": "string"}}}},
    {"name": "balancer_set_priority",
     "description": "Set the priority of a session, project or harness: high > normal > low > later (later waits until the user steps away).",
     "inputSchema": {"type": "object", "required": ["target", "level"], "properties": {
         "target": {"type": "string", "description": "session:<id> | project:<name> | harness:<name>"},
         "level": {"type": "string", "enum": list(priorities.LEVELS)}}}},
    {"name": "balancer_report",
     "description": "Report of heavy tasks, queue waits, watchdog pauses/kills and tokens since a time.",
     "inputSchema": {"type": "object", "properties": {
         "since": {"type": "string", "description": "12h | 90m | 2d | ISO time; default: start of the last away period"}}}},
]


class Server:
    def __init__(self, cfg: dict, owner_pid: int | None = None):
        self.cfg = cfg
        self.owner = owner_pid or os.getppid()  # the agent that started us
        self.session = f"mcp:{self.owner}"

    # ---------- tools ----------
    def call(self, name: str, a: dict) -> dict:
        if name == "balancer_status":
            snap = api.snapshot(self.cfg)
            want = a.get("sections") or ["machine", "queue", "sessions", "limits", "away"]
            if "sessions" in snap:
                snap["sessions"] = [s for s in snap["sessions"] if s.get("live")][:20]
            return {k: snap.get(k) for k in want}
        if name == "balancer_acquire":
            from .slots import classify
            rule = classify(self.cfg, "Bash", a.get("label", ""))
            demand = dict(rule["demand"]) if rule else {"mem_gb": 2, "cpu_heavy": 1}
            for k in ("mem_gb", "cpu_heavy", "blender"):
                if a.get(k) is not None:
                    demand[k] = a[k]
            lid = a.get("lease") or "mcp-" + uuid.uuid4().hex[:12]
            level = a.get("priority") or priorities.level_for(self.cfg, harness="mcp", session=str(self.owner),
                                                              cwd=os.getcwd(), command=a.get("label"), lease=lid)
            q = Queue(self.cfg)
            deadline = time.time() + float(a.get("wait_seconds", 60))
            while True:
                r = q.try_acquire(lid, demand, self.owner, label=str(a.get("label", ""))[:100], session=self.session,
                                  track=(rule or {}).get("process", ""), priority=level)
                if r["granted"] or time.time() >= deadline:
                    break
                time.sleep(1)
            out = {"granted": r["granted"], "lease": lid, "demand": demand, "priority": level}
            if not r["granted"]:
                out |= {"position": r["position"], "reason": r["reason"],
                        "hint": "keep doing light work, then call balancer_acquire again with this lease id"}
            return out
        if name == "balancer_release":
            return actions.release_lease(self.cfg, a["lease"])
        if name == "balancer_set_priority":
            return actions.set_priority(self.cfg, a["target"], a["level"])
        if name == "balancer_report":
            from . import report
            r = report.summary(self.cfg, report.parse_since(a.get("since"), self.cfg))
            return {"text": report.render(r), "data": r}
        raise KeyError(name)

    # ---------- JSON-RPC ----------
    def handle(self, msg: dict) -> dict | None:
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            return None  # notification
        try:
            if method == "initialize":
                res = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                       "capabilities": {"tools": {}},
                       "serverInfo": {"name": "agents-balancer", "version": __version__},
                       "instructions": INSTRUCTIONS}
            elif method == "ping":
                res = {}
            elif method == "tools/list":
                res = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    data = self.call(params.get("name", ""), params.get("arguments") or {})
                    res = {"content": [{"type": "text", "text": json.dumps(data, default=str, indent=1)}]}
                except KeyError as e:
                    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool or argument {e}"}}
                except Exception as e:  # report tool failures to the model, don't kill the server
                    res = {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
        return {"jsonrpc": "2.0", "id": mid, "result": res}

    def serve(self, inp=None, out=None) -> None:
        inp, out = inp or sys.stdin, out or sys.stdout
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            reply = self.handle(msg)
            if reply is not None:
                out.write(json.dumps(reply) + "\n")
                out.flush()
        Queue(self.cfg).release_session(self.session)


def _cmd(args, cfg) -> int:
    Server(cfg).serve()
    return 0


def register(sub) -> None:
    p = sub.add_parser("mcp", help="run the MCP server on stdio (for Codex, Cursor and other MCP clients)")
    p.set_defaults(func=_cmd)
