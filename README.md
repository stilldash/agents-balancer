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
in every run, swap grew by 1.3 GB at most and at least 26% of memory stayed free. Without it, under
the same conditions, the safety monitor had to stop all three runs within 8 seconds, at 0 of 18.

> **Status: early preview.** Every commit to `main` ships a new build; the app offers it as a one-click update.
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
- **While you're away:** work marked Later starts when the screen locks, you step away, or (if you set one) during your night window.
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
| **Learned demands** | While a heavy command runs, the balancer samples the peak memory of the processes it started. After two runs of the same command (rule + project folder + executable and script name, other arguments ignored) the queue plans for the largest of its last five peaks × 1.25, between 0.25 GB and twice the rule's `mem_gb`, instead of the rule's fixed guess. A Blender render that peaks at 0.3 GB stops holding 6 GB. Runs the watchdog paused or killed are not learned. `agents-balancer status` lists them: `learned 1.4 GB from 5 runs (rule default 3 GB)`. Off: `general.learn_demands = false`. |
| **Priorities and "while you're away"** | `high > normal > low > later`, per session, project, harness or command; drag projects in the panel to order them. `later` work waits until you step away: the screen locks or you are idle for 15 min (macOS), or the night window you set starts (e.g. 01:00–07:00). One notification when it is done. Under memory pressure the watchdog pauses lower priorities first. |
| **Watchdog** | Every 10 s: available memory, pressure, swap and its growth, disk, thermal state. Ladder: pause the youngest heavy process under an agent → resume when calm → kill only if memory/disk is still critical. Never touches the agents themselves, local LLM servers or anything outside agent process trees. The app turns it on at Start; the CLI starts in dry-run. |
| **Sessions across harnesses** | Finds Claude Code, Codex, pi, Orca, Hermes, OpenCode, Gemini CLI and Cursor sessions on disk, maps live processes to them and shows which ones load the machine (CPU, memory, heavy children). `--deep` scans your home directory for session stores in non-default places. |
| **Night** | Drag a working session from **Now** onto **Night**: the whole session, the agent and everything it started, stops now and carries on by itself when the night window starts (Settings → Night and away, default 01:00). It stops using the processor and macOS can compress or swap its memory. **Wake now** brings it back early; a Mac that slept through the night wakes it on the next check. Sending a session to Night while the window is open is refused. |
| **Free standby Claude sessions** | Every open Claude Code session in the Claude desktop app keeps a process of about 200–500 MB with its MCP servers, even when nobody uses it. **Free** (one session, the ones you tick, or all quiet ones) ends that process; the chat, its sidebar section and pin stay in Claude, and the session loads again when you open it or send it a message. A session whose turn is open (it works or waits for your answer), that runs something or holds a heavy slot is never freed. Nothing is freed by itself unless you turn on **Free standby sessions automatically**: then sessions quiet for an hour (configurable) go while less than 20% of memory is available, never pinned ones, ones on screen in the last 10 minutes or ones on your never-free list. Sessions started in a terminal are freed only when you ask, since that closes the terminal. |
| **Menu-bar app** | One panel and a Settings window. Offers signed updates from GitHub releases; installs on click. Everything it does is the CLI below, bundled inside. |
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
agent (Claude Code, Codex, Gemini, Cursor, Hermes, OpenCode, pi) to add its hooks; click it again to remove them. The app runs the watchdog while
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
| Hermes | Native plugin under `$HERMES_HOME/plugins/agents-balancer` (default `~/.hermes`). Uses `hermes plugins enable` / `disable`; restart Hermes after toggling. Queue waits are capped at 20 seconds to fit the default hook timeout. | `agents-balancer install --only hermes` |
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
agents-balancer unload --list             # live Claude sessions: memory, and whether each can be freed
agents-balancer unload <id> [<id>…]       # free these (Claude Code or desktop-app ids)
agents-balancer unload --auto --dry-run   # what the automatic pass would free now
agents-balancer night <id>                # stop a session now, carry on when the night window starts
agents-balancer night --wake <id> | --list
```

## Config

`~/.config/agents-balancer/config.toml`; see [config.example.toml](config.example.toml). Main knobs:
`capacity` (blender, mem_gb, cpu_heavy), `gates`, `watchdog` thresholds, `max_active_sessions`,
`[[rules]]` (tool glob + command regex → demand), `[priorities]` rules, `[away]` (screen lock, idle minutes),
`[harnesses]` extra roots, `[offload]`.

A rule's `mem_gb` is the starting guess. With `general.learn_demands = true` (the default) each command's
real peak replaces it after two runs; the profiles live in `<state dir>/demands.json` (delete it to start
over) and `agents-balancer classify Bash "<command>"` shows the demand a call would get now.

Freeing idle Claude sessions (`[claude_sessions]`, also in Settings → Idle Claude sessions): `auto_unload`
(off), `idle_minutes` (60), `only_under_memory_pressure` (on) with `pressure_free_pct` (20), `include_pinned`
(off), `protect_focused_minutes` (10), `deny` / `allow` (folder or title patterns), `max_per_pass` (3).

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
night = false          # also run later work inside this window, even at the Mac
night_from = "01:00"
night_to = "07:00"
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
| 2026-12-08 19:49 | baseline | 6x3 (1.5 GB) | 48% / 5.6 | – | 6 | 0/18 | 18 | +4.0 | 15% | 1 / 2 | fair | 0/0/0 | 0 | swap grew 4.0 GB |
| 2026-12-08 19:57 | agents-balancer | 6x3 (1.5 GB) | 52% / 6.2 | 3 | 464 | 18/18 | 0 | -0.0 | 26% | 67 / 0 | fair | 0/0/0 | 0 |  |
| 2026-12-08 19:57 | baseline | 6x3 (1.47 GB) | 46% / 8.7 | – | 8 | 0/18 | 18 | +4.2 | 16% | 1 / 4 | fair | 0/0/0 | 0 | swap grew 4.2 GB |
| 2026-12-08 20:05 | agents-balancer | 6x3 (1.5 GB) | 56% / 12.0 | 3 | 524 | 18/18 | 0 | +0.2 | 26% | 409 / 2 | fair | 0/0/0 | 0 |  |
| 2026-12-08 20:06 | baseline | 6x3 (1.5 GB) | 49% / 7.7 | – | 6 | 0/18 | 18 | +3.1 | 1% | 0 / 2 | fair | 0/0/0 | 0 | available memory 1% |
| 2026-12-08 20:13 | agents-balancer | 6x3 (1.44 GB) | 45% / 8.0 | 3 | 454 | 18/18 | 0 | +1.3 | 28% | 322 / 0 | fair | 2/2/0 | 0 |  |

What it shows:
- The two modes ran in pairs, one right after the other, so each pair started from about the same state
  (45 to 56% memory free, load average 5 to 12 from other work on the machine).
- **baseline** (every agent starts its work right away): all three runs were stopped by the safety
  monitor within 8 seconds, two after swap grew by about 4 GB and one at 1% available memory. 0 of 18
  tasks finished.
- **agents-balancer**: 18 of 18 in all three runs, swap grew by 1.3 GB at most, memory never below 26%
  available. It is slow: 7.5 to 9 minutes. 14 of 18 tasks are done within 2.5 to 3.5 minutes; the rest
  is two agents waiting for a seat. At most 4 agent sessions hold heavy work at once
  (`max_active_sessions`), and a session keeps its seat for 5 minutes after its last heavy command
  (`session_idle_seconds`) so a build-and-test loop is not cut off. With 6 agents, two of them wait
  for that.
- These runs include the rest of the machine: other apps and agents were running, and their load counts.
  Only heavy commands the rules recognize wait in the queue; light commands, IDEs and browsers do not.

Earlier series are kept in `bench/results/archive-v*`. `archive-v4` ran before a bench bug was fixed:
a fake agent took its one-Blender file lock before asking the hook, so while it waited for a seat it
kept every other agent's Blender waiting too (runs took up to 11.5 minutes). `archive-v1` to `v3` wrapped each command with hand-picked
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
- MCP clients cooperate voluntarily; only hooks (Claude Code, Codex, Gemini, Cursor, Hermes, OpenCode, pi) enforce
  the queue. Some Cursor CLI builds ignore the user-level `~/.cursor/hooks.json`; the Cursor app reads it.
- Offload needs jobs that declare their inputs and outputs; it does not move arbitrary shell commands.

## License

MIT
