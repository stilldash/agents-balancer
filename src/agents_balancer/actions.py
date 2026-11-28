"""User actions shared by the CLI, the dashboard/tray and the MCP server.

Every function returns a JSON-serialisable dict {"ok": bool, "message": str, ...}.
"""
from __future__ import annotations

LEVELS = ("high", "normal", "low", "night")


def set_priority(cfg: dict, target: str, level: str) -> dict:
    """target: "session:<harness>:<id>", "project:<name>", "harness:<name>" or "lease:<id>"."""
    from . import priorities
    return priorities.set_override(cfg, target, level)


def clear_priority(cfg: dict, target: str) -> dict:
    from . import priorities
    return priorities.clear_override(cfg, target)


def pause_session(cfg: dict, harness: str, session_id: str) -> dict:
    """Pause (SIGSTOP / NtSuspendProcess) the heavy children of a live session, never the agent itself."""
    return {"ok": False, "message": "not implemented yet"}


def resume_session(cfg: dict, harness: str, session_id: str) -> dict:
    return {"ok": False, "message": "not implemented yet"}


def release_lease(cfg: dict, lease_id: str) -> dict:
    from .slots import Queue
    ok = Queue(cfg).release(lease_id)
    return {"ok": ok, "message": "released" if ok else "no such lease"}


def set_night_mode(cfg: dict, on: bool | None) -> dict:
    """Force night mode on/off (None = follow the configured window)."""
    from . import priorities
    return priorities.set_night_override(cfg, on)
