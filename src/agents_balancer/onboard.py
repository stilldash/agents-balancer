"""First run: one Start button sets up everything the balancer needs, so later nothing asks again.

Start connects every agent found on this machine, turns on pausing when memory runs out and is
remembered in prefs.json. The desktop app also turns on Open at login and asks for notifications.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import prefs


def present_agents() -> list[str]:
    """Agents whose own config folder exists here, in the order the panel lists them."""
    from . import integrations_agents, service
    homes = {"hermes": service.hermes_home(), "claude": service.claude_settings_path().parent,
             "pi": service.pi_ext_dir().parent.parent,
             "opencode": service.opencode_plugin_dir().parent}
    for a in integrations_agents.AGENTS:
        if a == "gemini":
            continue  # Antigravity also lives under ~/.gemini; Gemini CLI stays CLI-only
        if a == "antigravity":
            homes[a] = (Path(os.environ["ANTIGRAVITY_HOOKS"]).parent if os.environ.get("ANTIGRAVITY_HOOKS")
                        else Path(os.environ.get("ANTIGRAVITY_HOME") or Path.home() / ".gemini" / "antigravity")).expanduser()
        elif a == "kimi":
            cands = ([Path(os.environ["KIMI_CONFIG"]).parent] if os.environ.get("KIMI_CONFIG")
                     else ([Path(os.environ["KIMI_CODE_HOME"])] if os.environ.get("KIMI_CODE_HOME")
                           else [Path.home() / ".kimi-code", Path.home() / ".kimi"]))
            homes[a] = next((p.expanduser() for p in cands if p.expanduser().is_dir()), cands[0].expanduser())
        elif a == "zai":
            cands = ([Path(os.environ["ZCODE_CONFIG"]).parent] if os.environ.get("ZCODE_CONFIG")
                     else ([Path(os.environ["ZCODE_HOME"])] if os.environ.get("ZCODE_HOME")
                           else [Path.home() / ".zcode", Path.home() / ".zai"]))
            homes[a] = next((p.expanduser() for p in cands if p.expanduser().is_dir()), cands[0].expanduser())
        else:
            homes[a] = integrations_agents.path_for(a).parent
    return [a for a in service.AGENT_COMPONENTS if a in homes and homes[a].is_dir()]


def login_item() -> bool | None:
    """Whether the desktop app opens at login (the file the app's autostart writes); None if unknown."""
    name = "Agents Balancer"
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "LaunchAgents" / f"{name}.plist").exists()
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k, name)
                return True
        except OSError:
            return False
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return (xdg / "autostart" / f"{name}.desktop").exists()


def status(integrations: dict | None = None) -> dict:
    """{done, agents}: done once Start was pressed, or for setups that already had an agent connected."""
    ig = integrations or {}
    done = bool(prefs.load().get("onboarded")) or any(ig.get(a) for a in ("claude", "codex", "antigravity", "gemini",
                                                                             "cursor", "hermes", "kimi", "qwen", "zai",
                                                                             "pi", "opencode"))
    try:
        agents = present_agents()
    except Exception:  # noqa: BLE001 - detection must never break the panel
        agents = []
    return {"done": done, "agents": agents, "login": login_item()}


def start(cfg: dict) -> dict:
    """Connect the agents found here and turn on pausing. Safe to press twice."""
    from .ui.server import connect
    agents = present_agents() or ["claude"]
    r = connect(",".join(agents))
    prefs.save(onboarded=True, enforce=True)
    names = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "gemini": "Gemini",
             "cursor": "Cursor", "hermes": "Hermes", "kimi": "Kimi", "qwen": "Qwen", "zai": "GLM", "pi": "pi", "opencode": "OpenCode"}
    if not r.get("ok"):
        return {"ok": False, "message": r.get("message") or "could not connect the agents"}
    return {"ok": True, "message": "Connected " + ", ".join(names.get(a, a) for a in agents)
            + ". Heavy work now pauses when memory runs out."}
