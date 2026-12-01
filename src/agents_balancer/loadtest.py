"""Load test: fake agents that all want heavy work at once, run through the real queue.

    agents-balancer loadtest                      # 4 agents x 3 tasks, sized to the free memory
    agents-balancer loadtest --agents 6 --gb 2 --seconds 20
    agents-balancer loadtest --mode baseline      # same work without the queue, for comparison
    agents-balancer loadtest --status | --stop

Each fake agent is a process that, per task, thinks for a moment, asks the queue for a slot
(`mem_gb` = the task's size, `cpu_heavy` = 1) and then runs a hog: a child that allocates the memory
(random bytes, so the OS cannot compress it away) and burns one CPU core. The menu-bar panel shows the
agents queueing, the watchdog reacts to the pressure (dry-run unless enforce is on) and the morning
report counts the tasks.

Safety: only processes this command started are ever signalled. The run stops itself when available
memory drops below 5 %, pressure stays critical for 20 s, swap grows by more than 4 GB, or it exceeds
--max-minutes. Sizing defaults to ~1.3x the memory that is free when the run starts, so it creates
real contention without freezing the machine.
"""
from __future__ import annotations

import json
import math
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config as cfgmod
from . import metrics

PRIORITY_CYCLE = ["normal", "high", "low", "normal", "normal", "low"]
STATE = "loadtest.json"


# ---------------------------------------------------------------- helpers
def _self() -> list[str]:
    from .service import self_argv
    return self_argv()


def state_path(home: Path | None = None) -> Path:
    return (home or cfgmod.home()) / STATE


def read_state(home: Path | None = None) -> dict:
    try:
        st = json.loads(state_path(home).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"status": "idle"}
    if st.get("status") == "running" and not metrics.pid_alive(int(st.get("pid", 0))):
        st["status"] = "stopped"
    return st


def _write_state(st: dict, home: Path | None = None) -> None:
    p = state_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def available_gb() -> float:
    s = metrics.snapshot()
    return max(0.5, cfgmod.physical_ram_gb() * s.free_pct / 100)


def plan(agents: int, tasks: int, gb: float | None, seconds: float, seed: int = 7) -> dict:
    """Per-agent task lists. Without `gb` the tasks together ask ~1.3x the free memory."""
    avail = available_gb()
    if gb is None:
        gb = round(min(3.0, max(0.5, avail * 1.3 / max(1, agents))), 1)
    rnd = random.Random(seed)
    out = []
    for a in range(agents):
        ts = [{"gb": round(gb * rnd.uniform(0.8, 1.2), 2), "seconds": round(seconds * rnd.uniform(0.8, 1.2), 1),
               "think": round(rnd.uniform(0.5, 3.0), 1)} for _ in range(tasks)]
        out.append({"id": f"loadtest-{a + 1}", "priority": PRIORITY_CYCLE[a % len(PRIORITY_CYCLE)], "tasks": ts})
    return {"available_gb": round(avail, 1), "gb": gb, "agents": out}


def _kill_tree(pid: int, grace: float = 3.0) -> None:
    """Terminate `pid` and everything under it (only ever called on processes we started)."""
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            root = psutil.Process(pid)
            procs = root.children(recursive=True) + [root]
        except psutil.Error:
            return
        for p in procs:
            try:
                if os.name != "nt":
                    p.send_signal(signal.SIGCONT)  # a watchdog-paused hog must be able to die
                p.terminate()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(procs, timeout=grace)
        for p in alive:
            try:
                p.kill()
            except psutil.Error:
                pass
        return
    procs = metrics.process_table()
    pids = list(metrics.descendants(procs, pid)) + [pid]
    for p in pids:
        try:
            os.kill(p, signal.SIGCONT)
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass


# ---------------------------------------------------------------- hog (one heavy task)
def hog(gb: float, seconds: float) -> int:
    chunk = 64 * 2**20
    base = os.urandom(chunk)
    chunks = [bytearray(base) for _ in range(max(1, int(gb * 2**30 / chunk)))]
    x, i = 0, 0
    end = time.time() + seconds
    while time.time() < end:
        c = chunks[i % len(chunks)]
        x ^= c[(i * 4096) % len(c)]
        for _ in range(20000):
            x = (x * 1103515245 + 12345) & 0xFFFFFFFF
        i += 1
    return 0


# ---------------------------------------------------------------- one fake agent
def agent(spec: dict, mode: str, results: Path) -> int:
    from .slots import Queue
    cfg = cfgmod.load()
    q = Queue(cfg)
    child: subprocess.Popen | None = None

    def stop(*_):
        if child and child.poll() is None:
            child.terminate()
        raise SystemExit(143)
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)

    for n, t in enumerate(spec["tasks"]):
        time.sleep(t["think"])
        label = f"loadtest: hog {t['gb']} GB {t['seconds']:.0f}s"
        lid, t0 = None, time.time()
        if mode == "balanced":
            demand = {"mem_gb": max(1, math.ceil(t["gb"])), "cpu_heavy": 1}
            lid = q.acquire(demand, os.getpid(), label=label, session=spec["id"], priority=spec["priority"],
                            timeout=3600)
        waited = time.time() - t0
        try:
            t1 = time.time()
            child = subprocess.Popen(_self() + ["loadtest-hog", str(t["gb"]), str(t["seconds"])])
            rc = child.wait()
            child = None
        finally:
            if lid:
                q.release(lid)
        rec = {"agent": spec["id"], "task": n, "gb": t["gb"], "waited_s": round(waited, 1),
               "ran_s": round(time.time() - t1, 1), "rc": rc, "t": time.time()}
        with open(results, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    return 0


# ---------------------------------------------------------------- controller
def run(agents: int = 4, tasks: int = 3, gb: float | None = None, seconds: float = 15, mode: str = "balanced",
        max_minutes: float = 15, log=print) -> dict:
    home = cfgmod.home()
    cur = read_state(home)
    if cur.get("status") == "running":
        return {"ok": False, "message": f"a load test is already running (pid {cur.get('pid')})"}
    p = plan(agents, tasks, gb, seconds)
    results = home / "loadtest-results.jsonl"
    results.unlink(missing_ok=True)
    st = {"status": "running", "pid": os.getpid(), "started": time.time(), "mode": mode, "agents": agents,
          "tasks": tasks, "gb": p["gb"], "seconds": seconds, "available_gb": p["available_gb"], "done": 0,
          "total": agents * tasks, "why": None}
    _write_state(st, home)
    from .slots import Queue
    q = Queue(cfgmod.load())
    q.log("loadtest-start", mode=mode, agents=agents, tasks=tasks, gb=p["gb"])
    log(f"agents-balancer loadtest ({mode}): {agents} agents x {tasks} tasks of ~{p['gb']} GB / {seconds:.0f}s; "
        f"{p['available_gb']} GB available now")

    procs: list[subprocess.Popen] = []
    stop = {"why": None}

    def on_signal(*_):
        stop["why"] = "stopped"
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)

    s0 = metrics.snapshot()
    min_free, max_swap, crit_since = s0.free_pct, s0.swap_gb, None
    t0 = time.time()
    for spec in p["agents"]:
        procs.append(subprocess.Popen(_self() + ["loadtest-agent", "--mode", mode, "--results", str(results),
                                                 "--spec", json.dumps(spec)]))
    try:
        while any(pr.poll() is None for pr in procs) and not stop["why"]:
            time.sleep(1)
            s = metrics.snapshot()
            min_free, max_swap = min(min_free, s.free_pct), max(max_swap, s.swap_gb)
            crit_since = (crit_since or time.time()) if s.pressure >= 4 else None
            if s.free_pct < 5:
                stop["why"] = f"safety: available memory {s.free_pct:.0f}%"
            elif crit_since and time.time() - crit_since > 20:
                stop["why"] = "safety: memory pressure critical for 20 s"
            elif s.swap_gb - s0.swap_gb > 4:
                stop["why"] = f"safety: swap grew by {s.swap_gb - s0.swap_gb:.1f} GB"
            elif time.time() - t0 > max_minutes * 60:
                stop["why"] = f"time limit {max_minutes:g} min"
            done = _count(results)
            if done != st["done"]:
                st["done"] = done
                _write_state(st, home)
                log(f"  {done}/{st['total']} tasks done, available memory {s.free_pct:.0f}%")
    finally:
        for pr in procs:
            if pr.poll() is None:
                _kill_tree(pr.pid)
    recs = _records(results)
    waits = sorted(r["waited_s"] for r in recs)
    st |= {"status": "aborted" if stop["why"] else "finished", "why": stop["why"], "finished": time.time(),
           "done": len(recs), "wall_s": round(time.time() - t0, 1), "min_free_pct": round(min_free, 1),
           "swap_growth_gb": round(max_swap - s0.swap_gb, 2),
           "max_wait_s": waits[-1] if waits else 0, "median_wait_s": waits[len(waits) // 2] if waits else 0,
           "failed": sum(1 for r in recs if r["rc"] != 0)}
    _write_state(st, home)
    q.log("loadtest-end", **{k: st[k] for k in ("mode", "status", "why", "done", "total", "wall_s", "min_free_pct",
                                               "swap_growth_gb", "max_wait_s")})
    log(render(st))
    return {"ok": True, "message": render(st), "state": st}


def _records(results: Path) -> list[dict]:
    try:
        return [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines() if line.strip()]
    except FileNotFoundError:
        return []


def _count(results: Path) -> int:
    return len(_records(results))


def render(st: dict) -> str:
    if st.get("status") in (None, "idle"):
        return "no load test has run yet"
    head = {"running": "running", "finished": "finished", "aborted": f"stopped ({st.get('why')})",
            "stopped": "stopped"}.get(st["status"], st["status"])
    out = (f"load test {head}: {st.get('done', 0)}/{st.get('total', 0)} tasks, mode {st.get('mode')}, "
           f"~{st.get('gb')} GB each")
    if "wall_s" in st:
        out += (f"; {st['wall_s']:.0f}s wall, lowest available memory {st['min_free_pct']}%, "
                f"swap +{st['swap_growth_gb']} GB, longest wait {st['max_wait_s']:.0f}s")
        if st.get("failed"):
            out += f", {st['failed']} tasks failed"
    return out


def start_background(agents: int = 4, tasks: int = 3, gb: float | None = None, seconds: float = 15,
                     mode: str = "balanced") -> dict:
    """Start a run detached from the caller (the panel's button)."""
    if read_state().get("status") == "running":
        return {"ok": False, "message": "a load test is already running"}
    argv = _self() + ["loadtest", "--agents", str(agents), "--tasks", str(tasks), "--seconds", str(seconds),
                      "--mode", mode] + (["--gb", str(gb)] if gb else [])
    log = cfgmod.home() / "loadtest.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w", encoding="utf-8") as out:
        kw: dict = {"stdin": subprocess.DEVNULL, "stdout": out, "stderr": subprocess.STDOUT}
        if os.name == "nt":
            kw["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            kw["start_new_session"] = True
        subprocess.Popen(argv, **kw)
    for _ in range(30):  # wait until the controller wrote its state
        if read_state().get("status") == "running":
            break
        time.sleep(0.1)
    return {"ok": True, "message": f"load test started: {agents} agents x {tasks} tasks"}


def stop_running() -> dict:
    st = read_state()
    if st.get("status") != "running":
        return {"ok": True, "message": "no load test is running"}
    _kill_tree(int(st["pid"]))
    st |= {"status": "aborted", "why": "stopped", "finished": time.time()}
    _write_state(st)
    return {"ok": True, "message": "load test stopped"}


# ---------------------------------------------------------------- CLI
def _cmd(args, cfg) -> int:
    if args.status:
        st = read_state()
        print(json.dumps(st, indent=1) if args.json else render(st))
        return 0
    if args.stop:
        print(stop_running()["message"])
        return 0
    r = run(args.agents, args.tasks, args.gb, args.seconds, args.mode, args.max_minutes,
            log=(lambda *_: None) if args.quiet else (lambda s: print(s, flush=True)))
    if not r["ok"]:
        print(r["message"], file=sys.stderr)
        return 1
    return 0 if r["state"]["status"] == "finished" else 3


def _cmd_hog(args, cfg) -> int:
    return hog(args.gb, args.seconds)


def _cmd_agent(args, cfg) -> int:
    return agent(json.loads(args.spec), args.mode, Path(args.results))


def register(sub) -> None:
    p = sub.add_parser("loadtest", help="load test: fake agents compete for heavy-work slots through the queue")
    p.add_argument("--agents", type=int, default=4)
    p.add_argument("--tasks", type=int, default=3, help="heavy tasks per agent")
    p.add_argument("--gb", type=float, help="memory per task (default: ~1.3x free memory split between agents)")
    p.add_argument("--seconds", type=float, default=15, help="CPU seconds per task")
    p.add_argument("--mode", choices=["balanced", "baseline"], default="balanced",
                   help="baseline: skip the queue, for comparison")
    p.add_argument("--max-minutes", type=float, default=15)
    p.add_argument("--status", action="store_true", help="show the last run")
    p.add_argument("--stop", action="store_true", help="stop a running load test")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=_cmd)
    h = sub.add_parser("loadtest-hog", help=argparse_suppress())
    h.add_argument("gb", type=float)
    h.add_argument("seconds", type=float)
    h.set_defaults(func=_cmd_hog)
    a = sub.add_parser("loadtest-agent", help=argparse_suppress())
    a.add_argument("--spec", required=True)
    a.add_argument("--mode", default="balanced")
    a.add_argument("--results", required=True)
    a.set_defaults(func=_cmd_agent)


def argparse_suppress():
    import argparse
    return argparse.SUPPRESS
