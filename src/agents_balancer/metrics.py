"""System metrics on macOS without sudo.

- memory pressure: sysctl kern.memorystatus_vm_pressure_level (1 normal, 2 warn, 4 critical)
- available memory %: sysctl kern.memorystatus_level
- swap: sysctl vm.swapusage
- thermal: NSProcessInfo.thermalState via the ObjC runtime (0 nominal .. 3 critical),
  the same signal macOS uses to throttle; fan RPM needs SMC/sudo and is not read.
- processes: one `ps` call.
On other platforms the functions degrade to neutral values so tests and the CLI still run.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field

PRESSURE_NAMES = {0: "unknown", 1: "normal", 2: "warn", 4: "critical"}
THERMAL_NAMES = {0: "nominal", 1: "fair", 2: "serious", 3: "critical", -1: "unknown"}


def _sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def pressure_level() -> int:
    v = _sysctl("kern.memorystatus_vm_pressure_level")
    return int(v) if v.isdigit() else 0


def free_pct() -> int:
    v = _sysctl("kern.memorystatus_level")
    return int(v) if v.isdigit() else 100


def swap_used_gb() -> float:
    v = _sysctl("vm.swapusage")  # total = 1024.00M  used = 269.00M  free = 755.00M
    m = re.search(r"used = ([\d.]+)([MG])", v)
    if not m:
        return 0.0
    n = float(m.group(1))
    return n / 1024 if m.group(2) == "M" else n


_thermal_fn = None


def thermal_state() -> int:
    global _thermal_fn
    if sys.platform != "darwin":
        return -1
    try:
        if _thermal_fn is None:
            objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
            ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
            objc.objc_getClass.restype = ctypes.c_void_p
            objc.sel_registerName.restype = ctypes.c_void_p
            send_ptr = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
                ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value)
            send_long = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(
                ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value)
            info = send_ptr(objc.objc_getClass(b"NSProcessInfo"), objc.sel_registerName(b"processInfo"))
            sel = objc.sel_registerName(b"thermalState")
            _thermal_fn = lambda: int(send_long(info, sel))  # noqa: E731
        return _thermal_fn()
    except Exception:
        return -1


def disk_free_gb(path: str = "/") -> float:
    try:
        return shutil.disk_usage(path).free / 2**30
    except OSError:
        return 1e9


@dataclass
class Snapshot:
    t: float
    pressure: int
    free_pct: int
    swap_gb: float
    thermal: int
    disk_free_gb: float

    def as_dict(self) -> dict:
        return {"t": round(self.t, 2), "pressure": PRESSURE_NAMES.get(self.pressure, str(self.pressure)),
                "free_pct": self.free_pct, "swap_gb": round(self.swap_gb, 2),
                "thermal": THERMAL_NAMES.get(self.thermal, str(self.thermal)),
                "disk_free_gb": round(self.disk_free_gb, 1)}


def snapshot() -> Snapshot:
    if os.environ.get("AGENTS_BALANCER_FAKE_METRICS"):
        # "pressure,free_pct,swap_gb,thermal,disk_free_gb" — used by tests
        p, fp, sw, th, dk = os.environ["AGENTS_BALANCER_FAKE_METRICS"].split(",")
        return Snapshot(time.time(), int(p), int(fp), float(sw), int(th), float(dk))
    return Snapshot(time.time(), pressure_level(), free_pct(), swap_used_gb(), thermal_state(), disk_free_gb())


@dataclass
class Proc:
    pid: int
    ppid: int
    rss_mb: float
    cpu: float
    age_s: int
    state: str
    command: str
    children: list = field(default_factory=list)


def _parse_etime(s: str) -> int:
    days = 0
    if "-" in s:
        d, s = s.split("-", 1)
        days = int(d)
    parts = [int(x) for x in s.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, sec = parts
    return days * 86400 + h * 3600 + m * 60 + sec


def process_table() -> dict[int, Proc]:
    try:
        out = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,rss=,pcpu=,etime=,stat=,command="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    procs: dict[int, Proc] = {}
    for line in out.splitlines():
        f = line.split(None, 6)
        if len(f) < 7:
            continue
        try:
            p = Proc(int(f[0]), int(f[1]), int(f[2]) / 1024, float(f[3]), _parse_etime(f[4]), f[5], f[6])
        except ValueError:
            continue
        procs[p.pid] = p
    for p in procs.values():
        if p.ppid in procs and p.ppid != p.pid:
            procs[p.ppid].children.append(p.pid)
    return procs


_libproc = None


def footprint_mb(pid: int) -> float | None:
    """Physical footprint (what Activity Monitor calls Memory), including compressed pages.
    `ps` RSS misses memory that was compressed or swapped, which is exactly the memory that hurts."""
    global _libproc
    if sys.platform != "darwin":
        return None
    try:
        if _libproc is None:
            _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        buf = ctypes.create_string_buffer(512)
        if _libproc.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(2), buf) != 0:  # RUSAGE_INFO_V2
            return None
        return int.from_bytes(buf.raw[72:80], "little") / 2**20  # ri_phys_footprint
    except Exception:
        return None


def descendants(procs: dict[int, Proc], root: int) -> list[int]:
    out, stack = [], list(procs[root].children) if root in procs else []
    while stack:
        pid = stack.pop()
        out.append(pid)
        stack.extend(procs[pid].children if pid in procs else [])
    return out


def ancestors(procs: dict[int, Proc], pid: int) -> list[int]:
    out, seen = [], set()
    while pid in procs and pid not in seen and procs[pid].ppid > 1:
        seen.add(pid)
        pid = procs[pid].ppid
        out.append(pid)
    return out


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def find_agent_ancestor(agent_patterns: list[str], pid: int | None = None, procs: dict | None = None) -> int:
    """Nearest ancestor (or self) whose command looks like an agent session; else the parent pid."""
    pid = pid or os.getppid()
    procs = procs or process_table()
    rx = [re.compile(p) for p in agent_patterns]
    for cand in [pid] + ancestors(procs, pid):
        p = procs.get(cand)
        if p and any(r.search(p.command) for r in rx):
            return cand
    return pid
