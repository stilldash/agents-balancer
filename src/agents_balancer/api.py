"""Read model shared by the UI, the MCP server and `status --json`."""
from __future__ import annotations

import time

from . import __version__, harnesses, metrics
from .slots import Queue


def machine() -> dict:
    s = metrics.snapshot()
    return {"pressure": metrics.PRESSURE_NAMES.get(s.pressure, "unknown"), "free_pct": s.free_pct,
            "swap_gb": round(s.swap_gb, 2), "thermal": metrics.THERMAL_NAMES.get(s.thermal, "unknown"),
            "disk_free_gb": round(s.disk_free_gb, 1)}


def queue(cfg: dict) -> dict:
    q = Queue(cfg)
    st = q.read()
    now = time.time()
    running = [{"id": k, "label": v.get("label"), "demand": v.get("demand"), "session": v.get("session"),
                "age_s": round(now - v.get("created", now)), "priority": v.get("priority", "normal"),
                "background": bool(v.get("soft_released"))} for k, v in st["leases"].items()]
    waiting = [{"id": k, "label": w.get("label"), "demand": w.get("demand"), "session": w.get("session"),
                "age_s": round(now - w.get("enqueued", now)), "reason": w.get("reason"),
                "priority": w.get("priority", "normal")}
               for k, w in sorted(st["waiters"].items(), key=lambda kv: kv[1]["enqueued"])]
    return {"capacity": q.capacity(), "usage": q.usage(st), "gate": q.gate_reason(metrics.snapshot()),
            "running": running, "waiting": waiting, "paused": st["paused"],
            "sessions_admitted": len(st["sessions"]), "max_sessions": cfg["general"]["max_active_sessions"]}


def snapshot(cfg: dict, sessions_since_s: float = 2 * 86400) -> dict:
    out: dict = {"version": __version__, "time": time.time(), "machine": machine(), "queue": queue(cfg)}
    out["sessions"] = [s.to_dict() for s in harnesses.sessions(cfg, since_s=sessions_since_s)]
    out["limits"] = [lim.to_dict() for lim in harnesses.limits(cfg)]
    try:
        from . import priorities
        out["priorities"] = priorities.describe(cfg)
        out["night"] = priorities.night_status(cfg)
    except ImportError:
        out["priorities"], out["night"] = {}, {}
    try:
        from . import report
        out["report"] = report.summary(cfg)
    except ImportError:
        out["report"] = {}
    try:
        from . import loadtest, service
        out["integrations"] = service.integration_status()
        out["loadtest"] = loadtest.read_state()
        out["frozen"] = service.frozen()
    except Exception:  # noqa: BLE001 - optional panels must never break the snapshot
        out.setdefault("integrations", {})
        out.setdefault("loadtest", {"status": "idle"})
    return out
