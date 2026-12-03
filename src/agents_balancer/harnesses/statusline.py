"""Claude Code statusline tap: `agents-balancer statusline` as (or in front of) the status line command.

Claude Code pipes a JSON object to the status line command on every refresh. Its `rate_limits`
(five_hour, seven_day, ...: used_percentage, resets_at) are the only local source of the
subscription limits, so we store them in <home>/limits/claude-code.json, then print either the
output of `[harnesses.claude-code] statusline_chain` (the user's previous status line, fed the same
stdin) or a short default. This must stay fast and must never fail loudly.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .base import LimitInfo
from .common import atomic_write_json, parse_ts

WINDOWS = {"five_hour": ("5h", 300), "seven_day": ("weekly", 10080), "seven_day_opus": ("weekly-opus", 10080),
           "seven_day_sonnet": ("weekly-sonnet", 10080), "seven_day_oauth_apps": ("weekly-apps", 10080)}
SHORT = {"five_hour": "5h", "seven_day": "7d"}
MAX_SESSIONS = 50


def store_path() -> Path:
    from .. import config
    return config.home() / "limits" / "claude-code.json"


def _load(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _pct(w: dict):
    for k in ("used_percentage", "used_percent", "utilization", "used_pct"):
        v = w.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    return None


def record(data: dict, path: Path | None = None, now: float | None = None) -> dict:
    """Merge one statusline payload into the store; returns the new store."""
    path = path or store_path()
    now = now or time.time()
    st = _load(path)
    rl = data.get("rate_limits")
    if isinstance(rl, dict):
        windows = {}
        for name, w in rl.items():
            if not isinstance(w, dict):
                continue
            windows[name] = {"used_pct": _pct(w), "resets_at": parse_ts(w.get("resets_at")),
                             "window_minutes": WINDOWS.get(name, (None, w.get("window_minutes")))[1]}
        if windows:
            st["windows"] = windows
            st["limits_observed_at"] = now
    sid = data.get("session_id")
    if isinstance(sid, str) and sid:
        model = data.get("model") if isinstance(data.get("model"), dict) else {}
        cost = data.get("cost") if isinstance(data.get("cost"), dict) else {}
        sessions = st.get("sessions") if isinstance(st.get("sessions"), dict) else {}
        sessions[sid] = {"model": model.get("id") or model.get("display_name"),
                         "cost_usd": cost.get("total_cost_usd"), "observed_at": now}
        if len(sessions) > MAX_SESSIONS:
            keep = sorted(sessions.items(), key=lambda kv: kv[1].get("observed_at") or 0)[-MAX_SESSIONS:]
            sessions = dict(keep)
        st["sessions"] = sessions
    st["observed_at"] = now
    atomic_write_json(path, st)
    return st


def limits(path: Path | None = None, now: float | None = None) -> list[LimitInfo]:
    now = now or time.time()
    st = _load(path or store_path())
    out = []
    observed = st.get("limits_observed_at") or st.get("observed_at") or 0
    for name, w in (st.get("windows") or {}).items():
        if not isinstance(w, dict):
            continue
        resets = w.get("resets_at")
        if isinstance(resets, (int, float)) and resets < now:
            continue  # the window rolled over since we saw it
        label, minutes = WINDOWS.get(name, (name, w.get("window_minutes")))
        out.append(LimitInfo(harness="claude-code", name=label, used_pct=w.get("used_pct"), resets_at=resets,
                             window_minutes=minutes, plan=None, source="claude-statusline", observed_at=observed))
    return out


def queue_waiting() -> int:
    from .. import config
    try:
        with open(config.home() / "state.json", encoding="utf-8") as f:
            st = json.load(f)
        return len(st.get("waiters") or {})
    except (OSError, ValueError, AttributeError):
        return 0


def default_line(st: dict, now: float | None = None) -> str:
    now = now or time.time()
    parts = []
    for name, label in SHORT.items():
        w = (st.get("windows") or {}).get(name)
        if isinstance(w, dict) and w.get("used_pct") is not None:
            if isinstance(w.get("resets_at"), (int, float)) and w["resets_at"] < now:
                continue
            parts.append(f"{label} {w['used_pct']:.0f}%")
    n = queue_waiting()
    if n:
        parts.append(f"queue {n} waiting")
    return " · ".join(parts) if parts else "agents-balancer"


def run(cfg: dict, stdin=None, stdout=None, chain: str | None = None) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout
    try:
        raw = stdin.read()
    except Exception:
        raw = b""
    st: dict = {}
    try:
        data = json.loads(raw or b"{}")
        if isinstance(data, dict):
            st = record(data)
    except Exception:
        pass
    h = cfg.get("harnesses") if isinstance(cfg.get("harnesses"), dict) else {}
    cc = h.get("claude-code") if isinstance(h.get("claude-code"), dict) else {}
    chain = chain or cc.get("statusline_chain")
    if isinstance(chain, str) and chain.strip():
        try:
            r = subprocess.run(chain, shell=True, input=raw, capture_output=True, timeout=10,
                               env=dict(os.environ, AGENTS_BALANCER_STATUSLINE="1"))
            stdout.write(r.stdout.decode("utf-8", "replace"))
            stdout.flush()
            return 0
        except Exception:
            pass
    try:
        stdout.write(default_line(st) + "\n")
        stdout.flush()
    except Exception:
        pass
    return 0
