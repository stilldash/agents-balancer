"""Night: freeze a whole agent session now and let it carry on when the night window starts.

The session's processes (the agent and everything it started) get SIGSTOP / NtSuspendProcess, like the
watchdog's pauses, so it stops using the processor and macOS can compress or swap its memory. Each pid
is recorded in the queue's paused map as a manual pause with `night` = the wake time, so the watchdog
never resumes or kills it early. The watchdog wakes it at that time (the start of the night window
from Settings, default 01:00); "Wake now" in the panel or `agents-balancer night --wake <id>` does it
by hand. Sending a session to Night while the window is open is refused: it would wake at once.

    agents-balancer night <session-id>        # freeze until the night window starts
    agents-balancer night --wake <session-id>
    agents-balancer night --list
"""
from __future__ import annotations

import json
import time


def next_night(cfg: dict, now: float | None = None) -> tuple[float | None, bool]:
    """(timestamp of the next night start, whether the night window is open right now)."""
    from . import priorities
    prefs = priorities.away_prefs(cfg)
    start = priorities._minutes(prefs.get("night_from", ""))
    if start is None:
        return None, False
    now = time.time() if now is None else now
    inside = priorities.in_night({**prefs, "night": True}, now)
    t = time.localtime(now)
    base = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    for day in range(3):  # DST-safe: rebuild the date instead of adding 86400
        lt = time.localtime(base + day * 86400 + 3 * 3600)
        cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, start // 60, start % 60, 0, 0, 0, -1))
        if cand > now:
            return cand, inside
    return None, inside


def _key(s) -> str:
    return f"{s.harness}:{s.id}"


def asleep(q_state: dict) -> dict:
    """session key -> {"until", "since", "pids"} for sessions sent to Night."""
    out: dict = {}
    for pid, info in (q_state.get("paused") or {}).items():
        if not info.get("night"):
            continue
        e = out.setdefault(info.get("session") or "", {"until": info["night"], "since": info.get("since"), "pids": []})
        e["pids"].append(int(pid))
    return out


def send(cfg: dict, harness: str, session_id: str, *, now: float | None = None, signal_fn=None) -> dict:
    from . import actions, metrics
    from .slots import Queue
    now = time.time() if now is None else now
    until, inside = next_night(cfg, now)
    if inside:
        return {"ok": False, "message": "it is night already: the session would wake at once"}
    if until is None:
        return {"ok": False, "message": "set the night window in Settings first"}
    s = actions._find_session(cfg, harness, session_id)
    if s is None:
        return {"ok": False, "message": "session is not running"}
    procs = metrics.process_table()
    if s.harness == "hermes" and not s.pids:
        return {"ok": False, "message": "Hermes shares one runtime across chats and this session has no local subprocesses to freeze"}
    if not s.pids:
        return {"ok": False, "message": "session is not running"}
    if s.harness in ("antigravity", "hermes") and any(
            "Antigravity.app" in (p.command or "") or "Hermes.app" in (p.command or "")
            or "gateway" in (p.command or "")
            for pid in s.pids if (p := procs.get(pid))):
        return {"ok": False, "message": f"{s.harness.capitalize()} shares one app runtime across all chats and cannot freeze a single chat"}
    pids: list[int] = []
    for pid in s.pids:
        pids += [pid] + [d for d in metrics.descendants(procs, pid) if d not in pids]
    pids = list(dict.fromkeys(pids))
    q = Queue(cfg)
    for pid in pids:
        p = procs.get(pid)
        q.mark_paused(pid, {"since": now, "manual": True, "night": until, "session": _key(s),
                            "command": (getattr(p, "command", "") or "")[:200]})
    (signal_fn or actions._tree_signal)(list(s.pids), resume=False)
    q.log("night-send", session=_key(s), until=until, pids=len(pids))
    return {"ok": True, "message": f"asleep until {time.strftime('%H:%M', time.localtime(until))}",
            "until": until, "pids": pids}


def wake(cfg: dict, harness: str, session_id: str, *, reason: str = "user", signal_fn=None) -> dict:
    from . import actions
    from .slots import Queue
    q = Queue(cfg)
    st = q.read()
    keys = [k for k in asleep(st) if k == f"{harness}:{session_id}" or (not harness and k.endswith(":" + session_id))]
    if not keys:
        return {"ok": False, "message": "this session is not asleep"}
    woken = 0
    for k in keys:
        pids = asleep(st)[k]["pids"]
        (signal_fn or actions._tree_signal)(pids, resume=True)
        for pid in pids:
            q.unmark_paused(pid)
        woken += 1
        q.log("night-wake", session=k, reason=reason)
    return {"ok": True, "message": "awake", "sessions": woken}


def tick(cfg: dict, now: float | None = None, signal_fn=None) -> list[str]:
    """Wake every session whose time has come (also after the Mac slept through the night)."""
    from .slots import Queue
    now = time.time() if now is None else now
    due = [k for k, e in asleep(Queue(cfg).read()).items() if e["until"] <= now]
    for k in due:
        h, _, sid = k.partition(":")
        wake(cfg, h, sid, reason="night", signal_fn=signal_fn)
    return due


# ---------------- CLI ----------------
def cmd_night(args, cfg) -> int:
    from .slots import Queue
    if args.list or not (args.id or args.wake):
        rows = asleep(Queue(cfg).read())
        until, inside = next_night(cfg)
        if args.json:
            print(json.dumps({"asleep": rows, "next_night": until, "night_now": inside}, indent=2))
            return 0
        if not rows:
            print("No session is asleep.")
        for k, e in rows.items():
            print(f"{k}  until {time.strftime('%a %H:%M', time.localtime(e['until']))}  ({len(e['pids'])} processes)")
        return 0
    if args.wake:
        r = wake(cfg, "", args.wake)
    else:
        r = send(cfg, "", args.id)
    print(json.dumps(r) if args.json else r["message"])
    return 0 if r["ok"] else 1


def register(sub) -> None:
    p = sub.add_parser("night", help="freeze a session until the night window starts, or wake it")
    p.add_argument("id", nargs="?", help="session id to send to Night")
    p.add_argument("--wake", metavar="ID", help="wake a session now")
    p.add_argument("--list", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_night)
