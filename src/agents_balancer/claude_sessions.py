"""Free the memory of idle Claude Code sessions without losing them.

A Claude Code session started by the Claude desktop app is a `claude --output-format stream-json ...`
process. Ending it (SIGTERM) frees its memory and that of its MCP servers. The app keeps the session in
its sidebar, with its section and pin, and starts the process again with `--resume` when the session is
opened or gets a message, so the conversation carries on. A session started in a terminal has no such
owner: ending it closes the terminal UI, so it is freed only on an explicit request.

Nothing is freed automatically unless `claude_sessions.auto_unload` is on. A session is never freed while
its turn is open (it works or waits for an answer), while it has background work (a heavy child process,
queued work), or, automatically, while it is pinned or was on screen moments ago.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import signal
import sys
import time
from pathlib import Path


# The desktop app's own copy of Claude Code, talking stream-json to the app.
DESKTOP_RX = re.compile(r"[/\\]Claude[/\\]claude-code[^/\\]*[/\\].*\bclaude(\.exe)?\s.*--output-format[ =]stream-json")

DEFAULTS = {
    "auto_unload": False,              # free idle sessions without asking
    "idle_minutes": 60,                # how long a session must be quiet before it is freed automatically
    "only_under_memory_pressure": True,  # automatically only while memory is short
    "pressure_free_pct": 20,           # "short": less than this much memory available
    "include_pinned": False,           # pinned sessions are freed automatically only with this on
    "protect_focused_minutes": 10,     # a session looked at this recently counts as on screen
    "allow": [],                       # if set, only sessions whose folder or title matches are freed automatically
    "deny": [],                        # never freed automatically: folder or title patterns (glob or substring)
    "max_per_pass": 3,                 # at most this many per automatic pass, longest idle first
    "cooldown_seconds": 120,           # between automatic passes
}

REASONS = {
    "working": "its turn is open: it works or waits for you",
    "background": "it has background work running",
    "queued": "it holds or waits for a heavy slot",
    "on_screen": "it was on screen moments ago",
    "pinned": "it is pinned",
    "not_idle": "it was active recently",
    "denied": "it matches the never-free list",
    "not_allowed": "it is not in the only-free list",
    "terminal": "it runs in a terminal, so freeing it closes that terminal",
    "not_live": "it is not running",
}


def settings(cfg: dict) -> dict:
    """Defaults, then the config file's [claude_sessions], then what the panel saved."""
    out = dict(DEFAULTS)
    out.update(cfg.get("claude_sessions") or {})
    try:
        from . import prefs
        out.update(prefs.load().get("claude_sessions") or {})
    except Exception:  # noqa: BLE001 - bad prefs must not break the watchdog
        pass
    for k in ("allow", "deny"):
        v = out.get(k) or []
        out[k] = [x.strip() for x in (v.split(",") if isinstance(v, str) else v) if str(x).strip()]
    return out


def save_settings(cfg: dict, **changes) -> dict:
    from . import prefs
    cur = dict(prefs.load().get("claude_sessions") or {})
    for k, v in changes.items():
        if k in DEFAULTS and v is not None:
            cur[k] = type(DEFAULTS[k])(v) if not isinstance(DEFAULTS[k], list) else v
    prefs.save(claude_sessions=cur)
    return {"ok": True, "message": "Session settings saved", "settings": settings(cfg)}


# ---------------- the desktop app's session records ----------------

def sessions_dir() -> Path:
    env = os.environ.get("AGENTS_BALANCER_CLAUDE_DESKTOP_DIR")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Claude"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home())) / "Claude"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Claude"
    return base / "claude-code-sessions"


_META_CACHE: dict[str, tuple[float, dict]] = {}
_DESKTOP_PID: dict[int, bool] = {}  # a pid's command line does not change


def desktop_meta(root: Path | None = None) -> dict[str, dict]:
    """Claude Code session id -> what the desktop app knows: its own id, title, pin, last focus."""
    root = root or sessions_dir()
    out: dict[str, dict] = {}
    try:
        files = list(root.glob("*/*/local_*.json"))
    except OSError:
        return out
    seen = set()
    for f in files:
        key = str(f)
        seen.add(key)
        try:
            mt = f.stat().st_mtime
        except OSError:
            continue
        hit = _META_CACHE.get(key)
        if not hit or hit[0] != mt:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            ms = lambda v: (v / 1000.0) if isinstance(v, (int, float)) and v > 1e11 else v  # noqa: E731
            meta = {"app_id": d.get("sessionId"), "title": d.get("title"), "cwd": d.get("cwd"),
                    "pinned": bool(d.get("isStarred")), "archived": bool(d.get("isArchived")),
                    "focused_at": ms(d.get("lastFocusedAt")), "app_active_at": ms(d.get("lastActivityAt")),
                    "ids": [x for x in [d.get("cliSessionId"), d.get("lastAssistantCliSessionId"),
                                        *(d.get("priorCliSessionIds") or [])] if isinstance(x, str)]}
            hit = (mt, meta)
            _META_CACHE[key] = hit
        for cid in hit[1]["ids"]:
            out.setdefault(cid, hit[1])
    for k in list(_META_CACHE):
        if k not in seen:
            del _META_CACHE[k]
    return out


# ---------------- which sessions can be freed ----------------

def _matches(patterns: list[str], *texts) -> bool:
    for p in patterns:
        pl = p.lower()
        for t in texts:
            t = (t or "").lower()
            if t and (pl in t or fnmatch.fnmatch(t, pl)):
                return True
    return False


def annotate(cfg: dict, sessions: list[dict], procs: dict | None = None, now: float | None = None,
             meta: dict | None = None) -> list[dict]:
    """Add to each live Claude Code session: `desktop`, `pinned`, `focused_at`, `app_id` and, for one that
    can't be freed right now, `unload_block` (a reason key; manual requests skip the automatic-only ones)."""
    from . import metrics
    now = now or time.time()
    st = settings(cfg)
    meta = desktop_meta() if meta is None else meta
    for s in sessions:
        if s.get("harness") != "claude-code":
            continue
        m = meta.get(str(s.get("id"))) or {}
        pid = (s.get("pids") or [0])[0]
        if pid and pid not in _DESKTOP_PID:
            if procs is None:
                procs = metrics.process_table()
            top = procs.get(pid)
            _DESKTOP_PID[pid] = bool(top and DESKTOP_RX.search(top.command or ""))
        s["desktop"] = bool(pid and _DESKTOP_PID.get(pid))
        s["pinned"] = bool(m.get("pinned"))
        s["focused_at"] = m.get("focused_at")
        s["app_id"] = m.get("app_id")
        if m.get("title") and s["desktop"]:
            s["title"] = m["title"]
        s["unload_block"], s["unload_auto_block"] = block_reasons(s, st, now)
    return sessions


def block_reasons(s: dict, st: dict, now: float) -> tuple[str | None, str | None]:
    """(why even a manual request can't free it, why the automatic pass leaves it), None when it can."""
    if not s.get("live") or not s.get("pids"):
        return "not_live", "not_live"
    if s.get("working") or s.get("working_since") is not None or s.get("in_turn"):
        return "working", "working"
    if s.get("heavy"):
        return "background", "background"
    if s.get("queued"):
        return "queued", "queued"
    if not s.get("desktop"):
        return None, "terminal"  # a terminal session goes only when the user asks
    idle_s = now - max(s.get("last_active") or 0, s.get("focused_at") or 0)
    if s.get("focused_at") and now - s["focused_at"] < float(st["protect_focused_minutes"]) * 60:
        return None, "on_screen"
    if s.get("pinned") and not st["include_pinned"]:
        return None, "pinned"
    if _matches(st["deny"], s.get("cwd"), s.get("title"), s.get("project")):
        return None, "denied"
    if st["allow"] and not _matches(st["allow"], s.get("cwd"), s.get("title"), s.get("project")):
        return None, "not_allowed"
    if idle_s < float(st["idle_minutes"]) * 60:
        return None, "not_idle"
    return None, None


def current(cfg: dict) -> list[dict]:
    """Live Claude Code sessions with their turn, queue and freeing state, measured now."""
    from . import api, harnesses, metrics
    procs = metrics.process_table()
    now = time.time()
    q = api.queue(cfg)
    ss = [s.to_dict() for s in harnesses.sessions(cfg, since_s=7 * 86400, live_only=True, procs=procs)]
    ss = [s for s in api.mark_working(q, ss, now) if s.get("harness") == "claude-code"]
    return annotate(cfg, queue_flags(q, ss), procs=procs, now=now)


def queue_flags(q: dict, ss: list[dict]) -> list[dict]:
    """Mark sessions with an open turn or work in the queue (both keep a session from being freed)."""
    turns = {str(k).split(":", 1)[-1] for k in (q.get("turns") or {})}
    queued = {str(it.get("session") or "").split(":", 1)[-1] for it in (q.get("running") or []) + (q.get("waiting") or [])}
    for s in ss:
        s["in_turn"] = s.get("id") in turns
        s["queued"] = s.get("id") in queued
    return ss


# ---------------- freeing ----------------

def _end(pid: int, wait_s: float = 6.0) -> bool:
    from . import metrics
    try:
        os.kill(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        return not metrics.pid_alive(pid)
    end = time.time() + wait_s
    while time.time() < end:
        if not metrics.pid_alive(pid):
            return True
        time.sleep(0.2)
    return not metrics.pid_alive(pid)


def unload(cfg: dict, ids: list[str] | None = None, *, auto: bool = False, dry_run: bool = False,
           sessions: list[dict] | None = None, limit: int | None = None, end=_end) -> dict:
    """Free the given sessions (ids: Claude Code or desktop-app ids). Without ids, every session that
    qualifies for the automatic pass. A manual request skips the automatic-only checks (pin, on screen,
    idle time, lists) but never frees a session that works or has background work."""
    want = {str(x) for x in ids} if ids else None
    ss = current(cfg) if sessions is None else sessions
    done, skipped, freed = [], [], 0.0
    cands = []
    for s in ss:
        if want is not None and not ({str(s.get("id")), str(s.get("app_id"))} & want):
            continue
        hard, soft = s.get("unload_block"), s.get("unload_auto_block")
        why = hard or (soft if (auto or want is None) else None)
        if why:
            if want is not None:
                skipped.append({"id": s.get("id"), "title": s.get("title"), "reason": why, "why": REASONS[why]})
            continue
        cands.append(s)
    cands.sort(key=lambda s: (s.get("last_active") or 0, -(s.get("mem_mb") or 0)))
    if limit is not None:
        cands = cands[:limit]
    log = None
    if not dry_run:
        from .slots import Queue
        log = Queue(cfg).log
    for s in cands:
        pid = int(s["pids"][0])
        ok = True if dry_run else end(pid)
        row = {"id": s.get("id"), "app_id": s.get("app_id"), "title": s.get("title"), "pid": pid,
               "mem_mb": round(s.get("mem_mb") or 0), "desktop": s.get("desktop")}
        if ok:
            done.append(row)
            freed += s.get("mem_mb") or 0
            if log:
                log("session_unload", session=s.get("id"), app_id=s.get("app_id"), title=s.get("title"),
                    mem_mb=row["mem_mb"], auto=auto)
        else:
            skipped.append({**row, "reason": "still_running", "why": "it did not exit in time"})
    n = len(done)
    verb = "Would free" if dry_run else "Freed"
    msg = (f"{verb} {n} session{'s' if n != 1 else ''}, about {freed / 1024:.1f} GB" if n
           else "No session can be freed right now")
    if skipped and not n:
        msg += ": " + "; ".join(f"{x.get('title') or x['id']}: {x['why']}" for x in skipped[:3])
    return {"ok": bool(n), "message": msg, "unloaded": done, "skipped": skipped, "freed_mb": round(freed)}


_last_auto = {"t": 0.0}


def auto_tick(cfg: dict, free_pct: float | None, now: float | None = None, **kw) -> dict | None:
    """The watchdog's automatic pass: only when turned on, and by default only while memory is short."""
    st = settings(cfg)
    if not st["auto_unload"]:
        return None
    now = now or time.time()
    if now - _last_auto["t"] < float(st["cooldown_seconds"]):
        return None
    if st["only_under_memory_pressure"] and (free_pct is None or free_pct >= float(st["pressure_free_pct"])):
        return None
    _last_auto["t"] = now
    res = unload(cfg, None, auto=True, limit=int(st["max_per_pass"]), **kw)
    return res if res["unloaded"] else None


# ---------------- CLI ----------------

def cmd_unload(args, cfg) -> int:
    from .harnesses.cli import ago, table
    if args.list or not (args.ids or args.idle_auto):
        ss = current(cfg)
        if args.json:
            print(json.dumps(ss, indent=1, default=str))
            return 0
        now = time.time()
        rows = [[(s.get("title") or s.get("project") or s["id"])[:40], "app" if s.get("desktop") else "terminal",
                 f"{(s.get('mem_mb') or 0):.0f}M", ago(s.get("last_active"), now), "pin" if s.get("pinned") else "",
                 "yes" if not s.get("unload_block") else "no: " + REASONS[s["unload_block"]],
                 "yes" if not s.get("unload_auto_block") else REASONS[s["unload_auto_block"]]] for s in ss]
        print(table(rows, ["session", "where", "mem", "last active", "", "free now", "automatic pass"]))
        return 0
    res = unload(cfg, args.ids or None, auto=bool(args.idle_auto), dry_run=args.dry_run)
    print(json.dumps(res, indent=1) if args.json else res["message"])
    for x in res["skipped"] if not args.json else []:
        print(f"  skipped {x.get('title') or x['id']}: {x['why']}")
    return 0 if res["ok"] or args.dry_run else 1


def register(sub) -> None:
    u = sub.add_parser("unload", help="free the memory of idle Claude Code sessions (the app reopens them)")
    u.add_argument("ids", nargs="*", help="session ids (Claude Code or desktop app) to free")
    u.add_argument("--list", action="store_true", help="show live sessions and whether they can be freed")
    u.add_argument("--auto", dest="idle_auto", action="store_true",
                   help="free what the automatic pass would (idle, not pinned, not on screen)")
    u.add_argument("--dry-run", action="store_true")
    u.add_argument("--json", action="store_true")
    u.set_defaults(func=cmd_unload)
