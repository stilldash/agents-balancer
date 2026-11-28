"""Agent harness discovery: sessions on disk, live processes, usage and limits.

Public API (docs/architecture.md): detect(), sessions(cfg, since_s, live_only), limits(cfg),
usage(cfg, since_s), deep_scan(roots). Everything here only reads agent data.
"""
from __future__ import annotations

import time

from .base import LimitInfo, SessionInfo
from .common import Ctx, Index, iso_day


def _cfg(cfg: dict | None) -> dict:
    return cfg if isinstance(cfg, dict) else {}


def detect(cfg: dict | None = None, procs: dict | None = None) -> list[dict]:
    """One dict per known harness: name, installed, data_dirs, binary, sessions_count, experimental."""
    from .orca import ADAPTER as ORCA
    from .registry import ADAPTERS
    out = []
    for a in ADAPTERS:
        try:
            out.append(ORCA.detect(_cfg(cfg), procs=procs) if a is ORCA else a.detect(_cfg(cfg)))
        except Exception as e:  # never let one harness break the listing
            out.append({"name": a.name, "installed": False, "data_dirs": [], "binary": None,
                        "sessions_count": 0, "experimental": a.experimental, "error": str(e)[:200]})
    return out


def _scan(cfg: dict, ctx: Ctx, skip: tuple[str, ...] = ()) -> list[tuple[SessionInfo, dict]]:
    from .registry import ADAPTERS
    out: list[tuple[SessionInfo, dict]] = []
    late = []
    for a in ADAPTERS:
        if a.name in skip:
            continue
        if a.name == "aider":  # needs the project dirs the others found
            late.append(a)
            continue
        try:
            out += a.scan(ctx)
        except Exception:
            continue
    ctx.hint_dirs |= {s.cwd for s, _ in out if s.cwd}
    for a in late:
        try:
            out += a.scan(ctx)
        except Exception:
            continue
    return out


def sessions(cfg: dict, since_s: float = 7 * 86400, live_only: bool = False, *, procs: dict | None = None,
             cwd_fn=None, index: Index | None = None, now: float | None = None) -> list[SessionInfo]:
    """Sessions active within since_s plus every session with a live process, newest first.
    `procs`, `cwd_fn` and `index` are for tests (a fake process table, cwd lookup and cache)."""
    from . import live
    cfg = _cfg(cfg)
    now = now or time.time()
    own_index = index is None
    index = index or Index.default()
    try:
        lives = live.find(cfg, procs=procs, cwd_fn=cwd_fn, now=now)
    except Exception:
        lives = []
    force = {i for lp in lives for i in lp.ids}
    ctx = Ctx(cfg, index, now - since_s, now, force_ids=force, hint_dirs={lp.cwd for lp in lives if lp.cwd})
    found = [s for s, _ in _scan(cfg, ctx)]
    if own_index:
        index.save()
    live.attach(found, lives, now)
    cutoff = now - since_s
    out = [s for s in found if s.live or (s.last_active or 0) >= cutoff]
    if live_only:
        out = [s for s in out if s.live]
    out.sort(key=lambda s: (not s.live, -(s.last_active or 0)))
    return out


def limits(cfg: dict | None = None, now: float | None = None) -> list[LimitInfo]:
    """Subscription windows still in force: Codex from its logs, Claude Code from the statusline tap."""
    from .registry import ADAPTERS
    out: list[LimitInfo] = []
    for a in ADAPTERS:
        try:
            out += a.limits(_cfg(cfg))
        except Exception:
            continue
    now = now or time.time()
    return [x for x in out if x.resets_at is None or x.resets_at >= now]


def _row() -> dict:
    return {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0, "total": 0, "cost": 0.0}


def _add(row: dict, vals: list) -> None:
    v = list(vals) + [0] * (5 - len(vals))
    row["in"] += int(v[0])
    row["out"] += int(v[1])
    row["cache_read"] += int(v[2])
    row["cache_write"] += int(v[3])
    row["total"] += int(v[0]) + int(v[1]) + int(v[2]) + int(v[3])
    row["cost"] = round(row["cost"] + float(v[4] or 0), 6)


BLOCK_S = 5 * 3600


def claude_blocks(hours: dict[int, dict[str, list]], now: float) -> list[dict]:
    """ccusage-style 5 h billing blocks: a block starts at the hour of its first message and lasts 5 h;
    the next message after that starts a new block."""
    blocks: list[dict] = []
    cur = None
    for h in sorted(hours):
        if cur is None or h >= cur["start"] + BLOCK_S:
            cur = {"start": h, "end": h + BLOCK_S, "models": set(), **_row()}
            blocks.append(cur)
        for model, vals in hours[h].items():
            _add(cur, vals)
            cur["models"].add(model)
        cur["last"] = h
    for b in blocks:
        b["models"] = sorted(b["models"])
        b["active"] = b["start"] <= now < b["end"]
        b.pop("last", None)
    return blocks


def usage(cfg: dict, since_s: float = 86400, *, index: Index | None = None, now: float | None = None) -> dict:
    """Tokens per day/harness/model (local days), per harness, and Claude Code 5 h blocks."""
    cfg = _cfg(cfg)
    now = now or time.time()
    since = now - since_s
    own_index = index is None
    index = index or Index.default()
    ctx = Ctx(cfg, index, since - BLOCK_S, now)
    rows = _scan(cfg, ctx)
    if own_index:
        index.save()
    days: dict[tuple, dict] = {}
    per_harness: dict[str, dict] = {}
    claude_hours: dict[int, dict[str, list]] = {}
    for s, buckets in rows:
        for hk, models in buckets.items():
            h = int(hk)
            if s.harness == "claude-code" and h >= since - BLOCK_S:
                dst = claude_hours.setdefault(h, {})
                for m, vals in models.items():
                    cur = dst.setdefault(m, [0, 0, 0, 0])
                    for i in range(4):
                        cur[i] += vals[i] if i < len(vals) else 0
            if h + 3600 <= since:
                continue
            for m, vals in models.items():
                key = (iso_day(h), s.harness, m)
                _add(days.setdefault(key, _row()), vals)
                _add(per_harness.setdefault(s.harness, _row()), vals)
    by_day = [{"day": d, "harness": hn, "model": m, **r} for (d, hn, m), r in sorted(days.items())]
    blocks = [b for b in claude_blocks(claude_hours, now) if b["end"] > since]
    return {"since": since, "until": now, "by_day": by_day, "by_harness": per_harness, "claude_blocks": blocks}


def deep_scan(roots=None, max_dirs: int = 50_000, stats: dict | None = None) -> list[dict]:
    from .deep import deep_scan as _deep
    return _deep(roots, max_dirs=max_dirs, stats=stats)


__all__ = ["SessionInfo", "LimitInfo", "detect", "sessions", "limits", "usage", "deep_scan"]
