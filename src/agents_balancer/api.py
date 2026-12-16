"""Read model shared by the UI, the MCP server and `status --json`."""
from __future__ import annotations

import os
import shutil
import threading
import time
from collections import deque

from . import __version__, harnesses, metrics, priorities
from .slots import Queue

SWAP_WINDOW_S = 600
_swap_hist: deque = deque(maxlen=400)
_swap_lock = threading.Lock()


def _swap_trend(now: float, swap_gb: float) -> float | None:
    """GB of swap gained over the last ~10 minutes of samples (None until there is history)."""
    with _swap_lock:
        _swap_hist.append((now, swap_gb))
        while _swap_hist and now - _swap_hist[0][0] > SWAP_WINDOW_S:
            _swap_hist.popleft()
        first_t, first = _swap_hist[0]
    return round(swap_gb - first, 2) if now - first_t >= 60 else None


def _host() -> dict:
    """Memory size, CPU load and disk size; every field may be missing."""
    out: dict = {"cores": os.cpu_count() or 1}
    try:
        import psutil
        vm = psutil.virtual_memory()
        out["mem_total_gb"] = round(vm.total / 2**30, 1)
        out["mem_used_gb"] = round((vm.total - vm.available) / 2**30, 1)
        out["cpu_pct"] = round(psutil.cpu_percent(interval=None))
    except Exception:  # noqa: BLE001 - psutil is optional at runtime
        try:
            out["cpu_pct"] = round(min(100.0, 100 * os.getloadavg()[0] / out["cores"]))
        except (OSError, AttributeError):
            pass
    try:
        out["disk_total_gb"] = round(shutil.disk_usage(os.path.expanduser("~")).total / 2**30)
    except OSError:
        pass
    return out


RECENT_S, RECENT_STEP_S = 30 * 60, 10.0
_recent: deque = deque()
_recent_lock = threading.Lock()


def _remember(m: dict, now: float) -> None:
    """Keep the last 30 minutes of memory, swap and CPU (one point per 10 s) for the panel's sparklines."""
    used = None if m.get("free_pct") is None else round(100 - float(m["free_pct"]), 1)
    with _recent_lock:
        if _recent and now - _recent[-1]["t"] < RECENT_STEP_S:
            return
        _recent.append({"t": round(now, 1), "mem": used, "swap": m.get("swap_gb"), "cpu": m.get("cpu_pct")})
        while _recent and now - _recent[0]["t"] > RECENT_S:
            _recent.popleft()


def recent() -> list[dict]:
    with _recent_lock:
        return list(_recent)


def machine() -> dict:
    s = metrics.snapshot()
    out = {"pressure": metrics.PRESSURE_NAMES.get(s.pressure, "unknown"), "free_pct": s.free_pct,
           "swap_gb": round(s.swap_gb, 2), "thermal": metrics.THERMAL_NAMES.get(s.thermal, "unknown"),
           "disk_free_gb": round(s.disk_free_gb, 1)}
    out["swap_delta_gb"] = _swap_trend(s.t, s.swap_gb)
    out.update(_host())
    _remember(out, s.t)
    return out


def _enrich(q: dict, sessions: list[dict]) -> None:
    """Give every queue item the agent, project and a readable task name."""
    from .ui.model import task_name
    by_id = {s.get("id"): s for s in sessions}
    items = list(q.get("running") or []) + list(q.get("waiting") or [])
    for it in items:
        key = str(it.get("session") or "")
        s = by_id.get(key.split(":", 1)[-1]) if key else None
        it["name"] = task_name(it.get("label"))
        it["harness"] = (s or {}).get("harness") or {"cc": "claude-code", "pi": "pi", "codex": "codex", "cx": "codex",
                                                      "ag": "antigravity", "gm": "gemini", "cu": "cursor",
                                                      "hm": "hermes", "km": "kimi", "qw": "qwen", "za": "zai",
                                                      "oc": "opencode", "mcp": "mcp"}.get(key.split(":", 1)[0], "")
        it["project"] = (s or {}).get("project") or it.get("project") or ""
        it["task"] = (s or {}).get("title") or ""
    for pid, p in (q.get("paused") or {}).items():
        key = str(p.get("session") or "")
        s = by_id.get(key.split(":", 1)[-1]) if key else None
        p["name"] = task_name(p.get("command"))
        p["harness"] = (s or {}).get("harness") or key.split(":", 1)[0]
        p["project"] = (s or {}).get("project") or ""


def mark_working(q: dict, sessions: list[dict], now: float) -> list[dict]:
    """Which live sessions are working right now. Claude reports its turns (prompt .. Stop) through
    hooks; other agents count as working while they hold queued work, write to their transcript or
    use the processor."""
    turns = {str(k).split(":", 1)[-1]: v for k, v in (q.get("turns") or {}).items()}
    holding = {str(it.get("session") or "").split(":", 1)[-1] for it in (q.get("running") or []) + (q.get("waiting") or [])}
    holding |= {str(p.get("session") or "").split(":", 1)[-1] for p in (q.get("paused") or {}).values()}
    hermes_active: set[str] | None = None
    out = []
    for s in sessions:
        s = dict(s)
        sid = s.get("id")
        since = turns.get(sid)
        if since is None and s.get("harness") == "hermes":
            if hermes_active is None:
                try:
                    from .harnesses.hermes import active_session_ids
                    hermes_active = active_session_ids()
                except Exception:  # noqa: BLE001
                    hermes_active = set()
            in_flight = sid in hermes_active
        else:
            in_flight = False
        recent = (now - (s.get("last_active") or 0)) < 90
        shared_hub = s.get("harness") in ("antigravity", "hermes")
        cpu_busy = (s.get("cpu_pct") or 0) >= 15 and not shared_hub
        s["working"] = bool(s.get("live")) and (since is not None or in_flight or sid in holding
                                               or bool(s.get("heavy")) or recent or cpu_busy)
        s["working_since"] = since
        out.append(s)
    return out


def queue(cfg: dict) -> dict:
    q = Queue(cfg)
    st = q.read()
    now = time.time()
    running = [{"id": k, "label": v.get("label"), "demand": v.get("demand"), "session": v.get("session"),
                "age_s": round(now - v.get("created", now)), "priority": priorities.normalize(v.get("priority")),
                "project": v.get("project") or "", "background": bool(v.get("soft_released"))} for k, v in st["leases"].items()]
    waiting = [{"id": k, "label": w.get("label"), "demand": w.get("demand"), "session": w.get("session"),
                "age_s": round(now - w.get("enqueued", now)), "reason": w.get("reason"),
                "priority": priorities.normalize(w.get("priority")), "project": w.get("project") or ""}
               for k, w in sorted(st["waiters"].items(), key=lambda kv: kv[1]["enqueued"])]
    return {"capacity": q.capacity(), "usage": q.usage(st), "gate": q.gate_reason(metrics.snapshot()),
            "running": running, "waiting": waiting, "paused": st["paused"],
            "turns": {k: v.get("since") for k, v in (st.get("turns") or {}).items()},
            "sessions_admitted": len(st["sessions"]), "max_sessions": cfg["general"]["max_active_sessions"]}


# The slow parts of a snapshot (transcript scans, hook checks) change slowly; the menu-bar
# icon polls every few seconds, so they are reused for a while instead of being rescanned each time.
TTL = {"sessions": 15.0, "integrations": 30.0, "accent": 30.0, "today": 45.0}
_slow: dict = {}
_slow_lock = threading.Lock()


def _cached(name: str, fn):
    now = time.monotonic()
    with _slow_lock:
        hit = _slow.get(name)
        if hit and now - hit[0] < TTL[name]:
            return hit[1]
    value = fn()
    with _slow_lock:
        _slow[name] = (time.monotonic(), value)
    return value


def invalidate() -> None:
    """Forget the cached slow parts (after a user action, so the panel shows its effect)."""
    with _slow_lock:
        _slow.clear()


def _away(cfg: dict) -> dict:
    try:
        return priorities.away_status(cfg)
    except Exception:  # noqa: BLE001 - presence probing must never break the snapshot
        return {}


def _read_accent() -> int | None:
    """macOS `AppleAccentColor` (-1 graphite ... 6 pink); None for Multicolor or off macOS."""
    import subprocess
    import sys
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(["defaults", "read", "-g", "AppleAccentColor"], capture_output=True, text=True,
                             timeout=2).stdout.strip()
        v = int(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return v if -1 <= v <= 6 else None


def accent() -> int | None:
    return _cached("accent", _read_accent)


def tray(cfg: dict) -> dict:
    """What the menu-bar icon needs: machine, queue and away state. No transcript scan."""
    return {"version": __version__, "time": time.time(), "machine": machine(), "queue": queue(cfg),
            "away": _away(cfg)}


def snapshot(cfg: dict, sessions_since_s: float = 2 * 86400) -> dict:
    out: dict = {"version": __version__, "time": time.time(), "machine": machine(), "queue": queue(cfg),
                 "accent": accent()}
    out["sessions"] = _cached("sessions", lambda: [s.to_dict() for s in
                                                   harnesses.sessions(cfg, since_s=sessions_since_s)])
    _enrich(out["queue"], out["sessions"])
    out["sessions"] = mark_working(out["queue"], out["sessions"], out["time"])
    try:
        from . import claude_sessions
        claude_sessions.annotate(cfg, claude_sessions.queue_flags(out["queue"], out["sessions"]), now=out["time"])
        out["claude_sessions"] = claude_sessions.settings(cfg)
    except Exception:  # noqa: BLE001 - freeing sessions is optional; it must not break the snapshot
        out["claude_sessions"] = {}
    try:
        from . import night
        sleeping = night.asleep(out["queue"])
        for x in out["sessions"]:
            e = sleeping.get(f"{x.get('harness')}:{x.get('id')}")
            if e:
                x["night_until"], x["night_since"] = e["until"], e["since"]
        nxt, inside = night.next_night(cfg, out["time"])
        out["night"] = {"next": nxt, "now": inside}
    except Exception:  # noqa: BLE001
        out["night"] = {}
    out["priorities"] = priorities.describe(cfg)
    from . import config as cfgmod
    out["limits"] = cfgmod.limits(cfg)
    out["away"] = _away(cfg)
    out["recent"] = recent()
    try:  # the day view reparses the logs, so it is reused for a while
        from . import today
        out["today"] = _cached("today", lambda: today.summary(cfg, sessions=out["sessions"]))
    except Exception:  # noqa: BLE001 - the day view must never break the snapshot
        out["today"] = {}
    from . import prefs
    out["enforce"] = prefs.enforce(cfg)
    try:
        from . import share
        out["share"] = share.status(cfg)
    except Exception:  # noqa: BLE001
        out["share"] = {}
    try:
        from . import disk
        out["disk"] = disk.status(cfg, sessions=out["sessions"])
    except Exception:  # noqa: BLE001
        out["disk"] = {}
    try:
        from . import loadtest, service
        out["integrations"] = _cached("integrations", service.integration_status)
        out["loadtest"] = loadtest.read_state()
        out["frozen"] = service.frozen()
        from . import onboard
        out["onboard"] = onboard.status(out["integrations"])
    except Exception:  # noqa: BLE001 - optional panels must never break the snapshot
        out.setdefault("integrations", {})
        out.setdefault("loadtest", {"status": "idle"})
    return out
