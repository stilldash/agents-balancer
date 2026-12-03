"""Synthetic snapshot for `dashboard --demo`, screenshots and tests (no real machine data)."""
from __future__ import annotations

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
                 "priority": "later", "name": "Rust tests", "harness": "codex", "project": "nightshift",
                 "task": "Full test matrix"},
            ],
            "paused": {},
            "sessions_admitted": 3, "max_sessions": 4,
        },
        "sessions": [
            {"harness": "claude-code", "id": "demo-1", "cwd": None, "project": "web-shop", "title": "Fix checkout flow tests",
             "started": t - 5400, "last_active": t - 20, "model": "claude-opus", "tokens_in": 1_840_000, "tokens_out": 92_000,
             "tokens_cache": 7_200_000, "live": True, "pids": [], "cpu_pct": 182.0, "mem_mb": 3900.0,
             "heavy": ["cargo build --release"], "path": None, "priority": "high"},
            {"harness": "codex", "id": "demo-2", "cwd": None, "project": "data-pipeline", "title": "Refactor loaders",
             "started": t - 3000, "last_active": t - 65, "model": "gpt-5-codex", "tokens_in": 420_000, "tokens_out": 31_000,
             "tokens_cache": 0, "live": True, "pids": [], "cpu_pct": 64.0, "mem_mb": 1250.0,
             "heavy": ["pytest -x"], "path": None, "priority": None},
            {"harness": "pi", "id": "demo-3", "cwd": None, "project": "game-assets", "title": "Bake lighting",
             "started": t - 900, "last_active": t - 5, "model": "sonnet", "tokens_in": 51_000, "tokens_out": 4_000,
             "tokens_cache": 0, "live": True, "pids": [], "cpu_pct": 3.0, "mem_mb": 310.0, "heavy": [],
             "path": None, "priority": "normal"},
            {"harness": "claude-code", "id": "demo-5", "cwd": None, "project": "docs-site", "title": "Write changelog",
             "started": t - 90000, "last_active": t - 7200, "model": "claude-sonnet", "tokens_in": 120_000,
             "tokens_out": 9_000, "tokens_cache": 0, "live": False, "pids": [], "cpu_pct": 0.0, "mem_mb": 0.0,
             "heavy": [], "path": None, "priority": None},
        ],
        "limits": [
            {"harness": "claude-code", "name": "5h", "used_pct": 23.0, "resets_at": t + 2 * 3600 + 780,
             "window_minutes": 300, "plan": "Max", "source": "claude-statusline", "observed_at": t - 60},
            {"harness": "claude-code", "name": "7d", "used_pct": 41.0, "resets_at": t + 3 * 86400 + 4 * 3600,
             "window_minutes": 10080, "plan": "Max", "source": "claude-statusline", "observed_at": t - 60},
            {"harness": "codex", "name": "5h", "used_pct": 19.0, "resets_at": t + 3 * 3600,
             "window_minutes": 300, "plan": "Plus", "source": "codex-log", "observed_at": t - 300},
            {"harness": "codex", "name": "weekly", "used_pct": 92.0, "resets_at": t + 86400 + 3600,
             "window_minutes": 10080, "plan": "Plus", "source": "codex-log", "observed_at": t - 300},
            {"harness": "pi", "name": "spend", "used_pct": None, "resets_at": None,
             "window_minutes": None, "plan": None, "source": "estimate", "observed_at": t},
        ],
        "priorities": {"order": ["web-shop", "nightshift"]},
        "away": {"active": False, "override": None, "on_lock": True, "idle_min": 15, "notify": True,
                 "run_when_idle": False, "locked": False, "idle_s": 4, "since": None,
                 "last_start": t - 10 * 3600, "last_end": t - 3600},
        "integrations": {"claude": True, "pi": True, "service": False},
        "enforce": False,
        "loadtest": {"status": "finished", "mode": "balanced", "agents": 4, "tasks": 3, "gb": 2.1, "done": 12,
                     "total": 12, "wall_s": 214, "min_free_pct": 18.0, "swap_growth_gb": 0.0, "max_wait_s": 41,
                     "why": None},
        "report": {"since": t - 10 * 3600, "until": t - 3600, "ran": [
            {"label": "build: cargo build --release", "session": "cc:demo-1", "duration_s": 840},
            {"label": "render: blender -b scene.blend", "session": "pi:demo-3", "duration_s": 3120}],
            "waits": 3, "pauses": 1, "kills": 0, "max_wait_s": 420},
    }


def dispatch(name: str, args: dict) -> dict:
    return {"ok": True, "message": f"demo: {name} {args}"}
