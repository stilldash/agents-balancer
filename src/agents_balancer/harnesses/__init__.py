"""Agent harness discovery: sessions on disk and live processes.

Public API (docs/architecture.md): detect(), sessions(cfg, since_s, live_only), deep_scan(roots).
Everything here only reads agent data.
"""
from __future__ import annotations

import time

from .base import SessionInfo
from .common import Ctx, Index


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


def _scan(cfg: dict, ctx: Ctx, skip: tuple[str, ...] = ()) -> list[SessionInfo]:
    from .registry import ADAPTERS
    out: list[SessionInfo] = []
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
    ctx.hint_dirs |= {s.cwd for s in out if s.cwd}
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
    found = _scan(cfg, ctx)
    if own_index:
        index.save()
    live.attach(found, lives, now, cfg=cfg, procs=procs, cwd_fn=cwd_fn)
    cutoff = now - since_s
    out = [s for s in found if s.live or (s.last_active or 0) >= cutoff]
    if live_only:
        out = [s for s in out if s.live]
    out.sort(key=lambda s: (not s.live, -(s.last_active or 0)))
    return out


def deep_scan(roots=None, max_dirs: int = 50_000, stats: dict | None = None) -> list[dict]:
    from .deep import deep_scan as _deep
    return _deep(roots, max_dirs=max_dirs, stats=stats)


__all__ = ["SessionInfo", "detect", "sessions", "deep_scan"]
