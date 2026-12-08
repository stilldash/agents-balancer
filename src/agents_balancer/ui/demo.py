"""Synthetic snapshot for `dashboard --demo`, screenshots and tests (no real machine data)."""
from __future__ import annotations

import math
import time


def snapshot() -> dict:
    t = time.time()
    return {
        "version": "demo", "time": t,
        "machine": {"pressure": "normal", "free_pct": 41, "swap_gb": 1.25, "thermal": "nominal", "disk_free_gb": 212.4,
                    "swap_delta_gb": 0.0, "cores": 12, "cpu_pct": 38, "mem_total_gb": 24.0, "mem_used_gb": 14.2,
                    "disk_total_gb": 994},
        "queue": {
            "capacity": {"blender": 1.0, "mem_gb": 16.0, "cpu_heavy": 3.0},
            "usage": {"cpu_heavy": 2.0, "mem_gb": 6.0},
            "gate": None,
            "running": [
                {"id": "cc-a1", "label": "build: cargo build --release", "demand": {"cpu_heavy": 1, "mem_gb": 4},
                 "session": "cc:demo-1", "age_s": 312, "priority": "high", "background": False,
                 "name": "Rust build", "harness": "claude-code", "project": "web-shop", "task": "Fix checkout flow tests"},
                {"id": "cx-b2", "label": "tests: pytest -x", "demand": {"cpu_heavy": 1, "mem_gb": 2},
                 "session": "codex:demo-2", "age_s": 75, "priority": "normal", "background": True,
                 "name": "Python tests", "harness": "codex", "project": "data-pipeline", "task": "Refactor loaders"},
            ],
            "waiting": [
                {"id": "pi-c3", "label": "render: blender -b scene.blend", "demand": {"blender": 1, "mem_gb": 8},
                 "session": "pi:demo-3", "age_s": 48, "reason": "needs 8 GB, 6 GB free",
                 "priority": "normal", "name": "Blender render", "harness": "pi", "project": "game-assets",
                 "task": "Bake lighting"},
                {"id": "cc-d4", "label": "build: npm run build", "demand": {"cpu_heavy": 1},
                 "session": "cc:demo-4", "age_s": 12, "reason": "after the render",
                 "priority": "normal", "name": "JS build", "harness": "claude-code", "project": "web-shop",
                 "task": "Fix checkout flow tests"},
                {"id": "cx-e5", "label": "test: cargo test --workspace", "demand": {"cpu_heavy": 2},
                 "session": "codex:demo-5", "age_s": 600, "reason": "saved for later: starts when you step away",
                 "priority": "later", "name": "Rust tests", "harness": "codex", "project": "api-server",
                 "task": "Full test matrix"},
            ],
            "paused": {},
            "sessions_admitted": 3, "max_sessions": 4,
        },
        "sessions": [
            {"harness": "claude-code", "id": "demo-1", "cwd": None, "project": "web-shop", "title": "Fix checkout flow tests",
             "started": t - 5400, "last_active": t - 20, "model": "claude-opus",
             "live": True, "pids": [], "cpu_pct": 182.0, "mem_mb": 3900.0,
             "heavy": ["cargo build --release"], "path": None, "priority": "high"},
            {"harness": "codex", "id": "demo-2", "cwd": None, "project": "data-pipeline", "title": "Refactor loaders",
             "started": t - 3000, "last_active": t - 65, "model": "gpt-5-codex",
             "live": True, "pids": [], "cpu_pct": 64.0, "mem_mb": 1250.0,
             "heavy": ["pytest -x"], "path": None, "priority": None},
            {"harness": "pi", "id": "demo-3", "cwd": None, "project": "game-assets", "title": "Bake lighting",
             "started": t - 900, "last_active": t - 5, "model": "sonnet",
             "live": True, "pids": [], "cpu_pct": 3.0, "mem_mb": 310.0, "heavy": [],
             "path": None, "priority": "normal"},
            {"harness": "claude-code", "id": "demo-5", "cwd": None, "project": "docs-site", "title": "Write changelog",
             "started": t - 90000, "last_active": t - 7200, "model": "claude-sonnet",
             "live": False, "pids": [], "cpu_pct": 0.0, "mem_mb": 0.0,
             "heavy": [], "path": None, "priority": None},
        ],
        "priorities": {"order": ["web-shop", "api-server"]},
        "away": {"active": False, "override": None, "on_lock": True, "idle_min": 15, "notify": True,
                 "run_when_idle": False, "locked": False, "idle_s": 4, "since": None,
                 "last_start": t - 10 * 3600, "last_end": t - 3600},
        "integrations": {"claude": True, "pi": True, "service": False},
        "enforce": True,
        "recent": _recent(t),
        "today": _today(t),
        "loadtest": {"status": "finished", "mode": "balanced", "agents": 4, "tasks": 3, "gb": 2.1, "done": 12,
                     "total": 12, "wall_s": 214, "min_free_pct": 18.0, "swap_growth_gb": 0.0, "max_wait_s": 41,
                     "why": None},
    }


def _recent(t: float) -> list[dict]:
    """The last 30 minutes for the tile charts: a calm, slightly busy afternoon."""
    out = []
    for i in range(180):
        x = i / 179
        out.append({"t": t - 1800 + i * 10,
                    "mem": round(52 + 7 * x + 3 * math.sin(i / 9) + 1.5 * math.sin(i / 2.3), 1),
                    "swap": round(1.25 + 0.05 * math.sin(i / 20), 2),
                    "cpu": round(max(4, 30 + 18 * math.sin(i / 11) + 9 * math.sin(i / 3.1)))})
    return out


def _today(t: float) -> dict:
    """A day with one slow patch in the morning, before the balancer was turned on."""
    frm = t - 9 * 3600
    series = []
    for i in range(0, 9 * 12 + 1):
        x = frm + i * 300
        h = i / 12
        bump = math.exp(-((h - 2.2) ** 2) / 0.15)
        p = min(0.97, 0.5 + 0.08 * math.sin(h * 1.7) + 0.4 * bump)
        series.append({"t": x, "pressure": round(p, 3), "swap_gb": round(1.2 + 2.6 * bump, 2),
                       "level": "critical" if p > 0.9 else "normal"})
    return {"generated": t, "from": frm, "to": t, "bucket_s": 300, "series": series,
            "away": [{"start": t - 3.5 * 3600, "end": t - 2.7 * 3600, "ongoing": False}],
            "incidents": [{"n": 1, "kind": "slow", "start": frm + 2.2 * 3600, "t": "11:12",
                           "title": "Three builds and a render started together.",
                           "did": "The balancer paused the render until memory was back."}],
            "headline": "One slow patch today, at 11:12. Calm since.",
            "leftovers": {"items": [], "total_mb": 0, "total_gb": 0.0}}


def dispatch(name: str, args: dict) -> dict:
    return {"ok": True, "message": f"demo: {name} {args}"}
