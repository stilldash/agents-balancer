# Architecture

agents-balancer is one Python package (`src/agents_balancer`, Python 3.11+, runtime dependency
`psutil`) plus a desktop app (`app/`, Tauri) that runs it. Everything runs locally; the only
long-running processes are the app's backend and the watchdog.

```
 hooks / plugins ──> slots.Queue (state.json + file lock) <── watchdog (service, every 10 s)
   Claude Code, Codex,    priorities, away mode,               metrics (mac/linux/windows),
   Gemini, Cursor,        gates, session ceiling               procctl pause/resume/kill
   OpenCode, pi / Orca
   MCP clients
   any CLI (run)
                     harnesses/  — finds agent tools installed on this machine, their sessions on
                                   disk, live agent processes and their load
                     api.py      — one read model for UI, MCP and CLI (`snapshot()`)
                     ui/         — the panel's backend (local HTTP, 127.0.0.1) for the desktop app
```

## Module ownership and contracts

### Platform layer
- `metrics.py`: `snapshot() -> Snapshot` with `pressure` (0 unknown, 1 normal, 2 warn, 4 critical),
  `free_pct` (available memory %), `swap_gb`, `thermal` (0 nominal … 3 critical, -1 unknown),
  `disk_free_gb`; `process_table() -> dict[int, Proc]` (`pid, ppid, rss_mb, age_s, command`);
  `footprint_mb(pid)`, `descendants`, `ancestors`, `pid_alive`, `find_agent_ancestor`.
  Implemented for macOS (sysctl, libproc, NSProcessInfo), Linux (`/proc`, PSI, `/sys/class/thermal`)
  and Windows (psutil, `GlobalMemoryStatusEx`). psutil is used for `process_table` on any OS when
  importable; without it `ps` (POSIX) or `/proc` (Linux) is read.
- `locking.py`: `locked(path)` context manager — `fcntl.flock` on POSIX, `msvcrt.locking` on Windows.
- `procctl.py`: `suspend(pids)`, `resume(pids)`, `terminate(pids, grace)`, `set_priority(pid, level)`
  where level is `"high" | "normal" | "low" | "background"` (nice / Windows priority classes).
- `service.py`: `agents-balancer service install|uninstall|status [--enforce]` — launchd
  (macOS), systemd --user (Linux), Task Scheduler (Windows); registers `install`/`uninstall`
  commands that wire hooks for every agent (Claude Code, Codex, Gemini, Cursor, OpenCode, pi)
  cross-platform. The pi and OpenCode plugins ship in `assets/`.

### Harnesses (`harnesses/`)
A harness is an agent tool (Claude Code, Codex CLI, pi, Orca, OpenCode, Gemini CLI, Cursor agent,
Aider…). `harnesses/base.py`:

```python
@dataclass
class SessionInfo:
    harness: str            # "claude-code", "codex", "pi", ...
    id: str
    cwd: str | None
    project: str | None     # basename of cwd or repo
    title: str | None
    started: float | None   # epoch seconds
    last_active: float | None
    model: str | None
    live: bool = False      # a running process belongs to it
    pids: list[int] = []
    cpu_pct: float = 0.0    # of the session's live process tree
    mem_mb: float = 0.0
    heavy: list[str] = []   # commands of heavy child processes
    path: str | None = None # session log file
```

`harnesses.detect() -> list[dict]` (name, installed, data_dirs, sessions_count),
`harnesses.sessions(cfg, since_s=7*86400, live_only=False) -> list[SessionInfo]`.
CLI: `agents-balancer sessions`, `harnesses`.

### Priorities (`priorities.py`)
Levels `high > normal > low > later` (`night` is read as `later`). Rules in config map
harness/project/session/command to a level; manual overrides, the project order from the panel and
the away preferences live in `state/priorities.json`. The queue orders waiters by level, then by the
project order, then FIFO. `later` work only starts while the user is away: screen locked or idle
for `[away] idle_min` (macOS `ioreg`), or away mode forced on.
The watchdog renices live agent trees to their level and pauses lower levels first.

### Read model (`api.py`)
`snapshot(cfg) -> dict` with keys `machine`, `queue`, `sessions`, `priorities`, `away`,
`version` (plus `enforce`, `integrations`, `loadtest` for the panel, and `today` for the day view).

### Day view (`today.py`)
`summary(cfg, sessions) -> dict`, cached 45 s in the snapshot as `today`: the day's memory pressure and
swap (`series`, one point per 5 min from `samples.log`), `away` intervals (`away-start` / `away-end` in
`events.log`, written by `priorities` when presence changes), numbered `incidents` (slow patches: pressure
critical or swap +2 GB in 10 min, with what ran and what the balancer did; away runs), `headline`,
`status_line`, `footer` and `counts` from the grants, and `leftovers`: orphaned dev servers, browser
automation servers and test runners an agent started (agent environment variable, or an ended session in
the same folder) and no live session owns. `close_leftovers(cfg, ids, pids)` detects them again and
terminates only those (SIGTERM, SIGKILL after 5 s); the panel action of the same name calls it.
CLI: `agents-balancer today [--json]`. All values are JSON-serialisable. UI, MCP and `status --json` use it.

### UI backend (`ui/`)
`ui/server.py` serves the panel (`ui/static/panel.html`), `/api/snapshot`, `/api/tray` (icon state,
tooltip, pending notifications) and POST `/api/action` on 127.0.0.1 (random port, never 8765, a
per-run token, loopback Host only). Actions call the same functions as the CLI. `ui/appserver.py`
is `agents-balancer app-server`, the process the desktop app starts; `--demo` serves synthetic data
for screenshots and UI work (`ui/demo.py`).

### Desktop app (`app/`)
A Tauri 2 shell (Rust, `app/src-tauri/src/lib.rs`) with no logic of its own: a tray icon, a
frameless popover panel and a Settings window (the same page with `?view=settings`). On start it runs the bundled CLI (PyInstaller
one-folder build in `Resources/backend/`, made by `app/scripts/build-sidecar.py`) as
`agents-balancer app-server`, reads one JSON line `{url, panel, port, token}` from its stdout, loads
`panel` (`ui/static/panel.html`) in the popover and polls `/api/tray` for the icon state. The backend
also runs the watchdog loop (unless the watchdog service is installed) and exits when its stdin
closes. Panel actions (`onboard`, `connect`, `pause_all`, `disk_clean`, …) go through the same POST
`/api/action` dispatcher the CLI's functions sit behind; when frozen, the hooks it installs point at the bundled
CLI (`service.frozen()`, `service.self_argv()`).

The app also checks GitHub releases for updates (`tauri-plugin-updater`, `latest.json` written once
per release by `.github/scripts/updater_json.py`), shows the backend's notifications natively and
stays out of the Dock (`LSUIElement`).
