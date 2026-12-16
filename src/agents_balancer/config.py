"""Configuration: defaults merged with an optional TOML file.

Lookup order for the config file:
  1. $AGENTS_BALANCER_CONFIG
  2. $AGENTS_BALANCER_HOME/config.toml
  3. ~/.config/agents-balancer/config.toml
State lives in $AGENTS_BALANCER_HOME (default ~/.local/state/agents-balancer).
"""
from __future__ import annotations

import copy
import json
import os
import tomllib
from pathlib import Path

DEFAULTS: dict = {
    "general": {
        # Watchdog does nothing but log unless this is true (or --enforce is passed).
        "enforce": False,
        "poll_seconds": 10,
        # Soft ceiling: at most this many agent sessions may hold heavy work at once.
        # New sessions wait before their first heavy action. 0 disables the ceiling.
        "max_active_sessions": 4,
        # A session that has held no heavy work for this long stops counting towards the ceiling.
        "session_idle_seconds": 300,
        # A lease whose owner never reports back is dropped after this long.
        "lease_max_seconds": 4 * 3600,
        # A waiting client that stops polling for this long is forgotten.
        "waiter_stale_seconds": 30,
        # How long the Claude Code hook waits for a slot before denying the call
        # (keep below the hook "timeout" in settings.json).
        "hook_wait_seconds": 3300,
        # Memory of leases younger than this is counted as not yet allocated when admitting more work.
        "ramp_seconds": 30,
        # Learn each heavy command's real peak memory and use it (x1.25) as its mem_gb after 2 runs,
        # instead of the rule's fixed mem_gb (src/agents_balancer/learn.py).
        "learn_demands": True,
    },
    "capacity": {
        # Resource classes and their capacity. "auto" for mem_gb = 50% of physical RAM
        # (the OS, the agents themselves, browsers etc. need the rest).
        "blender": 1,
        "mem_gb": "auto",
        "cpu_heavy": 3,
        "rust": "auto",              # 1 with 24 GB of RAM or less, else 2
    },
    "gates": {
        # New heavy work is admitted only while these hold (unless nothing heavy is running,
        # so the queue always makes progress).
        "min_free_pct": 20,          # kern.memorystatus_level, % of memory available
        "max_swap_gb": 12.0,          # macOS keeps swap allocated long after a spike; growth is what matters
        "max_swap_growth_gb": 1.5,    # swap gained over the last 10 minutes (from the watchdog's samples)
        "min_disk_free_gb": 10.0,
        "max_thermal_state": 1,      # 0 nominal, 1 fair, 2 serious, 3 critical
    },
    "watchdog": {
        # Pause the youngest heavy process when any trigger fires.
        "pause_free_pct": 8,
        "pause_swap_gb": 16.0,
        "pause_swap_growth_gb_per_min": 1.5,
        "pause_disk_free_gb": 3.0,
        "pause_thermal_state": 2,
        "pause_on_critical_pressure": True,
        # Resume (one process per tick) after this many calm ticks.
        "resume_free_pct": 15,
        "resume_calm_ticks": 2,
        # Kill a paused process only if a memory/disk trigger is still firing after this long.
        "kill_after_seconds": 300,
        # A process counts as heavy if it matches heavy_process or uses this much RSS.
        "heavy_rss_mb": 1500,
        # ...but a heavy_process match also needs at least this much RSS (skips small MCP servers).
        "heavy_min_rss_mb": 200,
        "heavy_process": [r"(?i)(^|[/\\])blender(\.app|\.exe)?( |$)", r"(?i)(^|[/\\])python[0-9.]*(w?\.exe)?( |$)"],
        # Agent sessions: their descendants are candidates; they themselves are never touched.
        "agent_process": [r"(^|[/\\])claude(\.exe)?( |$)", r"(^|[/\\])agy(\.exe)?( |$)",
                          r"Antigravity\.app/Contents/MacOS/Antigravity( |$)",
                          r"(^|[/\\])pi(\.cmd|\.exe)?( |$)", r"pi-coding-agent",
                          r"(^|[/\\])orca(\.exe)?( |$)", r"(^|[/\\])codex(\.exe)?( |$)", r"(^|[/\\])gemini( |$)",
                          r"(^|[/\\])cursor-agent( |$)", r"(^|[/\\])opencode(\.exe)?( |$)",
                          r"(^|[/\\])kimi(-cli)?(\.exe)?( |$)", r"kimi-code",
                          r"(^|[/\\])hermes(\.exe)?( |$)", r"-m hermes_cli\.main( |$)",
                          r"from hermes_cli\.main import main", r"Hermes\.app/Contents/MacOS/Hermes( |$)",
                          r"(^|[/\\])qwen(-code)?(\.exe)?( |$)", r"(^|[/\\])(zcode|zai|zai-glm-cli)(\.exe)?( |$)"],
        # Never signal anything matching these, even under an agent.
        "never_touch": [r"ollama", r"llama-server", r"llama\.cpp", r"(?i)lm ?studio", r"mlx_lm", r"vllm", r"Claude\.app/Contents/MacOS/Claude( |$)",
                        r"Antigravity\.app/Contents/MacOS/Antigravity( |$)",
                        r"Antigravity\.app/Contents/Frameworks/Antigravity Helper",
                        r"Antigravity\.app/Contents/Resources/bin/language_server( |$)",
                        r"Hermes\.app/Contents/MacOS/Hermes( |$)",
                        r"Hermes\.app/Contents/Frameworks/Hermes Helper",
                        r"hermes_kernel_runner\.py",
                        r"from hermes_cli\.main import main",
                        r"import hermes_bootstrap\b",
                        r"Orca\.app/Contents/MacOS/Orca( |$)", r"(^|/)(ssh|git|sshd|launchd|login|zsh|bash|sh)( |$)"],
    },
    # Rules map tool calls to resource demands. First match wins.
    "rules": [
        {"name": "blender-mcp", "tool": ["mcp__blender__*"], "demand": {"blender": 1, "mem_gb": 2},
         "process": r"(^|/)[Bb]lender"},
        {"name": "blender-cli", "tool": ["Bash", "bash"],
         "command": r"(^|[\s;&|/\"'])blender(\.exe)?(\s|$)", "demand": {"blender": 1, "mem_gb": 6, "cpu_heavy": 1},
         "process": r"(^|/)[Bb]lender"},
        {"name": "python-gen", "tool": ["Bash", "bash"],
         "command": r"python[0-9.]*\s+(-\S+\s+)*\S*(gen|generate|procgen|bake|render|train|simulate)\w*\.py",
         "demand": {"mem_gb": 3, "cpu_heavy": 1}, "process": r"(^|/)[Pp]ython"},
        # Rust compiles take 2-4 GB and every core; separate worktrees do not share cargo's lock, so the
        # `rust` class (capacity 1 on machines with 24 GB or less) keeps them from running together.
        {"name": "rust", "tool": ["Bash", "bash"],
         "command": r"\bcargo (build|b|test|t|check|c|clippy|run|r|bench|nextest|tauri|install)\b|\btauri (build|dev)\b"
                    r"|\b(npm|pnpm|yarn|bun) (run )?tauri\b",
         "demand": {"rust": 1, "mem_gb": 3, "cpu_heavy": 1}, "process": ""},
        {"name": "build", "tool": ["Bash", "bash"],
         "command": r"\b(xcodebuild|swift build|cmake --build|ninja|gradle\w* (build|assemble)|npm run build|pnpm (run )?build|make( -j\S*)?( |$))",
         "demand": {"mem_gb": 2, "cpu_heavy": 1}, "process": ""},
        # JS test runners, type checks and installs: small one by one, a lot when ten sessions run them.
        {"name": "js", "tool": ["Bash", "bash"],
         "command": r"\b(vitest|jest|tsc|playwright test)\b|\b(npm|pnpm|yarn|bun) (test|run test|install|ci|i)\b",
         "demand": {"mem_gb": 1, "cpu_heavy": 1}, "process": ""},
    ],
    # Priorities: high > normal > low > later. Rules (first match wins) match harness, project,
    # session, cwd (globs) or command (regex). Manual overrides: `agents-balancer priority set`.
    "priorities": {
        "default": "normal",
        "rules": [],
    },
    # `later` work starts only while you are away: the screen is locked or you have been idle for
    # idle_min minutes (0 = never by idle). The panel's Settings override these per machine.
    "away": {
        "on_lock": True,
        "idle_min": 15,
        "notify": True,             # one notification when you come back and away work finished
        # Also start later work while you are here when nothing else heavy is running.
        "run_when_idle": False,
    },
    # The "Disk almost full" screen (src/agents_balancer/disk.py).
    "disk": {
        "warn_gb": 20,              # the screen shows when less than this is free
        "stale_days": 14,           # a Rust target/ untouched this long is safe to clear
        "simulator_days": 60,       # an iOS simulator not used this long is safe to clear
        "refresh_minutes": 10,      # the size scan runs in the background at most this often
        "project_roots": [],        # where projects live; default: ~/Projects, ~/Developer, ~/code ... that exist
    },
    "offload": {
        "enabled": False,
        "host": "",                 # e.g. "user@pc.tailnet" — an ssh destination with key auth
        "os": "windows",            # windows | posix
        "blender": r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
        "python": "python",
        "workdir": "",              # remote scratch dir; default %TEMP%\agents-balancer or /tmp/agents-balancer
        "policy": "auto",           # auto (remote when local would wait) | remote | local
        "min_free_gb": 16.0,        # remote free RAM needed on top of the job's demand
        "max_remote_blender": 1,
        "max_remote_jobs": 2,       # offloaded jobs in flight from this machine
        "connect_timeout": 4,
        "monitor_cmd": "",          # optional remote command that prints a status line (shown in `offload status`)
    },
}


def home() -> Path:
    return Path(os.environ.get("AGENTS_BALANCER_HOME", Path.home() / ".local" / "state" / "agents-balancer"))


def config_path() -> Path:
    if os.environ.get("AGENTS_BALANCER_CONFIG"):
        return Path(os.environ["AGENTS_BALANCER_CONFIG"])
    p = home() / "config.toml"
    if p.exists():
        return p
    return Path.home() / ".config" / "agents-balancer" / "config.toml"


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def physical_ram_gb() -> float:
    try:
        import psutil
        return psutil.virtual_memory().total / 2**30
    except Exception:
        pass
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (AttributeError, ValueError, OSError):  # os.sysconf does not exist on Windows
        pass
    return 16.0


def load(path: Path | None = None) -> dict:
    path = path or config_path()
    cfg = copy.deepcopy(DEFAULTS)
    if path.exists():
        with open(path, "rb") as f:
            user = tomllib.load(f)
        # rules replace (not merge) so users can reorder/remove defaults
        rules = user.pop("rules", None)
        cfg = _merge(cfg, user)
        if rules is not None:
            cfg["rules"] = rules
    if cfg["capacity"].get("mem_gb") == "auto":
        cfg["capacity"]["mem_gb"] = round(physical_ram_gb() * 0.5, 1)
    if cfg["capacity"].get("rust") == "auto":
        cfg["capacity"]["rust"] = 1 if physical_ram_gb() <= 24 else 2
    apply_limits(cfg)
    return cfg


DISK_WARN = ("20", "50", "10%")


def limits(cfg: dict) -> dict:
    """The limits the panel shows: hold heavy work above this much memory in use, sessions with
    heavy work at once, and when to warn about the disk."""
    ui = cfg.get("ui") or {}
    return {"hold_mem_pct": 100 - int(cfg["gates"]["min_free_pct"]),
            "max_sessions": int(cfg["general"]["max_active_sessions"]),
            "max_sessions_default": int(DEFAULTS["general"]["max_active_sessions"]),
            "disk_warn": str(ui.get("disk_warn", "20"))}


def apply_limits(cfg: dict, lim: dict | None = None) -> dict:
    """Put the limits chosen in the panel (prefs.json "limits") on top of the config."""
    if lim is None:
        try:
            lim = json.loads((home() / "prefs.json").read_text(encoding="utf-8")).get("limits") or {}
        except (OSError, ValueError, AttributeError):
            lim = {}
    if lim.get("hold_mem_pct") is not None:
        cfg["gates"]["min_free_pct"] = max(5, min(50, 100 - int(lim["hold_mem_pct"])))
    if lim.get("max_sessions") is not None:
        cfg["general"]["max_active_sessions"] = max(0, int(lim["max_sessions"]))
    if lim.get("disk_warn") in DISK_WARN:
        cfg.setdefault("ui", {})["disk_warn"] = lim["disk_warn"]
    return cfg
