# Design decisions

Short records of the judgment calls made while building agents-balancer. Newest last.

## 1. Deterministic daemon, no LLM in the loop
Resource control has to react in seconds and must be predictable at 3 a.m. A rules + thresholds
loop does this; an LLM scheduler would add latency, cost and its own memory use.

## 2. Python 3.11+ stdlib only, one JSON state file under `flock`
No server process to keep alive, no port (8765 stays free), nothing to `pip install`. Every client
(hook, pi extension, `agents-balancer run`, watchdog) takes the lock, cleans up dead entries, decides,
writes. Operations are tiny, so contention is irrelevant at agent scale (dozens of calls/minute).
`tomllib` for config is why 3.11 is the floor.

## 3. Lease lifetime: release + pid liveness + "tracked" soft release + TTL
A slot must come back even if the client dies. Layers:
- explicit release (PostToolUse / PostToolUseFailure / pi `tool_execution_end`);
- owner pid gone → freed (owner is the long-lived agent process, found by walking up the process tree,
  not the short-lived hook process);
- *soft* release: when the tool call returns but a matching heavy process (e.g. `blender ... &`, or a
  Claude `run_in_background` shell) is still running under the agent, the lease stays until it exits;
- hard TTL (`lease_max_seconds`, 4 h) as the last resort.

## 4. Claude Code: block inside PreToolUse, don't rewrite the command
Verified on Claude Code 2.1.x: a PreToolUse command hook with `"timeout": 300` blocked a Bash call
for 75 s and the tool then ran normally; `PostToolUseFailure` fires for failed commands; hook input
carries `tool_use_id` and `session_id`. So the hook simply waits (timeout 3600 s, internal wait
3300 s, then `permissionDecision: deny` with a "retry later" reason). Rewriting the command through
`updatedInput` was rejected: it needs `permissionDecision: allow` (skips the user's permission
prompts) and the wait would count against the Bash tool's own timeout.

## 5. pi / Orca: one extension
pi's `tool_call` handlers are awaited and may return `{block, reason}`; `tool_execution_end` fires for
every finalized call. Orca starts pi with `PI_CODING_AGENT_DIR=~/.pi/agent` (checked on a running
Orca session), so the global extension covers Orca too. The extension shells out to
`agents-balancer hook pi` (one ~60 ms Python start per bash/blender call) so all policy lives in one place.
If agents-balancer is missing or errors, the extension lets the call through.

## 6. FIFO with backfill
Strict FIFO starves small jobs behind a Blender run; free-for-all starves Blender. A later request may
pass an earlier waiting one only if it needs none of the resources the earlier one is short of.

## 7. Gates: available-memory %, not the "warn" pressure level
On a 16 GB Mac with a few agents open, `kern.memorystatus_vm_pressure_level` sits at *warn* for hours
while 30%+ memory is available; gating on it would block everything. Gates use
`kern.memorystatus_level` (available %), absolute swap and critical pressure. Swap on macOS stays
allocated long after a spike, so the watchdog's swap trigger is *growth per minute*, plus a high
absolute ceiling. When nothing of ours is running, soft gates are ignored so the queue always makes
progress (critical pressure and low disk still block).

## 8. Memory numbers: physical footprint, not RSS
`ps` RSS misses compressed/swapped pages — the memory that actually hurts. The watchdog reads
`ri_phys_footprint` via `proc_pid_rusage` (libproc, no sudo); it matches Activity Monitor's "Memory".
Observed live: three 5 GB Python jobs from other agents showed far less in RSS.

## 9. Thermal without sudo
`powermetrics` and fan RPM need root/SMC. `NSProcessInfo.thermalState` (nominal/fair/serious/critical)
is readable through the ObjC runtime via ctypes, and is what macOS itself uses to throttle. Fan RPM is
not reported. Thermal pressure only ever pauses, never kills.

## 10. The ladder
pause (SIGSTOP the youngest heavy process with its subtree) → resume oldest-paused after N calm ticks →
kill (SIGTERM, then SIGKILL after 5 s) the youngest paused process only if a memory/disk trigger is
still firing after `kill_after_seconds`. Candidates are descendants of agent processes or lease
owners; agent processes, their ancestors and `never_touch` (local LLM servers, the Claude/Orca apps,
shells, ssh, git) are never signalled. Pausing does not free memory but stops it growing and stops
CPU/heat; the kill step exists because only exiting frees memory. On exit the watchdog resumes
everything it paused. Default is dry-run.

## 11. Session ceiling = "admitted sessions"
"More than N open sessions → new ones wait before their first heavy action" is implemented as: a
session is admitted when it gets its first heavy lease and stays admitted while its agent process
lives. At most `max_active_sessions` admitted sessions; light work is never blocked. Counting raw
open agent windows would penalise idle sessions that never do heavy work.

## 12. Offload is explicit and separate
`offload.py` is imported only by `agents-balancer offload`. Transparent offload of arbitrary Bash commands
is unsafe (unknown inputs/outputs, different OS), so jobs declare uploads/downloads and use
placeholders (`{blender}`, `{gen.py}`, `{out}`). Remote commands go through PowerShell
`-EncodedCommand` (no quoting bugs) and reuse one ssh connection (ControlMaster; the VPN handshake
alone took ~4 s). If the remote is unreachable, short on RAM, lacks Blender or already runs one, the
job runs locally through the normal queue. Policies: `auto` (remote first), `spill` (local first),
`remote`, `local`. The remote is only read (free RAM, running Blender count) and given a scratch dir
under `%TEMP%`, which is removed after the job.

## 13. Benchmark sizing adapts to free memory
The benchmark asks for ~1.2× the memory available at start, with incompressible data (random bytes:
the first pilot used zero pages and the memory compressor absorbed it, which measured nothing).
A safety monitor stops a run on <5% available, >25 s critical pressure, >4 GB swap growth or a time
limit. Real Blender runs are serialized by a bench-wide file lock in every mode, including baseline,
so the "one real Blender at a time" rule never depends on the code under test.

## 14. Benchmark gates follow the product defaults
The first calm-machine series used a bench gate of "available at start − 12 points" (61% on a calm
machine), which with headroom projection let only one 1.5 GB hog run at a time and made agents-balancer
look 4× slower than baseline. The bench now uses the real defaults (gate 20%, pause 10%) and only
tightens them when the machine starts already loaded. That series is kept in `bench/results/archive-v2`.

## 15. Platform layer: Linux and Windows
Linux has no "available %" sysctl, so `free_pct` is MemAvailable / MemTotal and pressure comes from
PSI (`/proc/pressure/memory`): `full avg10 > 10` (all tasks stalled on memory) or < 5% available is
critical, `some avg10 > 10` is warn. Without PSI and on Windows pressure is derived from available %
alone (< 5% critical, < 10% warn). Linux footprint is VmRSS + VmSwap, the closest cheap analogue of
macOS's physical footprint (it counts pages pushed out to swap). Linux thermal maps the hottest zone
against its own trip points (active -> fair, passive -> serious, hot/critical -> critical); Windows
thermal is unknown (-1) because there is no unprivileged API. The Windows watchdog is a Task Scheduler
logon task registered from XML rather than `schtasks /SC ONLOGON` flags: the flag form defaults to
"don't start on battery" and a 72-hour run limit, both wrong for a daemon. If the task can't be
created, a hidden-window script in the Startup folder is used. A Windows task is ended with
TerminateProcess, so `uninstall` resumes anything still recorded as paused after stopping it.
