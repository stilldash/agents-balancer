"""A fake agent session: runs its task list one after another, like an agent calling tools.

    python3 agent.py AGENT_ID MODE TASKS_JSON RESULTS_JSONL

MODE: baseline   run commands directly
      agents-balancer wrap heavy commands in `agents-balancer run` (what the hooks do for real agents)
      offload    like agents-balancer, but heavy commands go through `agents-balancer offload run`
Real Blender runs are additionally serialized by a bench-wide file lock in every mode
(the "one real Blender at a time" safety rule), so the balancer is never the only guard.
"""
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
NS = str(HERE.parent / "bin" / "agents-balancer")
agent_id, mode, tasks, out = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]
lock_path = os.environ["BENCH_BLENDER_LOCK"]
outdir = Path(os.environ["BENCH_OUT"]) / agent_id
py = sys.executable


def command(t: dict) -> tuple[list[str], dict]:
    if t["kind"] == "light":
        return [py, "-c", f"import time; time.sleep({t['seconds']})"], {}
    if t["kind"] == "hog":
        return [py, str(HERE / "hog.py"), str(t["gb"]), str(t["seconds"])], {"mem_gb": t["gb"], "cpu_heavy": 1}
    if t["kind"] == "blender":
        return ["blender", "-b", "--factory-startup", "-P", str(HERE / "blender_procgen.py"), "--",
                str(outdir), str(t["detail"]), str(t["seed"])], {"blender": 1, "mem_gb": 1, "cpu_heavy": 1}
    raise ValueError(t)


def wrap(t: dict, argv: list[str], demand: dict) -> list[str]:
    if mode == "baseline" or not demand:
        return argv
    d = ",".join(f"{k}={v}" for k, v in demand.items())
    if mode == "offload" and t["kind"] in ("blender", "hog"):
        if t["kind"] == "blender":
            remote = ["{blender}", "-b", "--factory-startup", "-P", "{blender_procgen.py}", "--", "{out}",
                      str(t["detail"]), str(t["seed"])]
            up = ["--upload", str(HERE / "blender_procgen.py")]
        else:
            remote = ["{python}", "{hog.py}", str(t["gb"]), str(t["seconds"])]
            up = ["--upload", str(HERE / "hog.py")]
        return [NS, "offload", "run", *up, "--download", "out", "--dest", str(outdir), "-d", d, "--", *remote]
    return [NS, "run", "-q", "--session", agent_id, "-d", d, "--label", f"{agent_id}:{t['kind']}", "--", *argv]


for i, t in enumerate(tasks):
    argv, demand = command(t)
    full = wrap(t, argv, demand)
    t0 = time.time()
    lock = None
    if t["kind"] == "blender":
        lock = open(lock_path, "a+")
        fcntl.flock(lock, fcntl.LOCK_EX)
    t_lock = time.time() - t0
    p = subprocess.run(full, capture_output=True, text=True)
    if lock:
        lock.close()
    ok_marker = {"hog": "HOG_OK", "blender": "PROCGEN_OK", "light": ""}[t["kind"]]
    where = "remote" if "running remotely" in p.stderr else "local"
    rec = {"agent": agent_id, "i": i, "kind": t["kind"], "rc": p.returncode, "where": where,
           "ok": p.returncode == 0 and ok_marker in p.stdout,
           "signal": -p.returncode if p.returncode < 0 else (p.returncode - 128 if p.returncode > 128 else None),
           "start": t0, "end": time.time(), "lock_wait": round(t_lock, 2)}
    with open(out, "a") as f:
        f.write(json.dumps(rec) + "\n")
