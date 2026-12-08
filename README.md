<p align="center"><img src="assets/icon/agents-balancer-1024.png" width="112" alt="Agents Balancer icon"></p>

<h1 align="center">Agents Balancer</h1>

<p align="center">
  <b>Run many AI coding agents on one machine without freezing it.</b><br>
  Their heavy commands take turns instead of starting all at once.<br>
  macOS · Windows · Linux
</p>

<p align="center">
  <a href="https://balancer.stilldash.com"><b>Download</b></a> ·
  <a href="https://github.com/stilldash/agents-balancer/releases/latest">Latest release</a> ·
  <a href="https://github.com/stilldash/agents-balancer/issues/new">Give feedback</a>
</p>

<p align="center">
  <a href="https://github.com/stilldash/agents-balancer/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/stilldash/agents-balancer?label=release&color=6e6e73"></a>
  <a href="https://github.com/stilldash/agents-balancer/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/stilldash/agents-balancer/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/github/license/stilldash/agents-balancer?color=6e6e73"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/demo-dark.gif">
    <img src="docs/img/demo-light.gif" width="760" alt="Four agents start a build, a test suite, a render and another build at the same moment. Without a balancer memory climbs to 97% and the Mac swaps 4 GB. With Agents Balancer two run and two wait for a slot; memory stays near 70%, all four finish and there is no swap.">
  </picture>
</p>

Agents don't know about each other. Five Claude Code, Codex or Gemini sessions that each decide to
build, render or run the full test suite at the same moment push a 16 GB laptop into swap, and
sometimes freeze it. Agents Balancer gives that heavy work a machine-wide queue: a couple of
commands run, the rest wait for a free slot, and light commands never wait. If memory still runs
out, it pauses the youngest heavy process and resumes it when things calm down.

In the [benchmark](#benchmark) the same work finished 18 of 18 tasks with no swap growth; without
the balancer one run was stopped by its safety monitor at 5 of 18, the other pushed swap up by 3.4 GB.

> **Status: early preview.** Every commit to `main` ships a new build, and the app updates itself.
> Try it and tell us what breaks: [open an issue](https://github.com/stilldash/agents-balancer/issues/new).

<table align="center">
  <tr>
    <td align="center" width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/img/panel-dark.png">
        <img src="docs/img/panel-light.png" width="340" alt="The panel: memory, processor, swap and disk with the last 30 minutes, heavy work running and waiting per project, work saved for when you're away, and how the day went.">
      </picture>
      <br><sub>Click the icon in the menu bar.</sub>
    </td>
    <td valign="top">

**In the panel**

- Memory, processor, swap and disk, with the last 30 minutes.
- Every agent session on the machine, grouped by project, with what it is running or waiting for.
  **Pause**, **Later** and **Run now** per session; one button pauses all heavy work.
- **While you're away:** work marked Later starts when the screen locks or you step away.
- **Today:** memory and swap over the day, each slow patch with what was running, and processes
  left behind by ended sessions, ready to close.
- **Disk:** what fills it and what's safe to clear (build caches, old Rust targets, unused simulators).
  Clearing moves them to the Trash.
- Settings in their own window. No account, no cloud, no telemetry.

    </td>
  </tr>
</table>

## What it does

| | |
|---|---|
| **Queue for heavy work** | Rules map tool calls to demands (`blender -b …` → `{blender: 1, mem_gb: 6, cpu_heavy: 1}`). A call waits until its demand fits the capacity *and* the machine is healthy. FIFO with backfill, a soft ceiling on sessions doing heavy work at once, leases that always come back (call ends, agent dies, background process exits, TTL). |
| **Priorities and "while you're away"** | `high > normal > low > later`, per session, project, harness or command; drag projects in the panel to order them. `later` work waits until you step away: the screen locks or you are idle for 15 min (macOS). One notification when it is done. Under memory pressure the watchdog pauses lower priorities first. |
| **Watchdog** | Every 10 s: available memory, pressure, swap and its growth, disk, thermal state. Ladder: pause the youngest heavy process under an agent → resume when calm → kill only if memory/disk is still critical. Never touches the agents themselves, local LLM servers or anything outside agent process trees. The app turns it on at Start; the CLI starts in dry-run. |
| **Sessions across harnesses** | Finds Claude Code, Codex, pi, Orca, OpenCode, Gemini CLI and Cursor sessions on disk, maps live processes to them and shows which ones load the machine (CPU, memory, heavy children). `--deep` scans your home directory for session stores in non-default places. |
| **Menu-bar app** | One panel and a Settings window. Updates itself from GitHub releases (signed). Everything it does is the CLI below, bundled inside. |
| **Offload (optional)** | Run declared heavy jobs on another machine over ssh (Windows or POSIX), falling back to the local queue when it is unreachable or busy. |

```
$ agents-balancer status
memory normal (41% free)  swap 2.1 GB  thermal nominal  disk 98.0 GB free  gate: open
capacity: blender 1/1  mem_gb 6/8  cpu_heavy 2/3
sessions holding work: 2/4  agent processes: 7
  RUN  cc-01Mxgv7Hb46ib8  52s  {'blender': 1, 'mem_gb': 6, 'cpu_heavy': 1}  blender-cli: blender -b -P gen_city.py
  RUN  pi-call_8f2a       11s  {'mem_gb': 3, 'cpu_heavy': 1}  python-gen: python3 tools/procgen_props.py
  WAIT cc-01Q7sd2Lk0aa3b  40s  {'blender': 1, 'mem_gb': 2}  blender-mcp: mcp__blender__execute_blender_code
```

## Install

### Desktop app (recommended)

Download it from [balancer.stilldash.com](https://balancer.stilldash.com) or the
[latest release](https://github.com/stilldash/agents-balancer/releases/latest):

- **macOS** (Apple Silicon): DMG. Not notarized yet: open the app once, then System Settings →
  Privacy & Security → **Open Anyway**.
- **Windows:** installer (`.exe`). Unsigned for now: SmartScreen → **More info** → **Run anyway**.
- **Linux:** AppImage or `.deb`.

Open it and click the icon in your menu bar (tray), then **Start**: it connects the agents it finds,
turns on pausing when memory runs out and opens the app at login. The panel shows memory, the
heavy-work queue, every agent session on the machine and how the day went. The pause button next to
the gear pauses all heavy work at once; the gear opens Settings; ⌘Q quits. In **Settings → Agents**, click an
agent (Claude Code, Codex, Gemini, Cursor, OpenCode, pi) to add its hooks; click it again to remove them. The app runs the watchdog while
it is open. Everything the app does is
the CLI below, bundled inside it.

### CLI

Python 3.11+.

```bash
uv tool install git+https://github.com/stilldash/agents-balancer   # or: pipx install …
agents-balancer install            # hooks for Claude Code and pi/Orca + watchdog service (dry-run)
agents-balancer tray               # menu-bar icon (needs the [tray] extra: uv tool install 'agents-balancer[tray] @ git+…')
```

`agents-balancer install --print` shows what would change. `agents-balancer uninstall` reverses
everything (removed files go to the Trash). Watch `agents-balancer status` and the tray
for a day or two in dry-run, then `agents-balancer install --enforce`.

### Try it: load test

```bash
agents-balancer loadtest                  # 4 fake agents x 3 heavy tasks, ~1.3x your free memory
agents-balancer loadtest --mode baseline  # the same work without the queue, for comparison
```

Or press **Run load test** in the panel. Each fake agent asks the queue for a slot and then runs a
task that really allocates memory and burns a CPU core, so you can watch them queue, see the
watchdog react and read the result in the panel. Only processes the test started are
ever touched, and it stops itself if available memory drops below 5%.

### Per harness

| harness | how it is balanced | install |
|---|---|---|
| Claude Code | PreToolUse/PostToolUse hooks (enforced) | `/plugin marketplace add stilldash/agents-balancer` then `/plugin install agents-balancer@agents-balancer` — or `agents-balancer install --only claude` |
| pi, Orca | `tool_call` extension (enforced); Orca runs pi with the same agent dir | `pi install git:github.com/stilldash/agents-balancer` — or `agents-balancer install --only pi` |
| Codex CLI | `PreToolUse`/`PostToolUse` in `~/.codex/hooks.json` (enforced; Codex asks once to trust new hooks) | `agents-balancer install --only codex` |
| Gemini CLI | `BeforeTool`/`AfterTool` on `run_shell_command` in `~/.gemini/settings.json` (enforced) | `agents-balancer install --only gemini` |
| Cursor (agent and `cursor-agent`) | `beforeShellExecution`/`afterShellExecution` in `~/.cursor/hooks.json` (enforced) | `agents-balancer install --only cursor` |
| OpenCode | plugin `~/.config/opencode/plugins/agents-balancer.ts`, `tool.execute.before` (enforced) | `agents-balancer install --only opencode` |
| any MCP client | MCP server `agents-balancer mcp` (cooperative: the agent calls `balancer_acquire`) | add `{"command": "agents-balancer", "args": ["mcp"]}` to the client's MCP config |
| scripts, Makefiles, anything | `agents-balancer run -- <command>` | — |

All harnesses are *observed* (sessions and their load) whether or not they are balanced.

## Everyday commands

```bash
agents-balancer status                    # machine, queue, heavy processes
agents-balancer sessions --live           # agent sessions by load, across harnesses
agents-balancer priority set project:render-farm later
agents-balancer priority set session:<id> high
agents-balancer away on|off|auto          # force away mode or follow screen lock / idle
agents-balancer today [--json]            # slow patches, away runs and leftovers worth closing today
agents-balancer run -p low -- make -j8    # wrap any command
```

## Config

`~/.config/agents-balancer/config.toml`; see [config.example.toml](config.example.toml). Main knobs:
`capacity` (blender, mem_gb, cpu_heavy), `gates`, `watchdog` thresholds, `max_active_sessions`,
`[[rules]]` (tool glob + command regex → demand), `[priorities]` rules, `[away]` (screen lock, idle minutes),
`[harnesses]` extra roots, `[offload]`.

```toml
[priorities]
default = "normal"
rules = [
  { harness = "codex", level = "low" },
  { project = "render-*", level = "later" },
  { command = "cargo test", level = "high" },
]

[away]
on_lock = true
idle_min = 15
```

## Platforms

| | macOS | Linux | Windows |
|---|---|---|---|
| queue, hooks, MCP, priorities | ✓ | ✓ | ✓ |
| memory / swap / pressure | memorystatus, vm.swapusage | /proc/meminfo, PSI | GlobalMemoryStatusEx / psutil |
| thermal | NSProcessInfo.thermalState | /sys/class/thermal | — |
| pause / resume | SIGSTOP / SIGCONT | SIGSTOP / SIGCONT | NtSuspendProcess (psutil) |
| service | launchd | systemd --user | Task Scheduler |
| tray | menu bar | AppIndicator / X11 | notification area |

Fan RPM is not read anywhere (it needs root). Design notes: [docs/decisions.md](docs/decisions.md),
module map: [docs/architecture.md](docs/architecture.md).

## Offload (optional)

`agents-balancer offload` runs a heavy job on another machine over ssh (Windows with PowerShell or
POSIX) and falls back to the local queue when that machine is unreachable, short on memory, lacks
Blender or already runs one.

```toml
[offload]
enabled = true
host = "user@my-pc"          # key-based ssh, e.g. a Tailscale name
os = "windows"
blender = 'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe'
policy = "auto"              # auto: remote first · spill: local first · remote · local
```

```bash
agents-balancer offload probe
agents-balancer offload run --upload gen.py --download out -- {blender} -b -P {gen.py} -- {out}
```

## Benchmark

`bench/run.py` starts N fake agent sessions; each runs one real headless Blender procedural
generation (terrain + scattered rocks → `.glb`) and several memory/CPU hogs (incompressible data),
with short "thinking" pauses in between, like an agent calling tools. Sizing adapts to the memory
available at start: together the agents ask for ~1.2× of it. Safety: a monitor kills all bench
processes if available memory drops below 5%, pressure stays critical for 25 s or swap grows by 4 GB;
at most one real Blender runs at a time in every mode (file lock, independent of agents-balancer).

```bash
python3 bench/run.py --mode baseline
python3 bench/run.py --mode agents-balancer
AGENTS_BALANCER_OFFLOAD_HOST=user@my-pc python3 bench/run.py --mode offload
python3 bench/run.py --table
```

### Results

Final series on a 16 GB / 10-core MacBook (macOS 27), 6 fake agents × 3 heavy tasks each
(one real Blender procedural generation + two 1.5 GB incompressible memory hogs), ~70% memory
available at start, other apps (browser, Claude, Orca, a 5 GB TTS job) running as usual.
Raw data: [bench/results/](bench/results/).

| run | mode | load | makespan, s | heavy ok | killed | swap growth, GB | min free | warn / critical, s | max thermal | watchdog pause/resume/kill | remote | safety stop |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2026-11-27 16:06 | baseline | 6x3 (1.5 GB) | 13 | 5/18 | 13 | +4.0 | 28% | 9 / 1 | nominal | 0/0/0 | 0 | swap grew 4.0 GB |
| 2026-11-27 16:08 | agents-balancer | 6x3 (1.5 GB) | 56 | 18/18 | 0 | -0.0 | 69% | 0 / 0 | nominal | 0/0/0 | 0 |  |
| 2026-11-27 16:09 | offload | 6x3 (1.5 GB) | 58 | 18/18 | 0 | +0.0 | 71% | 0 / 0 | nominal | 0/0/0 | 5 |  |
| 2026-11-27 16:10 | baseline | 6x3 (1.5 GB) | 34 | 18/18 | 0 | +3.4 | 26% | 16 / 0 | nominal | 0/0/0 | 0 |  |
| 2026-11-27 16:11 | agents-balancer | 6x3 (1.5 GB) | 53 | 18/18 | 0 | +0.0 | 71% | 0 / 0 | nominal | 0/0/0 | 0 |  |
| 2026-11-27 16:12 | offload | 6x3 (1.5 GB) | 58 | 18/18 | 0 | +0.0 | 75% | 0 / 0 | nominal | 0/0/0 | 5 |  |

What it shows:
- **baseline** (everyone starts work immediately): in one run swap grew 4 GB within 13 s and the
  safety monitor had to kill the run (5/18 tasks done); in the other all 18 finished in 34 s but
  available memory dropped from 72% to 26% and swap grew by 3.4 GB, which on this machine is the
  start of the "fans + freezes" regime.
- **agents-balancer**: 18/18 both times, no swap growth, memory never below 69% available, no watchdog
  action needed. It is ~20 s slower than a lucky baseline run (53–56 s vs 34 s): that is the price of
  not swapping.
- **offload** (`policy = "spill"`: local first, remote when local is full): 18/18, 5 of 18 heavy tasks
  ran on the remote PC; makespan about the same as agents-balancer here, because with 70% free the local
  queue was rarely full and each remote job pays ~3–5 s of ssh/scp.

Earlier series on a heavily loaded machine (20–30% available, other agents' 5 GB jobs running) are
kept in `bench/results/archive-v*`. There, baseline was stopped by the safety monitor in all runs
(0–1/18 tasks), agents-balancer finished 16/18 and 10/18 in its better runs, and offload 17/18 with 9
tasks remote; on that machine the results were dominated by other processes, so they are noisy.
`archive-v2` is the same calm-machine series with a bench gate set too tight (one hog at a time,
~147 s makespan), fixed in v3.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

CI runs the suite on Linux, macOS and Windows.

## Related projects

Several tools appeared in 2026 for the same problem: [rada](https://github.com/nerln/rada) (macOS,
Claude Code hook, memory budget, LLM-ordered queue), [load-lock](https://github.com/aron98/load-lock)
(counting semaphore for many harnesses via a daemon and MCP), [agent-locks](https://github.com/mfinean/agent-locks)
(Linux, systemd memory caps), agentgc (Claude Code, core-count slots). agents-balancer differs in
combining memory-aware admission with a pause/resume/kill watchdog, priorities with a "while you're away" mode,
cross-harness session tracking, and optional offload to another machine.

## Limitations

- Rules are regexes over the command text: `bash run_everything.sh` that starts Blender inside is not
  recognised unless a rule matches it. The watchdog still sees the Blender process.
- Pausing a process does not free its memory; only the kill step does.
- MCP clients cooperate voluntarily; only hooks (Claude Code, Codex, Gemini, Cursor, OpenCode, pi) enforce
  the queue. Some Cursor CLI builds ignore the user-level `~/.cursor/hooks.json`; the Cursor app reads it.
- Offload needs jobs that declare their inputs and outputs; it does not move arbitrary shell commands.

## License

MIT
