"""User actions shared by the CLI, the panel and the MCP server.

Every function returns a JSON-serialisable dict {"ok": bool, "message": str, ...}.
"""
from __future__ import annotations

LEVELS = ("high", "normal", "low", "later", "night")  # `night` is the old name of `later`


def set_priority(cfg: dict, target: str, level: str) -> dict:
    """target: "session:<id>", "project:<name>", "harness:<name>" or "lease:<id>".

    Work already waiting in the queue for that session or project moves at once."""
    from . import priorities
    r = priorities.set_override(cfg, target, level)
    if r["ok"]:
        from .slots import Queue
        kind, name = target.split(":", 1)
        r["moved"] = Queue(cfg).set_waiting_priority(level, **{kind: name}) if kind in ("session", "project") else 0
    return r


def clear_priority(cfg: dict, target: str) -> dict:
    from . import priorities
    return priorities.clear_override(cfg, target)


def _find_session(cfg: dict, harness: str, session_id: str):
    from . import harnesses
    for s in harnesses.sessions(cfg, since_s=30 * 86400, live_only=True):
        if s.id == session_id and (not harness or s.harness == harness):
            return s
    return None


def _tree_signal(pids: list[int], resume: bool) -> None:
    from . import metrics
    procs = metrics.process_table()
    targets: list[int] = []
    for pid in pids:
        targets += [pid] + metrics.descendants(procs, pid)
    try:
        from . import procctl
        (procctl.resume if resume else procctl.suspend)(list(reversed(targets)) if resume else targets)
        return
    except ImportError:
        pass
    import os
    import signal
    for t in (reversed(targets) if resume else targets):
        try:
            os.kill(t, signal.SIGCONT if resume else signal.SIGSTOP)
        except (ProcessLookupError, PermissionError):
            pass


def _heavy_children(cfg: dict, pids: list[int]) -> list:
    from . import metrics
    from .slots import Queue
    from .watchdog import Watchdog
    procs = metrics.process_table()
    under: set[int] = set()
    for pid in pids:
        under.add(pid)
        under |= set(metrics.descendants(procs, pid))
    return [p for p in Watchdog(Queue(cfg), enforce=False, log=lambda s: None).candidates(procs) if p.pid in under]


def pause_session(cfg: dict, harness: str, session_id: str) -> dict:
    """Pause (SIGSTOP / NtSuspendProcess) the heavy children of a live session, never the agent itself.
    Manually paused processes stay paused until resume_session; the watchdog does not resume them."""
    import time
    from .slots import Queue
    s = _find_session(cfg, harness, session_id)
    if s is None:
        return {"ok": False, "message": "session is not live"}
    heavy = _heavy_children(cfg, s.pids)
    if not heavy:
        return {"ok": False, "message": "no heavy work running in this session"}
    q = Queue(cfg)
    for p in heavy:
        _tree_signal([p.pid], resume=False)
        q.mark_paused(p.pid, {"since": time.time(), "command": p.command[:200], "manual": True,
                              "session": f"{s.harness}:{s.id}", "started": time.time() - p.age_s})
        q.log("user-pause", pid=p.pid, session=f"{s.harness}:{s.id}", command=p.command[:120])
    return {"ok": True, "message": f"paused {len(heavy)} process(es)", "pids": [p.pid for p in heavy]}


def resume_session(cfg: dict, harness: str, session_id: str) -> dict:
    from .slots import Queue
    q = Queue(cfg)
    key = f"{harness}:{session_id}"
    pids = [int(pid) for pid, info in q.read()["paused"].items()
            if info.get("session") == key or (not harness and str(info.get("session", "")).endswith(":" + session_id))]
    for pid in pids:
        _tree_signal([pid], resume=True)
        q.unmark_paused(pid)
        q.log("user-resume", pid=pid, session=key)
    return {"ok": bool(pids), "message": f"resumed {len(pids)} process(es)" if pids else "nothing paused"}


def release_lease(cfg: dict, lease_id: str) -> dict:
    from .slots import Queue
    ok = Queue(cfg).release(lease_id)
    return {"ok": ok, "message": "released" if ok else "no such lease"}


def set_away_mode(cfg: dict, on: bool | None) -> dict:
    """Force away mode on/off (None = follow the screen lock and idle time)."""
    from . import priorities
    return priorities.set_away_override(cfg, on)


def set_order(cfg: dict, projects: list) -> dict:
    from . import priorities
    return priorities.set_order(cfg, projects)


def set_away_prefs(cfg: dict, **prefs) -> dict:
    from . import priorities
    return priorities.set_away_prefs(cfg, **prefs)
