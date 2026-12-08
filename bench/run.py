"""Reproducible "night" workload: N fake agents with synthetic heavy tasks, with and without agents-balancer.

    python3 bench/run.py --mode baseline
    python3 bench/run.py --mode agents-balancer
    python3 bench/run.py --mode offload      # needs AGENTS_BALANCER_OFFLOAD_HOST=user@host (ssh key auth)
    python3 bench/run.py --table             # print the markdown table of saved runs

Sizing adapts to the memory that is free when the run starts, so the same command is safe on a
loaded 16 GB laptop and still meaningful: the agents together ask for ~1.2x the available memory.

Safety (every mode): a monitor kills every bench process if available memory drops below 5%,
pressure stays critical for 25 s, swap grows by more than 4 GB, or the run exceeds --max-seconds.
Such a run is recorded as aborted; its killed tasks count as kills. Only bench processes are
ever signalled, and at most one real Blender runs at a time (file lock).
"""
from __future__ import annotations

import argparse
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
from agents_balancer import metrics  # noqa: E402

RESULTS = HERE / "results"
RAM_GB = metrics.os.sysconf("SC_PAGE_SIZE") * metrics.os.sysconf("SC_PHYS_PAGES") / 2**30


def workload(agents: int, tasks: int, hog_gb: float, seed: int) -> list[list[dict]]:
    rnd = random.Random(seed)
    plan = []
    for a in range(agents):
        ts = [{"kind": "blender", "detail": rnd.choice([6, 7]), "seed": rnd.randint(1, 999)}]
        for _ in range(tasks - 1):
            # about one hog in four is a heavy command the default rules do not recognize
            ts.append({"kind": "hog", "gb": round(hog_gb * rnd.uniform(0.75, 1.25), 2),
                       "seconds": rnd.randint(8, 14), "known": rnd.random() >= 0.25})
        rnd.shuffle(ts)
        out = []
        for t in ts:  # agents think between tool calls
            out += [{"kind": "light", "seconds": round(rnd.uniform(0.5, 2.0), 1)}, t]
        plan.append(out)
    return plan


def bench_config(path: Path, start: metrics.Snapshot, avail_gb: float, offload_host: str | None) -> None:
    # The product defaults: default capacity and rules (the hook classifies every command), gates at 20%
    # available and pause at 10%, tightened only when the machine starts already loaded by other work, so
    # the bench never pushes it below where it started minus ~12 points. The fake agents stand in for
    # agent processes, so the watchdog treats their children as agent work.
    gate_free = max(10, min(20, start.free_pct - 12))
    lines = [
        "[general]", "max_active_sessions = 4", "poll_seconds = 2",
        "[gates]", f"min_free_pct = {gate_free}", f"max_swap_gb = {round(start.swap_gb + 2.5, 1)}",
        "min_disk_free_gb = 5", "max_thermal_state = 1",
        "[watchdog]", f"pause_free_pct = {max(6, min(10, start.free_pct - 18))}", f"resume_free_pct = {gate_free}",
        f"pause_swap_gb = {round(start.swap_gb + 3.5, 1)}", "pause_swap_growth_gb_per_min = 1.5",
        "kill_after_seconds = 45", "heavy_min_rss_mb = 300", "resume_calm_ticks = 2",
        "agent_process = ['bench/agent\\.py']",
    ]
    if offload_host:
        lines += ["[offload]", "enabled = true", f'host = "{offload_host}"', 'policy = "spill"',
                  "min_free_gb = 12", "max_remote_jobs = 2"]
    path.write_text("\n".join(lines) + "\n")


def run(args) -> dict:
    start = metrics.snapshot()
    start_load = round(os.getloadavg()[0], 1)
    deadline = time.time() + args.wait_calm
    while start.pressure >= 4 or start.free_pct < 20:
        if time.time() > deadline:
            sys.exit(f"refusing to start: memory {metrics.PRESSURE_NAMES[start.pressure]}, {start.free_pct}% available")
        time.sleep(10)
        start = metrics.snapshot()
    avail_gb = RAM_GB * start.free_pct / 100
    hog_gb = args.hog_gb or round(min(1.5, max(0.4, avail_gb * 1.2 / args.agents)), 2)
    plan = workload(args.agents, args.tasks, hog_gb, args.seed)
    work = Path(tempfile.mkdtemp(prefix="agents-balancer-bench-"))
    env = dict(os.environ, AGENTS_BALANCER_HOME=str(work / "home"), BENCH_BLENDER_LOCK=str(work / "blender.lock"),
               BENCH_OUT=str(work / "out"), AGENTS_BALANCER_CONFIG=str(work / "config.toml"))
    env.pop("AGENTS_BALANCER_FAKE_METRICS", None)
    host = os.environ.get("AGENTS_BALANCER_OFFLOAD_HOST") if args.mode == "offload" else None
    if args.mode == "offload" and not host:
        sys.exit("offload mode needs AGENTS_BALANCER_OFFLOAD_HOST")
    bench_config(work / "config.toml", start, avail_gb, host)
    results = work / "tasks.jsonl"
    print(f"[{args.mode}] {args.agents} agents x {args.tasks} heavy tasks, hog ~{hog_gb} GB, "
          f"start: {start.free_pct}% free, swap {start.swap_gb:.1f} GB", flush=True)

    watchdog = None
    if args.mode != "baseline":
        watchdog = subprocess.Popen([str(ROOT / "bin" / "agents-balancer"), "watchdog", "--enforce", "--interval", "2",
                                     "--only-tree", str(os.getpid())], env=env,
                                    stdout=open(work / "watchdog.log", "w"), stderr=subprocess.STDOUT)
    t0 = time.time()
    procs = [subprocess.Popen([sys.executable, str(HERE / "agent.py"), f"agent{a}", args.mode, json.dumps(plan[a]),
                               str(results)], env=env, start_new_session=True)
             for a in range(args.agents)]
    samples, crit_since, aborted = [], None, None
    while any(p.poll() is None for p in procs):
        s = metrics.snapshot()
        samples.append(s.as_dict() | {"pressure_level": s.pressure, "thermal_level": s.thermal})
        crit_since = (crit_since or s.t) if s.pressure >= 4 else None
        why = None
        if s.free_pct < 5:
            why = f"available memory {s.free_pct}%"
        elif crit_since and s.t - crit_since > 25:
            why = "pressure critical > 25 s"
        elif s.swap_gb - start.swap_gb > 4:
            why = f"swap grew {s.swap_gb - start.swap_gb:.1f} GB"
        elif s.t - t0 > args.max_seconds:
            why = "time limit"
        if why:
            aborted = why
            print(f"  SAFETY STOP: {why}", flush=True)
            for p in procs:
                try:
                    os.killpg(p.pid, signal.SIGCONT)
                    os.killpg(p.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            break
        time.sleep(1)
    for p in procs:
        p.wait()
    makespan = time.time() - t0
    if watchdog:
        watchdog.send_signal(signal.SIGTERM)
        watchdog.wait(timeout=30)

    recs = [json.loads(line) for line in results.read_text().splitlines()] if results.exists() else []
    heavy = [r for r in recs if r["kind"] != "light"]
    total_heavy = args.agents * args.tasks
    events = []
    ev = work / "home" / "events.log"
    if ev.exists():
        events = [json.loads(line) for line in ev.read_text().splitlines()]

    def dur(pred):
        sec = 0.0
        for a, b in zip(samples, samples[1:]):
            if pred(a):
                sec += b["t"] - a["t"]
        return round(sec, 1)

    res = {
        "mode": args.mode, "when": time.strftime("%Y-%m-%d %H:%M"), "agents": args.agents, "tasks": args.tasks,
        "seed": args.seed, "hog_gb": hog_gb, "start_free_pct": start.free_pct, "start_swap_gb": round(start.swap_gb, 2),
        "start_load": start_load, "cores": os.cpu_count(),
        "makespan_s": round(makespan, 1), "aborted": aborted,
        "heavy_ok": sum(1 for r in heavy if r["ok"]), "heavy_total": total_heavy,
        "killed": sum(1 for r in heavy if r["signal"]) + (total_heavy - len(heavy) if aborted else 0),
        "peak_swap_growth_gb": round(max((s["swap_gb"] for s in samples), default=start.swap_gb) - start.swap_gb, 2),
        "min_free_pct": min((s["free_pct"] for s in samples), default=start.free_pct),
        "warn_s": dur(lambda s: s["pressure_level"] == 2), "critical_s": dur(lambda s: s["pressure_level"] >= 4),
        "max_thermal": metrics.THERMAL_NAMES.get(max((s["thermal_level"] for s in samples), default=-1)),
        "remote_tasks": sum(1 for r in heavy if r.get("where") == "remote"),
        # heavy tasks the default rules did not recognize: in agents-balancer mode they ran unqueued
        "unrecognized": (sum(1 for r in heavy if "rule" in r and not r["rule"])
                         if args.mode == "agents-balancer" else None),
        "denied": sum(1 for r in heavy if r.get("denied")),
        "watchdog": {k: sum(1 for e in events if e["event"] == f"watchdog-{k}") for k in ("pause", "resume", "kill")},
        "mean_queue_wait_s": round(sum(e.get("waited", 0) for e in events if e["event"] == "grant") /
                                   max(1, sum(1 for e in events if e["event"] == "grant")), 1),
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{time.strftime('%Y%m%d-%H%M%S')}-{args.mode}.json").write_text(
        json.dumps(res | {"samples": samples, "tasks_detail": recs}, indent=1))
    print(json.dumps(res, indent=1))
    return res


def table() -> str:
    rows = []
    for f in sorted(RESULTS.glob("*.json")):
        r = json.loads(f.read_text())
        wd = r["watchdog"]
        un = r.get("unrecognized")
        rows.append(f"| {r['when']} | {r['mode']} | {r['agents']}x{r['tasks']} ({r['hog_gb']} GB) | "
                    f"{r['start_free_pct']}% / {r.get('start_load', '–')} | {'–' if un is None else un} | "
                    f"{r['makespan_s']:.0f} | "
                    f"{r['heavy_ok']}/{r['heavy_total']} | {r['killed']} | {r['peak_swap_growth_gb']:+.1f} | "
                    f"{r['min_free_pct']}% | {r['warn_s']:.0f} / {r['critical_s']:.0f} | {r['max_thermal']} | "
                    f"{wd['pause']}/{wd['resume']}/{wd['kill']} | {r.get('remote_tasks', 0)} | {r['aborted'] or ''} |")
    head = ("| run | mode | load | start free / load avg | unrecognized | makespan, s | heavy ok | killed | "
            "swap growth, GB | min free | warn / critical, s | max thermal | watchdog pause/resume/kill | remote | "
            "safety stop |\n|" + "---|" * 15)
    return head + "\n" + "\n".join(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["baseline", "agents-balancer", "offload"])
    ap.add_argument("--agents", type=int, default=6)
    ap.add_argument("--tasks", type=int, default=3, help="heavy tasks per agent (one of them is a Blender run)")
    ap.add_argument("--hog-gb", type=float)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--max-seconds", type=float, default=900)
    ap.add_argument("--wait-calm", type=float, default=600, help="wait this long for a calm machine before starting")
    ap.add_argument("--table", action="store_true")
    a = ap.parse_args()
    if a.table:
        print(table())
    else:
        run(a)
