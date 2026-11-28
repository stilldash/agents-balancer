"""Priorities and the night window.

Levels, highest first: high > normal > low > night.
- The queue orders waiters by level, then by arrival (FIFO with backfill inside a level).
- `night` work waits for the night window (default 23:00-08:00 local time) or a forced night mode.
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
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import config as cfgmod

LEVELS = ("high", "normal", "low", "night")
RANK = {lvl: i for i, lvl in enumerate(LEVELS)}
TARGET_KINDS = ("session", "lease", "project", "harness")


def rank(level: str | None) -> int:
    return RANK.get(level or "normal", RANK["normal"])


# ---------------- state ----------------
def _path() -> Path:
    return cfgmod.home() / "priorities.json"


def load_state() -> dict:
    try:
        st = json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        st = {}
    st.setdefault("overrides", {})
    st.setdefault("night_override", None)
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
    if level not in LEVELS:
        return {"ok": False, "message": f"level must be one of {', '.join(LEVELS)}"}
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


def set_night_override(cfg: dict, on: bool | None) -> dict:
    st = load_state()
    st["night_override"] = on
    _save(st)
    word = {True: "forced on", False: "forced off", None: "following the window"}[on]
    return {"ok": True, "message": f"night mode {word}"}


# ---------------- night window ----------------
def _hm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


def _in_window(now: datetime, start: str, end: str) -> bool:
    s, e = _hm(start), _hm(end)
    cur = (now.hour, now.minute)
    return (s <= cur < e) if s < e else (cur >= s or cur < e)


def night_active(cfg: dict, now: float | None = None) -> bool:
    ov = load_state()["night_override"]
    if ov is not None:
        return bool(ov)
    n = cfg.get("night", {})
    return _in_window(datetime.fromtimestamp(now or time.time()), n.get("start", "23:00"), n.get("end", "08:00"))


def last_night_start(cfg: dict, now: float | None = None) -> float:
    """Start of the most recent night window that has begun (used by the morning report)."""
    n = cfg.get("night", {})
    h, m = _hm(n.get("start", "23:00"))
    t = datetime.fromtimestamp(now or time.time())
    start = t.replace(hour=h, minute=m, second=0, microsecond=0)
    if start > t:
        start -= timedelta(days=1)
    return start.timestamp()


def night_status(cfg: dict) -> dict:
    n = cfg.get("night", {})
    ov = load_state()["night_override"]
    return {"active": night_active(cfg), "start": n.get("start", "23:00"), "end": n.get("end", "08:00"),
            "override": ov, "run_when_idle": bool(n.get("run_when_idle", False))}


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
            return ov[target]["level"]
    pcfg = cfg.get("priorities", {})
    ctx = {"harness": harness, "session": session, "project": project, "cwd": cwd, "command": command}
    for rule in pcfg.get("rules", []):
        if _rule_matches(rule, ctx) and rule.get("level") in LEVELS:
            return rule["level"]
    lvl = pcfg.get("default", "normal")
    return lvl if lvl in LEVELS else "normal"


def describe(cfg: dict) -> dict:
    st = load_state()
    pcfg = cfg.get("priorities", {})
    return {"levels": list(LEVELS), "default": pcfg.get("default", "normal"), "rules": pcfg.get("rules", []),
            "overrides": st["overrides"]}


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


def _cmd_night(args, cfg) -> int:
    if args.op in ("on", "off", "auto"):
        r = set_night_override(cfg, {"on": True, "off": False, "auto": None}[args.op])
        print(r["message"])
    s = night_status(cfg)
    if args.op == "status" or args.json:
        if args.json:
            print(json.dumps(s))
        else:
            src = {True: "forced on", False: "forced off", None: f"window {s['start']}-{s['end']}"}[s["override"]]
            print(f"night mode {'ACTIVE' if s['active'] else 'inactive'} ({src})")
    return 0


def register(sub) -> None:
    p = sub.add_parser("priority", help="set or list priorities (high > normal > low > night)")
    p.add_argument("op", choices=["set", "clear", "list"])
    p.add_argument("target", nargs="?", help="session:<id> | lease:<id> | project:<name> | harness:<name>")
    p.add_argument("level", nargs="?", choices=LEVELS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_priority)
    n = sub.add_parser("night", help="night window: status, or force on/off/auto")
    n.add_argument("op", nargs="?", default="status", choices=["status", "on", "off", "auto"])
    n.add_argument("--json", action="store_true")
    n.set_defaults(func=_cmd_night)
