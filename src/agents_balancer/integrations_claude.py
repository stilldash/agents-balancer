"""Add or remove agents-balancer hooks in a Claude Code settings.json without touching anything else.

Our entries are recognised by their command: `agents-balancer hook claude` (any path, optionally
quoted, optionally `.exe`) or `... -m agents_balancer hook claude`. A backup is written next to the
file before the first change (SETTINGS_JSON.bak-agents-balancer).

Install also puts the statusline tap (`agents-balancer statusline`) in front of the status line:
it is the only local source of the subscription limits. A status line the user already had is kept
and still printed: `... statusline --chain '<their command>'`. Uninstall puts it back as it was.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
from pathlib import Path

MARK = "agents-balancer hook claude"
_OURS = re.compile(r"(?i)agents[-_]balancer(\.exe)?\"?\s+hook\s+claude")
_OURS_SL = re.compile(r"(?i)agents[-_]balancer(\.exe)?\"?\s+statusline\b")
MATCH = "Bash|mcp__blender__.*"
EVENTS = {"PreToolUse": (MATCH, 3600), "PostToolUse": (MATCH, 30), "PostToolUseFailure": (MATCH, 30),
          "SessionEnd": (None, 30)}


def is_ours(command: str) -> bool:
    return bool(_OURS.search(command or ""))


def is_our_statusline(command: str) -> bool:
    return bool(_OURS_SL.search(command or ""))


def chained(command: str) -> str | None:
    """The user's own status line command kept behind our tap, if any."""
    m = re.search(r"\s--chain\s+(.+)$", command or "", re.S)
    if not m:
        return None
    try:
        parts = shlex.split(m.group(1))
    except ValueError:
        return None
    return parts[0] if len(parts) == 1 else None


def statusline_command(hook_cmd: str, chain: str | None) -> str:
    base = re.sub(r"\s+hook\s+claude\s*$", "", hook_cmd)
    cmd = f"{base} statusline"
    return f"{cmd} --chain {shlex.quote(chain)}" if chain else cmd


def strip(settings: dict) -> dict:
    sl = settings.get("statusLine")
    if isinstance(sl, dict) and is_our_statusline(sl.get("command", "")):
        prev = chained(sl["command"])
        if prev:
            settings["statusLine"] = {**sl, "command": prev}
        else:
            del settings["statusLine"]
    hooks = settings.get("hooks", {})
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            hs = [h for h in g.get("hooks", []) if not is_ours(h.get("command", ""))]
            if hs:
                groups.append({**g, "hooks": hs})
        if groups:
            hooks[ev] = groups
        else:
            del hooks[ev]
    if "hooks" in settings and not settings["hooks"]:
        del settings["hooks"]
    return settings


def merged(settings: dict, action: str, command: str = "") -> dict:
    """Settings with our hooks removed, then (for install) added back with `command`."""
    settings = strip(json.loads(json.dumps(settings)))
    if action == "install":
        sl = settings.get("statusLine")
        prev = sl.get("command") if isinstance(sl, dict) and sl.get("type", "command") == "command" else None
        if sl is None or prev:
            settings["statusLine"] = {**(sl or {}), "type": "command",
                                      "command": statusline_command(command, prev or None)}
        hooks = settings.setdefault("hooks", {})
        for ev, (matcher, timeout) in EVENTS.items():
            g = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
            if matcher:
                g = {"matcher": matcher, **g}
            hooks.setdefault(ev, []).append(g)
    return settings


def apply(action: str, path: str | Path, command: str = "", dry_run: bool = False, log=print) -> bool:
    """install | uninstall our hooks in the settings file. Returns True when the file changed (or would)."""
    path = Path(path).expanduser()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    settings = json.loads(text) if text.strip() else {}
    new = merged(settings, action, command)
    if json.dumps(new, sort_keys=True) == json.dumps(settings, sort_keys=True):
        log(f"  claude: {path} already up to date")
        return False
    verb = "add hooks to" if action == "install" else "remove hooks from"
    if dry_run:
        log(f"  would: {verb} {path} (backup .bak-agents-balancer)")
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    bak = path.with_name(path.name + ".bak-agents-balancer")
    if path.exists() and not bak.exists():
        shutil.copy2(path, bak)
    tmp = path.with_name(path.name + ".tmp-agents-balancer")
    tmp.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    log(f"  claude: {'added hooks to' if action == 'install' else 'removed hooks from'} {path}")
    return True


def main(argv: list[str]) -> int:
    """python3 settings_merge.py install|uninstall SETTINGS_JSON "COMMAND" """
    action, path = argv[0], argv[1]
    apply(action, path, argv[2] if len(argv) > 2 else "")
    return 0
