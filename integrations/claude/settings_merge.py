"""Add or remove agents-balancer hooks in a Claude Code settings.json without touching anything else.

    python3 settings_merge.py install|uninstall SETTINGS_JSON "COMMAND"

Our entries are recognised by the substring "agents-balancer hook claude". A backup is written
next to the file before the first change (SETTINGS_JSON.bak-agents-balancer).
"""
import json
import shutil
import sys
from pathlib import Path

MARK = "agents-balancer hook claude"
MATCH = "Bash|mcp__blender__.*"
EVENTS = {"PreToolUse": (MATCH, 3600), "PostToolUse": (MATCH, 30), "PostToolUseFailure": (MATCH, 30),
          "SessionEnd": (None, 30)}


def strip(settings: dict) -> dict:
    hooks = settings.get("hooks", {})
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            hs = [h for h in g.get("hooks", []) if MARK not in h.get("command", "")]
            if hs:
                groups.append({**g, "hooks": hs})
        if groups:
            hooks[ev] = groups
        else:
            del hooks[ev]
    if "hooks" in settings and not settings["hooks"]:
        del settings["hooks"]
    return settings


def main() -> int:
    action, path, command = sys.argv[1], Path(sys.argv[2]).expanduser(), (sys.argv[3] if len(sys.argv) > 3 else "")
    settings = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
    before = json.dumps(settings, sort_keys=True)
    settings = strip(settings)
    if action == "install":
        hooks = settings.setdefault("hooks", {})
        for ev, (matcher, timeout) in EVENTS.items():
            g = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
            if matcher:
                g = {"matcher": matcher, **g}
            hooks.setdefault(ev, []).append(g)
    if json.dumps(settings, sort_keys=True) == before:
        print(f"  claude: {path} already up to date")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not path.with_name(path.name + ".bak-agents-balancer").exists():
        shutil.copy2(path, path.with_name(path.name + ".bak-agents-balancer"))
    tmp = path.with_name(path.name + ".tmp-agents-balancer")
    tmp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)
    print(f"  claude: {'added hooks to' if action == 'install' else 'removed hooks from'} {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
