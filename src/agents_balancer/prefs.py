"""Per-machine preferences set from the panel (<home>/prefs.json), on top of the config file."""
from __future__ import annotations

import json
import os

from . import config as cfgmod


def _path():
    return cfgmod.home() / "prefs.json"


def load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(**changes) -> dict:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    cur = load()
    cur.update({k: v for k, v in changes.items() if v is not None})
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return cur


def enforce(cfg: dict) -> bool:
    """Whether the watchdog really pauses processes. Off (dry-run) unless the user turned it on."""
    pref = load().get("enforce")
    return bool(cfg["general"].get("enforce")) if pref is None else bool(pref)


def set_enforce(cfg: dict, on: bool) -> dict:
    save(enforce=bool(on))
    return {"ok": True, "message": "the watchdog now pauses heavy work when memory runs out" if on
            else "the watchdog only records what it would do"}
