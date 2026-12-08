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

In the [benchmark](#benchmark), with default settings, the balancer finished 18 of 18 heavy tasks
in every run, swap grew by 1.5 GB at most and at least 29% of memory stayed free. Without it the
safety monitor had to stop both runs within 10 seconds, at 0 and 1 of 18.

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
agents-balancer install            # hooks for every agent found + watchdog service (dry-run)
```

`agents-balancer install --print` shows what would change. `agents-balancer uninstall` reverses
everything (removed files go to the Trash). Watch `agents-balancer status`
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
| desktop app | menu bar | AppIndicator | notification area |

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

`bench/run.py` starts 6 fake agent sessions. Each runs three heavy tasks: one real headless Blender
procedural generation (terrain and scattered rocks to `.glb`) and two memory/CPU hogs (incompressible
data), with short "thinking" commands in between. Sizing adapts to the memory available at start:
together the agents ask for about 1.2× of it.

With the balancer, every command goes through the real Claude Code hook (`agents-balancer hook
claude`, PreToolUse before the command and PostToolUse after it), so the default rules decide what is
heavy and how much it needs, exactly as for a real agent. Capacity is the default too. About one hog in
four runs under a name the rules don't know: that work is not queued, and only the watchdog can catch
it. The "unrecognized" column counts those tasks.

Safety: a monitor kills all bench processes if available memory drops below 5%, pressure stays critical
for 25 s, swap grows by 4 GB or a run takes over 15 min. At most one real Blender runs at a time in
every mode (a file lock, independent of the balancer).

```bash
python3 bench/run.py --mode baseline
python3 bench/run.py --mode agents-balancer
AGENTS_BALANCER_OFFLOAD_HOST=user@my-pc python3 bench/run.py --mode offload
python3 bench/run.py --table
```

### Results

A 16 GB / 10-core MacBook (macOS 27), with the usual apps open (browser, Claude, several agent sessions).
"Start free / load avg" shows how busy the machine was when the run started. Raw data:
[bench/results/](bench/results/).

| run | mode | load | start free / load avg | unrecognized | makespan, s | heavy ok | killed | swap growth, GB | min free | warn / critical, s | max thermal | watchdog pause/resume/kill | remote | safety stop |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2026-12-08 16:50 | agents-balancer | 6x3 (1.5 GB) | 66% / 2.6 | 3 | 395 | 18/18 | 0 | +1.2 | 29% | 12 / 0 | fair | 2/2/0 | 0 |  |
| 2026-12-08 16:58 | agents-balancer | 6x3 (1.5 GB) | 65% / 1.9 | 3 | 396 | 18/18 | 0 | +1.4 | 29% | 12 / 0 | fair | 2/2/0 | 0 |  |
| 2026-12-08 17:10 | agents-balancer | 6x3 (1.5 GB) | 62% / 2.2 | 3 | 688 | 18/18 | 0 | +1.5 | 29% | 12 / 0 | fair | 2/2/0 | 0 |  |
| 2026-12-08 17:11 | baseline | 6x3 (1.34 GB) | 42% / 1.9 | – | 3 | 0/18 | 18 | +2.0 | 4% | 0 / 1 | fair | 0/0/0 | 0 | available memory 4% |
| 2026-12-08 17:13 | baseline | 6x3 (1.5 GB) | 61% / 2.5 | – | 9 | 1/18 | 17 | +4.9 | 10% | 4 / 3 | fair | 0/0/0 | 0 | swap grew 4.9 GB |

What it shows:
- **baseline** (every agent starts its work right away): both runs were stopped by the safety monitor
  within 10 seconds, one at 4% available memory, the other after swap grew by 4.9 GB. 0 and 1 of 18
  tasks finished.
- **agents-balancer**: 18 of 18 in all three runs, swap grew by 1.2 to 1.5 GB, memory never below 29%
  available. The watchdog paused two processes per run and resumed
  them once memory recovered. It is slow: 6.5 to 11.5 minutes for work that would take under a minute
  if it fit in memory. The default rules reserve 3 GB for a generator script and 6 GB for Blender, more
  than these tasks use, so most of the time is spent waiting in the queue.
- These runs include the rest of the machine: other apps and agents were running, and their load counts.
  Only heavy commands the rules recognize wait in the queue; light commands, IDEs and browsers do not.

Earlier series are kept in `bench/results/archive-v*`. They wrapped each command with hand-picked
demands that matched the real usage instead of going through the hook, so they were faster (about 55 s
for the same 18 tasks) but did not show what the default settings do.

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
