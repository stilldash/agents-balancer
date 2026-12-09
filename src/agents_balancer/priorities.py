"""Priorities, project order and "while you're away".

Levels, highest first: high > normal > low > later (`night` is the old name of `later`).
- The queue orders waiters by level, then by the user's project order (drag and drop in the panel),
  then by arrival (FIFO with backfill).
- `later` work waits until you are away: the screen is locked or you have been idle for a while
  (macOS), it is inside the night window you set (off by default), or away mode is forced on.
- The watchdog pauses lower levels first and renices live agent trees to their level.

Where a level comes from, first match wins:
  manual override for the session > lease > project > harness  (state: <home>/priorities.json)
  > the first matching [[priorities.rules]] entry in the config > priorities.default.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import config as cfgmod

LEVELS = ("high", "normal", "low", "later")
ALIASES = {"night": "later"}
ACCEPTED = LEVELS + tuple(ALIASES)
RANK = {lvl: i for i, lvl in enumerate(LEVELS)}
TARGET_KINDS = ("session", "lease", "project", "harness")
AWAY_DEFAULTS = {"on_lock": True, "idle_min": 15, "notify": True, "run_when_idle": False,
                 "night": False, "night_from": "01:00", "night_to": "07:00"}
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _minutes(hhmm: str) -> int | None:
    m = _HHMM.match(str(hhmm).strip())
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def in_night(prefs: dict, now: float | None = None) -> bool:
    """Inside the night window (local time). The window may cross midnight; from == to is all day."""
    if not prefs.get("night"):
        return False
    a, b = _minutes(prefs.get("night_from", "")), _minutes(prefs.get("night_to", ""))
    if a is None or b is None:
        return False
    t = time.localtime(now if now is not None else time.time())
    m = t.tm_hour * 60 + t.tm_min
    if a == b:
        return True
    return a <= m < b if a < b else (m >= a or m < b)


def normalize(level: str | None) -> str:
    level = ALIASES.get(level or "normal", level or "normal")
    return level if level in RANK else "normal"


def rank(level: str | None) -> int:
    return RANK[normalize(level)]


# ---------------- state ----------------
def _path() -> Path:
    return cfgmod.home() / "priorities.json"


def load_state() -> dict:
    try:
        st = json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        st = {}
    st.setdefault("overrides", {})
    if "away_override" not in st:
        st["away_override"] = st.pop("night_override", None)
    st.setdefault("order", [])
    st.setdefault("away_prefs", {})
    st.setdefault("away", {"since": None, "last_start": None, "last_end": None})
    return st


def _save(st: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _check_target(target: str) -> str | None:
    kind = target.split(":", 1)[0]
    if kind not in TARGET_KINDS or ":" not in target or not target.split(":", 1)[1]:
        return f"target must look like {' | '.join(k + ':<name>' for k in TARGET_KINDS)}"
    return None


def set_override(cfg: dict, target: str, level: str) -> dict:
    if level not in ACCEPTED:
        return {"ok": False, "message": f"level must be one of {', '.join(LEVELS)}"}
    level = normalize(level)
    err = _check_target(target)
    if err:
        return {"ok": False, "message": err}
    st = load_state()
    st["overrides"][target] = {"level": level, "set_at": time.time()}
    _save(st)
    return {"ok": True, "message": f"{target} -> {level}"}


def clear_override(cfg: dict, target: str) -> dict:
    st = load_state()
    ok = st["overrides"].pop(target, None) is not None
    _save(st)
    return {"ok": ok, "message": f"cleared {target}" if ok else f"no override for {target}"}


def set_away_override(cfg: dict, on: bool | None) -> dict:
    st = load_state()
    st["away_override"] = on
    _save(st)
    word = {True: "forced on", False: "forced off", None: "following the screen lock and idle time"}[on]
    return {"ok": True, "message": f"away mode {word}"}


def set_order(cfg: dict, projects: list) -> dict:
    """Project order from the panel, most important first. Ties inside a level follow it."""
    names = [str(p) for p in projects if str(p)]
    st = load_state()
    st["order"] = list(dict.fromkeys(names))
    _save(st)
    return {"ok": True, "message": "order saved"}


def order_index(project: str | None, state: dict | None = None) -> int:
    order = (state or load_state())["order"]
    return order.index(project) if project in order else len(order)


def away_prefs(cfg: dict, state: dict | None = None) -> dict:
    prefs = dict(AWAY_DEFAULTS)
    prefs.update(cfg.get("away") or {})
    prefs.update((state or load_state())["away_prefs"])
    return prefs


def set_away_prefs(cfg: dict, **changes) -> dict:
    st = load_state()
    for k, v in changes.items():
        if k not in AWAY_DEFAULTS or v is None:
            continue
        if k == "idle_min":
            st["away_prefs"][k] = max(0, int(v))
        elif k in ("night_from", "night_to"):
            if _minutes(v) is None:
                return {"ok": False, "message": f"{k} must be HH:MM, got {v!r}"}
            h, m = divmod(_minutes(v), 60)
            st["away_prefs"][k] = f"{h:02d}:{m:02d}"
        else:
            st["away_prefs"][k] = bool(v)
    _save(st)
    return {"ok": True, "message": "saved", "away": away_prefs(cfg, st)}


# ---------------- presence (macOS) ----------------
_probe_cache: dict = {"t": 0.0, "v": (False, 0.0)}


def _ioreg(*args: str) -> str:
    try:
        return subprocess.run(["ioreg", *args], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def presence(max_age_s: float = 5.0) -> tuple[bool, float]:
    """(screen locked, seconds since the last keyboard or mouse input). Off macOS: (False, 0)."""
    if os.environ.get("AGENTS_BALANCER_FAKE_PRESENCE"):
        locked, idle = os.environ["AGENTS_BALANCER_FAKE_PRESENCE"].split(",")
        return locked == "1", float(idle)
    if sys.platform != "darwin":
        return False, 0.0
    now = time.monotonic()
    if now - _probe_cache["t"] < max_age_s:
        return _probe_cache["v"]
    locked = "CGSSessionScreenIsLocked\" = Yes" in _ioreg("-n", "Root", "-d1")
    m = re.search(r'"HIDIdleTime" = (\d+)', _ioreg("-c", "IOHIDSystem", "-d4"))
    idle = int(m.group(1)) / 1e9 if m else 0.0
    _probe_cache.update(t=now, v=(locked, idle))
    return locked, idle


def away_active(cfg: dict, now: float | None = None) -> bool:
    st = load_state()
    ov = st["away_override"]
    if ov is not None:
        on = bool(ov)
    else:
        prefs = away_prefs(cfg, st)
        locked, idle = presence()
        on = (bool(prefs["on_lock"] and locked) or bool(prefs["idle_min"] and idle >= prefs["idle_min"] * 60)
              or in_night(prefs, now))
    _note_transition(st, on, now or time.time())
    return on


def _note_transition(st: dict, on: bool, now: float) -> None:
    a = st["away"]
    if on and not a.get("since"):
        a["since"] = a["last_start"] = now
    elif not on and a.get("since"):
        a["since"], a["last_end"] = None, now
    else:
        return
    _save(st)
    log_event("away-start" if on else "away-end", now)


def log_event(event: str, t: float) -> None:
    """Record an away transition in events.log, so the day view can shade the time you were away."""
    try:
        p = cfgmod.home() / "events.log"
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(t, 2), "event": event}) + "\n")
    except OSError:
        pass


def away_status(cfg: dict) -> dict:
    active = away_active(cfg)
    st = load_state()
    locked, idle = presence()
    return {"active": active, "override": st["away_override"], **away_prefs(cfg, st),
            "locked": locked, "idle_s": round(idle), "since": st["away"].get("since"),
            "last_start": st["away"].get("last_start"), "last_end": st["away"].get("last_end")}


# ---------------- resolution ----------------
def _rule_matches(rule: dict, ctx: dict) -> bool:
    for key in ("harness", "project", "session"):
        pat = rule.get(key)
        if pat is not None and not fnmatch.fnmatch(str(ctx.get(key) or ""), pat):
            return False
    if rule.get("cwd") is not None and not fnmatch.fnmatch(str(ctx.get("cwd") or ""), rule["cwd"]):
        return False
    if rule.get("command") is not None and not re.search(rule["command"], str(ctx.get("command") or "")):
        return False
    return any(k in rule for k in ("harness", "project", "session", "cwd", "command"))


def level_for(cfg: dict, *, harness: str | None = None, session: str | None = None, project: str | None = None,
              cwd: str | None = None, command: str | None = None, lease: str | None = None,
              state: dict | None = None) -> str:
    st = state or load_state()
    ov = st["overrides"]
    if project is None and cwd:
        project = os.path.basename(cwd.rstrip("/\\")) or None
    for target in (f"session:{session}" if session else None, f"lease:{lease}" if lease else None,
                   f"project:{project}" if project else None, f"harness:{harness}" if harness else None):
        if target and target in ov:
            return normalize(ov[target]["level"])
    pcfg = cfg.get("priorities", {})
    ctx = {"harness": harness, "session": session, "project": project, "cwd": cwd, "command": command}
    for rule in pcfg.get("rules", []):
        if _rule_matches(rule, ctx) and rule.get("level") in ACCEPTED:
            return normalize(rule["level"])
    return normalize(pcfg.get("default", "normal"))


def describe(cfg: dict) -> dict:
    st = load_state()
    pcfg = cfg.get("priorities", {})
    return {"levels": list(LEVELS), "default": normalize(pcfg.get("default", "normal")),
            "rules": pcfg.get("rules", []), "overrides": st["overrides"], "order": st["order"]}


# ---------------- CLI ----------------
def _cmd_priority(args, cfg) -> int:
    if args.op in ("set", "clear") and not args.target or args.op == "set" and not args.level:
        print("usage: agents-balancer priority set <target> <level> | clear <target> | list")
        return 2
    if args.op == "set":
        r = set_override(cfg, args.target, args.level)
    elif args.op == "clear":
        r = clear_override(cfg, args.target)
    else:
        d = describe(cfg)
        if args.json:
            print(json.dumps(d, indent=1))
            return 0
        print(f"default: {d['default']}   levels: {' > '.join(d['levels'])}")
        for t, o in sorted(d["overrides"].items()):
            print(f"  override  {t:40s} {o['level']}")
        for r in d["rules"]:
            what = ", ".join(f"{k}={v}" for k, v in r.items() if k != "level")
            print(f"  rule      {what:40s} {r.get('level')}")
        return 0
    print(r["message"])
    return 0 if r["ok"] else 1


def _cmd_away(args, cfg) -> int:
    if args.op in ("on", "off", "auto"):
        r = set_away_override(cfg, {"on": True, "off": False, "auto": None}[args.op])
        print(r["message"])
    s = away_status(cfg)
    if args.op == "status" or args.json:
        if args.json:
            print(json.dumps(s))
        else:
            src = {True: "forced on", False: "forced off", None: "screen lock / idle"}[s["override"]]
            print(f"away mode {'ACTIVE' if s['active'] else 'inactive'} ({src})")
    return 0


def register(sub) -> None:
    p = sub.add_parser("priority", help="set or list priorities (high > normal > low > later)")
    p.add_argument("op", choices=["set", "clear", "list"])
    p.add_argument("target", nargs="?", help="session:<id> | lease:<id> | project:<name> | harness:<name>")
    p.add_argument("level", nargs="?", choices=ACCEPTED)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_priority)
    n = sub.add_parser("away", help="away mode: status, or force on/off/auto")
    n.add_argument("op", nargs="?", default="status", choices=["status", "on", "off", "auto"])
    n.add_argument("--json", action="store_true")
    n.set_defaults(func=_cmd_away)
