"""Add or remove agents-balancer hooks in Codex, Gemini CLI and Cursor hook files, touching nothing else.

Each agent keeps its hooks in a JSON file:

    codex   ~/.codex/hooks.json       {"hooks": {"PreToolUse": [{"matcher", "hooks": [{type, command, timeout s}]}]}}
    gemini  ~/.gemini/settings.json  {"hooks": {"BeforeTool": [{"matcher", "hooks": [{type, command, timeout ms}]}]}}
    cursor  ~/.cursor/hooks.json     {"version": 1, "hooks": {"beforeShellExecution": [{command, timeout s}]}}

Our entries are recognised by their command (`agents-balancer hook <agent>`). A backup is written next to
the file before the first change (FILE.bak-agents-balancer). Claude Code has its own module
(integrations_claude.py) because it also cleans up the old status line tap.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

_OURS = re.compile(r"(?i)agents[-_]balancer(\.exe)?\"?\s+hook\s+(codex|gemini|cursor|antigravity)\b")
WAIT_S = 3600  # a heavy call may wait this long for a slot

SPECS = {
    "codex": {"env": "CODEX_HOOKS", "path": (".codex", "hooks.json"), "flat": False, "ms": False,
              "events": {"PreToolUse": ("Bash|mcp__blender__.*", WAIT_S), "PostToolUse": ("Bash|mcp__blender__.*", 30)}},
    "antigravity": {"env": "ANTIGRAVITY_HOOKS", "path": (".gemini", "config", "hooks.json"), "flat": False,
                    "named": True, "ms": False,
                    "events": {"PreToolUse": ("run_command|call_mcp_tool|mcp__blender__.*", WAIT_S),
                               "PostToolUse": ("run_command|call_mcp_tool|mcp__blender__.*", 30),
                               "PreInvocation": (None, 30), "Stop": (None, 30)}},
    "gemini": {"env": "GEMINI_SETTINGS", "path": (".gemini", "settings.json"), "flat": False, "ms": True,
               "events": {"BeforeTool": ("run_shell_command", WAIT_S), "AfterTool": ("run_shell_command", 30),
                          "SessionEnd": (None, 30)}},
    "cursor": {"env": "CURSOR_HOOKS", "path": (".cursor", "hooks.json"), "flat": True, "ms": False,
               "events": {"beforeShellExecution": (None, WAIT_S), "afterShellExecution": (None, 30),
                          "sessionEnd": (None, 30)}},
}
AGENTS = tuple(SPECS)


def path_for(agent: str) -> Path:
    spec = SPECS[agent]
    return Path(os.environ.get(spec["env"]) or Path.home().joinpath(*spec["path"])).expanduser()


def is_ours(command: str) -> bool:
    return bool(_OURS.search(command or ""))


def command_for(agent: str, hook_cmd: str) -> str:
    """`... hook claude` (service.hook_command) -> `... hook <agent>`."""
    return re.sub(r"\bhook\s+claude\s*$", f"hook {agent}", hook_cmd)


def _entries(group: dict, flat: bool) -> list[dict]:
    return [group] if flat else [h for h in group.get("hooks", []) if isinstance(h, dict)]


def _strip_event_list(items: list, flat: bool) -> list:
    groups = []
    for g in items:
        if not isinstance(g, dict):
            groups.append(g)
        elif flat or "hooks" not in g:
            if not is_ours(g.get("command", "")):
                groups.append(g)
        else:
            hs = [h for h in g.get("hooks", []) if not (isinstance(h, dict) and is_ours(h.get("command", "")))]
            if hs:
                groups.append({**g, "hooks": hs})
    return groups


def strip(settings: dict, agent: str) -> dict:
    spec = SPECS[agent]
    if spec.get("named"):
        for name in list(settings):
            hook = settings[name]
            if not isinstance(hook, dict):
                continue
            for ev in list(hook):
                if not isinstance(hook[ev], list):
                    continue
                groups = _strip_event_list(hook[ev], False)
                if groups:
                    hook[ev] = groups
                else:
                    del hook[ev]
            if not any(isinstance(v, list) for v in hook.values()):
                del settings[name]
        return settings
    flat = spec["flat"]
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return settings
    for ev in list(hooks):
        groups = _strip_event_list(hooks[ev], flat) if isinstance(hooks[ev], list) else []
        if groups:
            hooks[ev] = groups
        else:
            del hooks[ev]
    if not hooks:
        del settings["hooks"]
    return settings


def merged(settings: dict, agent: str, action: str, command: str = "") -> dict:
    spec = SPECS[agent]
    settings = strip(json.loads(json.dumps(settings)), agent)
    if action != "install":
        if spec["flat"] and set(settings) == {"version"}:
            return {}
        return settings
    if spec.get("named"):
        entry = settings.setdefault("agents-balancer", {})
        for ev, (matcher, timeout) in spec["events"].items():
            t = timeout * 1000 if spec["ms"] else timeout
            h = {"type": "command", "command": command, "timeout": t}
            if matcher:
                entry.setdefault(ev, []).append({"matcher": matcher, "hooks": [h]})
            else:
                entry.setdefault(ev, []).append(h)
        return settings
    if spec["flat"]:
        settings.setdefault("version", 1)
    hooks = settings.setdefault("hooks", {})
    for ev, (matcher, timeout) in spec["events"].items():
        t = timeout * 1000 if spec["ms"] else timeout
        if spec["flat"]:
            hooks.setdefault(ev, []).append({"command": command, "timeout": t})
            continue
        h = {"type": "command", "command": command, "timeout": t}
        if agent == "gemini":
            h = {"name": "agents-balancer", **h}
        g = {"hooks": [h]}
        if matcher:
            g = {"matcher": matcher, **g}
        hooks.setdefault(ev, []).append(g)
    return settings


def installed(agent: str) -> bool:
    try:
        st = json.loads(path_for(agent).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(st, dict):
        return False
    spec = SPECS[agent]
    if spec.get("named"):
        return any(
            is_ours(e.get("command", ""))
            for hook in st.values() if isinstance(hook, dict)
            for items in hook.values() if isinstance(items, list)
            for g in items if isinstance(g, dict)
            for e in _entries(g, "hooks" not in g)
        )
    hooks = st.get("hooks")
    if not isinstance(hooks, dict):
        return False
    flat = spec["flat"]
    return any(is_ours(e.get("command", "")) for groups in hooks.values() if isinstance(groups, list)
               for g in groups if isinstance(g, dict) for e in _entries(g, flat))


NOTES = {
    "antigravity": "takes effect in new Antigravity turns",
    "codex": "Codex asks once to trust new hooks: approve them in Codex (/hooks)",
    "cursor": "takes effect in new Cursor agent chats",
    "gemini": "takes effect in new Gemini CLI sessions",
}


def apply(agent: str, action: str, command: str = "", dry_run: bool = False, log=print) -> bool:
    """install | uninstall our hooks for one agent. Returns True when the file changed (or would)."""
    path = path_for(agent)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        settings = json.loads(text) if text.strip() else {}
    except ValueError:
        log(f"  {agent}: {path} is not valid JSON; left unchanged")
        return False
    if not isinstance(settings, dict):
        log(f"  {agent}: {path} is not a JSON object; left unchanged")
        return False
    new = merged(settings, agent, action, command)
    if json.dumps(new, sort_keys=True) == json.dumps(settings, sort_keys=True):
        log(f"  {agent}: {path} already up to date")
        return False
    verb = "add hooks to" if action == "install" else "remove hooks from"
    if dry_run:
        log(f"  would: {verb} {path} (backup .bak-agents-balancer)")
        return True
    if action != "install" and not new and path.exists():
        bak = path.with_name(path.name + ".bak-agents-balancer")
        if not bak.exists():
            shutil.copy2(path, bak)
        path.write_text("{}\n", encoding="utf-8")
        log(f"  {agent}: removed hooks from {path}")
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    bak = path.with_name(path.name + ".bak-agents-balancer")
    if path.exists() and not bak.exists():
        shutil.copy2(path, bak)
    tmp = path.with_name(path.name + ".tmp-agents-balancer")
    tmp.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    note = f" ({NOTES[agent]})" if action == "install" and agent in NOTES else ""
    log(f"  {agent}: {'added hooks to' if action == 'install' else 'removed hooks from'} {path}{note}")
    return True
