"""Optional offload: run a heavy job on another machine over ssh, fall back to the local queue.

The core never imports this module; only `agents-balancer offload ...` does.

    agents-balancer offload run --upload gen.py --download out -- {blender} -b -P {gen.py} -- {out}

Placeholders: {blender}, {python}, {<upload basename>}, {<download name>}.
Remote side: Windows (PowerShell, OpenSSH) or POSIX. Needs key-based ssh (BatchMode).
Policy (offload.policy):
  auto   remote first when the remote is reachable and has room, else the local queue
  spill  local first; remote only when the local slot is busy
  remote remote, or the local queue if the remote is unavailable
  local  never offload
"""
from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .slots import Queue


def eprint(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------- transport ----------------
def _mux() -> list[str]:
    """Reuse one ssh connection for a few minutes: a fresh handshake over a VPN costs seconds."""
    # unix socket paths are limited to ~104 bytes, so keep it short and per-user
    return ["-o", "ControlMaster=auto", "-o", f"ControlPath=/tmp/agents-balancer-{os.getuid()}-%C",
            "-o", "ControlPersist=300"]


def _ssh_base(o: dict) -> list[str]:
    return ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(o['connect_timeout'])}", *_mux(), o["host"]]


def _ps(script: str) -> str:
    """A PowerShell script as an ssh remote command, immune to quoting."""
    script = ("$ProgressPreference = 'SilentlyContinue'\n"
              "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n" + script)
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    return f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {enc}"


def remote(o: dict, script: str, timeout: float | None = 60, capture=True) -> subprocess.CompletedProcess:
    cmd = _ssh_base(o) + [_ps(script) if o["os"] == "windows" else script]
    return subprocess.run(cmd, capture_output=capture, text=True, errors="replace", timeout=timeout)


def _scp(o: dict, src: str, dst: str, recursive=False, timeout=600) -> int:
    cmd = ["scp", "-q", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(o['connect_timeout'])}", *_mux()]
    if recursive:
        cmd.append("-r")
    return subprocess.run(cmd + [src, dst], timeout=timeout).returncode


def _rpath(o: dict, p: str) -> str:
    return p.replace("\\", "/") if o["os"] == "windows" else p


# ---------------- probe ----------------
PROBE_WIN = r"""
$ErrorActionPreference = 'SilentlyContinue'; $ProgressPreference = 'SilentlyContinue'
$os = Get-CimInstance Win32_OperatingSystem
$b = @(Get-Process blender -ErrorAction SilentlyContinue).Count
$wd = if ('%WORKDIR%') { '%WORKDIR%' } else { Join-Path $env:TEMP 'agents-balancer' }
$r = [ordered]@{
  free_gb = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
  total_gb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
  blender_running = $b
  blender_ok = (Test-Path -LiteralPath '%BLENDER%')
  workdir = $wd
  disk_free_gb = [math]::Round((Get-PSDrive ($wd.Substring(0,1))).Free / 1GB, 1)
}
$r | ConvertTo-Json -Compress
"""

PROBE_POSIX = r"""
free_kb=$(awk '/MemAvailable/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
b=$(pgrep -c blender 2>/dev/null || echo 0)
wd="${WORKDIR:-/tmp/agents-balancer}"
ok=$(command -v "%BLENDER%" >/dev/null 2>&1 && echo true || echo false)
printf '{"free_gb": %s, "blender_running": %s, "blender_ok": %s, "workdir": "%s"}\n' \
  "$(awk "BEGIN{print $free_kb/1048576}")" "$b" "$ok" "$wd"
"""

_probe_cache: dict = {}


def probe(cfg: dict, cache_s: float = 30) -> dict:
    o = cfg["offload"]
    if not o.get("host"):
        return {"reachable": False, "error": "offload.host is not set"}
    key = o["host"]
    hit = _probe_cache.get(key)
    if hit and time.time() - hit[0] < cache_s:
        return hit[1]
    script = (PROBE_WIN if o["os"] == "windows" else PROBE_POSIX)
    script = script.replace("%BLENDER%", o["blender"]).replace("%WORKDIR%", o.get("workdir") or "")
    t0 = time.time()
    try:
        r = remote(o, script, timeout=o["connect_timeout"] + 20)
        info = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else None
        res = {"reachable": info is not None, **(info or {}), "latency_s": round(time.time() - t0, 2)}
        if info is None:
            res["error"] = (r.stderr or "").strip()[:200] or f"ssh exit {r.returncode}"
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError, IndexError) as e:
        res = {"reachable": False, "error": str(e)[:200]}
    _probe_cache[key] = (time.time(), res)
    return res


def remote_ok(cfg: dict, demand: dict, info: dict) -> tuple[bool, str]:
    o = cfg["offload"]
    if not info.get("reachable"):
        return False, "remote unreachable: " + info.get("error", "")
    need = float(demand.get("mem_gb", 0)) + float(o["min_free_gb"])
    if info.get("free_gb", 0) < need:
        return False, f"remote has {info.get('free_gb')} GB free, needs {need:g}"
    if demand.get("blender") and not info.get("blender_ok"):
        return False, "blender not found on remote"
    if demand.get("blender") and info.get("blender_running", 0) >= o["max_remote_blender"]:
        return False, f"remote already runs {info.get('blender_running')} blender"
    return True, "ok"


# ---------------- planning ----------------
def substitute(tokens: list[str], mapping: dict) -> list[str]:
    out = []
    for t in tokens:
        for k, v in mapping.items():
            t = t.replace("{" + k + "}", v)
        out.append(t)
    return out


def decide(cfg: dict, demand: dict, policy: str | None = None, q: Queue | None = None,
           info: dict | None = None) -> tuple[str, str]:
    """Return ("remote"|"local", why)."""
    o = cfg["offload"]
    policy = policy or o["policy"]
    if policy == "local" or not o.get("host"):
        return "local", "policy local" if policy == "local" else "no offload host"
    if policy == "spill":
        q = q or Queue(cfg)
        probe_id = "probe-" + uuid.uuid4().hex[:8]
        r = q.try_acquire(probe_id, demand, os.getpid(), label="offload-probe")
        q.release(probe_id) if r["granted"] else q.cancel(probe_id)
        if r["granted"]:
            return "local", "local slot free"
    info = info if info is not None else probe(cfg)
    ok, why = remote_ok(cfg, demand, info)
    return ("remote", why) if ok else ("local", why)


def run_remote(cfg: dict, cmd: list[str], uploads: list[str], downloads: list[str], dest: str) -> int:
    o = cfg["offload"]
    info = probe(cfg)
    base = info.get("workdir") or ("/tmp/agents-balancer" if o["os"] != "windows" else "")
    job = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    wd = (base.rstrip("\\/") + ("\\" if o["os"] == "windows" else "/") + job)
    sep = "\\" if o["os"] == "windows" else "/"
    if o["os"] == "windows":
        # also sweep job dirs left behind by interrupted runs (older than a day)
        mk = (f"Get-ChildItem -LiteralPath '{base}' -Directory -ErrorAction SilentlyContinue | "
              "Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-1) } | "
              "Remove-Item -Recurse -Force -ErrorAction SilentlyContinue; "
              f"New-Item -ItemType Directory -Force -Path '{wd}' | Out-Null; ") + "; ".join(
            f"New-Item -ItemType Directory -Force -Path '{wd}{sep}{d}' | Out-Null" for d in downloads)
    else:
        mk = (f"find {shlex.quote(base)} -mindepth 1 -maxdepth 1 -type d -mtime +1 -exec rm -rf {{}} + 2>/dev/null; "
              "mkdir -p " + " ".join(shlex.quote(wd + "/" + d) for d in [""] + downloads))
    if remote(o, mk, timeout=60).returncode != 0:
        eprint("agents-balancer offload: cannot create remote workdir")
        return 70
    mapping = {"blender": o["blender"], "python": o["python"]}
    for u in uploads:
        name = Path(u).name
        if _scp(o, u, f"{o['host']}:{_rpath(o, wd + sep + name)}") != 0:
            eprint(f"agents-balancer offload: upload failed: {u}")
            return 70
        mapping[name] = wd + sep + name
    for d in downloads:
        mapping[d] = wd + sep + d
    argv = substitute(cmd, mapping)
    eprint(f"agents-balancer offload: running remotely in {wd}")
    if o["os"] == "windows":
        quoted = " ".join("'" + a.replace("'", "''") + "'" for a in argv[1:])
        script = (f"Set-Location -LiteralPath '{wd}'\n"
                  f"try {{ & '{argv[0]}' {quoted} 2>&1 | ForEach-Object {{ \"$_\" }}; "
                  "if ($null -eq $LASTEXITCODE) { exit 1 } else { exit $LASTEXITCODE } }\n"
                  "catch { Write-Output (\"agents-balancer remote error: \" + $_); exit 1 }")
    else:
        script = f"cd {shlex.quote(wd)} && " + " ".join(shlex.quote(a) for a in argv)
    t0 = time.time()
    rc = remote(o, script, timeout=None, capture=False).returncode
    eprint(f"agents-balancer offload: remote exit {rc} after {time.time() - t0:.0f}s")
    Path(dest).mkdir(parents=True, exist_ok=True)
    for d in downloads:
        if _scp(o, f"{o['host']}:{_rpath(o, wd + sep + d)}", dest, recursive=True) != 0:
            eprint(f"agents-balancer offload: download failed: {d}")
            rc = rc or 71
    cleanup = (f"Remove-Item -Recurse -Force -LiteralPath '{wd}'" if o["os"] == "windows" else f"rm -rf {shlex.quote(wd)}")
    try:
        remote(o, cleanup, timeout=60)
    except subprocess.SubprocessError:
        pass
    return rc


def run_local(cfg: dict, cmd: list[str], uploads: list[str], downloads: list[str], dest: str, demand: dict) -> int:
    mapping = {"blender": "blender", "python": sys.executable or "python3"}
    for u in uploads:
        mapping[Path(u).name] = str(Path(u).resolve())
    for d in downloads:
        p = Path(dest) / d
        p.mkdir(parents=True, exist_ok=True)
        mapping[d] = str(p.resolve())
    argv = substitute(cmd, mapping)
    q = Queue(cfg)
    lid = q.acquire(demand, os.getpid(), label="offload-local: " + " ".join(argv)[:70],
                    session=os.environ.get("AGENTS_BALANCER_SESSION", ""),
                    on_wait=lambda r: eprint(f"agents-balancer: waiting (#{r['position']}): {r['reason']}"))
    try:
        return subprocess.call(argv)
    finally:
        q.release(lid)


def offload_run(cfg: dict, cmd: list[str], uploads: list[str], downloads: list[str], dest: str,
                demand: dict, policy: str | None = None) -> int:
    where, why = decide(cfg, demand, policy)
    eprint(f"agents-balancer offload: {where} ({why})")
    if where == "remote":
        # One offloaded job per remote slot from this machine, tracked in the local queue.
        q = Queue(cfg)
        slots = {"offload": 1}
        q.cfg["capacity"].setdefault("offload", cfg["offload"].get("max_remote_jobs", 2))
        lid = q.acquire(slots, os.getpid(), label="offload: " + " ".join(cmd)[:70], timeout=0)
        if lid is not None:
            try:
                return run_remote(cfg, cmd, uploads, downloads, dest)
            finally:
                q.release(lid)
        eprint("agents-balancer offload: remote slot busy, running locally")
    return run_local(cfg, cmd, uploads, downloads, dest, demand)


def cli(args, cfg) -> int:
    o = cfg["offload"]
    if args.action in ("status", "probe"):
        info = probe(cfg, cache_s=0)
        demand = {"blender": 1, "mem_gb": 6}
        ok, why = remote_ok(cfg, demand, info)
        out = {"enabled": o["enabled"], "policy": o["policy"], "probe": info, "would_take_blender_job": ok, "why": why}
        if args.action == "status" and o.get("monitor_cmd") and info.get("reachable"):
            try:
                out["monitor"] = remote(o, o["monitor_cmd"], timeout=30).stdout.strip()
            except subprocess.SubprocessError:
                pass
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0 if info.get("reachable") else 1
    cmd = args.command[1:] if args.command and args.command[0] == "--" else args.command
    if not cmd:
        eprint("agents-balancer offload run: no command")
        return 2
    from .cli import parse_demand
    from .slots import classify
    demand = parse_demand(args.demand)
    if not demand:
        rule = classify(cfg, "Bash", " ".join(cmd).replace("{blender}", "blender").replace("{python}", "python3"))
        demand = dict(rule["demand"]) if rule else {"cpu_heavy": 1}
    if not o["enabled"]:
        eprint("agents-balancer offload: disabled in config, running locally")
        return run_local(cfg, cmd, args.upload, args.download, args.dest, demand)
    return offload_run(cfg, cmd, args.upload, args.download, args.dest, demand)
