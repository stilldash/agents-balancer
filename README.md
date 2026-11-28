# agents-balancer

A local resource balancer for AI coding agents. Open as many Claude Code, pi or Orca sessions as you
like before going to bed: before a heavy action (a Blender run, a procedural-generation script, a
build) each session waits for a slot, and a watchdog keeps the machine out of swap death, thermal
throttling and full disks. There is no central task list: sessions queue themselves.

Built for a 16 GB MacBook that used to swap, spin its fans at full speed and freeze when a few agents
started Blender at the same time.

```
$ agents-balancer status
memory normal (41% free)  swap 2.1 GB  thermal nominal  disk 98.0 GB free  gate: open
capacity: blender 1/1  mem_gb 9/9.6  cpu_heavy 2/3
sessions holding work: 2/4  agent processes: 7
  RUN  cc-01Mxgv7Hb46ib8  52s  {'blender': 1, 'mem_gb': 6, 'cpu_heavy': 1}  blender-cli: blender -b -P gen_city.py
  RUN  pi-call_8f2a       11s  {'mem_gb': 3, 'cpu_heavy': 1}  python-gen: python3 tools/procgen_props.py
  WAIT cc-01Q7sd2Lk0aa3b  40s  {'blender': 1, 'mem_gb': 2}  blender-mcp: mcp__blender__execute_blender_code
```

## How it works

```
 Claude Code ──PreToolUse hook──┐
 pi / Orca ────tool_call ext────┼──> slot queue (state.json + flock) <──── watchdog (launchd, every 10 s)
 any script ───agents-balancer run───┘     blender=1, mem_gb, cpu_heavy,         memory, swap, disk, thermal
                                      gates, session ceiling                pause → resume → kill
```

1. **Slots.** Rules in the config map tool calls to demands, e.g. `blender -b …` →
   `{blender: 1, mem_gb: 6, cpu_heavy: 1}`, any `mcp__blender__*` tool → `{blender: 1, mem_gb: 2}`.
   A call waits until its demand fits the capacity *and* the machine is healthy (available memory,
   swap, disk, thermal state). Queueing is FIFO with backfill: a build may pass a waiting Blender job
   but never takes the Blender slot from it.
2. **Leases always come back.** Released when the tool call ends; if the heavy process keeps running
   in the background (`blender … &`, Claude's background shells) the lease lasts until it exits; if
   the agent dies, the slot is freed; a 4 h TTL catches the rest.
3. **Soft ceiling.** At most `max_active_sessions` sessions do heavy work at once; the others wait
   before their first heavy action. Light work (reading, editing, tests) is never blocked.
4. **Watchdog.** If memory runs out anyway (work started outside agents-balancer, a job bigger than
   declared), it pauses (`SIGSTOP`) the youngest heavy process running under an agent, resumes it
   when things calm down, and kills only if pausing did not help and memory/disk is still critical.
   It never touches the agent processes themselves, local LLM servers or anything outside agent
   process trees. **It is dry-run by default.**

Metrics come without sudo: `kern.memorystatus_level` (available %), `kern.memorystatus_vm_pressure_level`,
`vm.swapusage`, `NSProcessInfo.thermalState`, per-process physical footprint via `proc_pid_rusage`.
Fan RPM is not available without root and is not used. Design notes: [docs/decisions.md](docs/decisions.md).

## Install

Requirements: macOS, Linux or Windows, Python 3.11+. `psutil` is used when installed (required on
Windows; optional on macOS/Linux). `node` only for running the pi-extension test.

```bash
git clone <this repo> ~/agents-balancer && cd ~/agents-balancer
./install.sh            # CLI + Claude Code hooks + pi extension + watchdog in dry-run
```

Without a checkout (any OS, including Windows): `pip install .` then `agents-balancer install`
(`--only claude,pi,service`, `--enforce`, `--with-tray`, `--print`); `agents-balancer uninstall` reverses it.
`install.sh` / `uninstall.sh` are thin wrappers around these commands that also add the CLI symlink.

What it changes (all reversible with `./uninstall.sh`, which moves removed files to the trash;
on Windows they are renamed to `*.bak`):

| piece | where |
|---|---|
| CLI | symlink `~/.local/bin/agents-balancer` |
| config | `~/.config/agents-balancer/config.toml` (copied from `config.example.toml` if absent) |
| Claude Code | adds 4 hook entries to `~/.claude/settings.json` (backup `settings.json.bak-agents-balancer`); nothing else in the file is touched |
| pi / Orca | symlink `~/.pi/agent/extensions/agents-balancer.ts` |
| watchdog | macOS: launchd agent `dev.agents-balancer.watchdog` (log `~/.local/state/agents-balancer/watchdog.log`); Linux: systemd --user unit `dev.agents-balancer.watchdog.service`; Windows: logon task `dev.agents-balancer.watchdog` (`pythonw -m agents_balancer watchdog`). Manage alone with `agents-balancer service install\|uninstall\|status` |

Options: `--only claude,pi,service`, `--with-tray`, `--enforce` (watchdog really signals), `--print` (show, change nothing).
Watch `agents-balancer status` and the watchdog log for a night or two in dry-run, then
`./install.sh --enforce` (or `enforce = true` in the config).

### Claude Code by hand

Use [integrations/claude/settings.example.json](integrations/claude/settings.example.json) in
`~/.claude/settings.json` or a project's `.claude/settings.json`. The PreToolUse hook needs a large
`timeout` (3600) because it *is* the wait; after `hook_wait_seconds` (3300) it denies the call with
"retry later". Verified on Claude Code 2.1: the hook blocks the tool call for as long as it runs.

### pi and Orca

Copy or symlink [integrations/pi/agents-balancer.ts](integrations/pi/agents-balancer.ts) into
`~/.pi/agent/extensions/` (or a project's `.pi/extensions/`) and `/reload`. Orca runs pi with the
same agent directory, so it is covered. Waiting calls show `⏳ waiting …` in pi's footer; Esc cancels.

### Anything else

```bash
agents-balancer run -- blender -b -P gen.py           # demand from the rules
agents-balancer run -d mem_gb=4,cpu_heavy=1 -- ./bake.sh
agents-balancer acquire -d blender=1 --owner-pid $$   # → {"granted": true, "lease": "…"}; then
agents-balancer release <lease>
```

## Config

`~/.config/agents-balancer/config.toml`; see [config.example.toml](config.example.toml). Main knobs:
`capacity` (blender, mem_gb, cpu_heavy), `gates`, `watchdog` thresholds, `max_active_sessions`, and
`[[rules]]` (tool glob + command regex → demand, plus a process regex that keeps the lease alive while
a background process runs).

## Offload (optional)

`agents-balancer offload` runs a heavy job on another machine over ssh (Windows with PowerShell or POSIX)
and falls back to the local queue when that machine is unreachable, short on memory, lacks Blender
or already runs one. The core never loads this module.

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

Files given with `--upload` are copied to a scratch dir on the remote (`%TEMP%\agents-balancer\<job>`),
`--download` paths are copied back into `--dest` (default `.`), and the scratch dir is removed.
Placeholders: `{blender}`, `{python}`, upload basenames, download names. ssh connections are reused
for 5 minutes (a fresh VPN handshake costs seconds).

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

Covers the queue (exclusivity, budgets, FIFO/backfill, dead owners, background-process tracking,
ceiling, gates), the watchdog ladder on real child processes (pause/resume/kill, dry-run, protection
lists, thermal never kills), the Claude Code hook and pi protocol end to end through the CLI, the pi
extension loaded in node with a fake pi API, settings merge/unmerge, and offload policy.

## Limitations

- Metrics are tuned on macOS; Linux (PSI, /proc, /sys/class/thermal) is tested in a container, Windows
  (psutil) is not yet tested on a real machine. Thermal state is unknown on Windows.
- Rules are regexes over the command text: `bash run_everything.sh` that starts Blender inside is not
  recognised unless a rule matches it. The watchdog still sees the Blender process.
- Pausing a process does not free its memory; only the kill step does.
- Offload needs jobs that declare their inputs and outputs; it does not move arbitrary shell commands.

## License

MIT
