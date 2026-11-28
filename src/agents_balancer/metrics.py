"""System metrics without sudo, on macOS, Linux and Windows.

macOS (tuned, see docs/decisions.md 7-9):
- memory pressure: sysctl kern.memorystatus_vm_pressure_level (1 normal, 2 warn, 4 critical)
- available memory %: sysctl kern.memorystatus_level
- swap: sysctl vm.swapusage
- thermal: NSProcessInfo.thermalState via the ObjC runtime (0 nominal .. 3 critical),
  the same signal macOS uses to throttle; fan RPM needs SMC/sudo and is not read.
- footprint: ri_phys_footprint via libproc.
Linux:
- available %: /proc/meminfo MemAvailable / MemTotal; swap: SwapTotal - SwapFree
- pressure: PSI /proc/pressure/memory (full avg10 > 10 or available < 5% -> critical,
  some avg10 > 10 -> warn, else normal); without PSI it is derived from available %
- thermal: /sys/class/thermal, the hottest zone against its trip points (-1 when there are none)
- footprint: VmRSS + VmSwap from /proc/<pid>/status
Windows: psutil (GlobalMemoryStatusEx through ctypes when psutil is missing); pressure derived from
available %; thermal unknown (-1); footprint = USS, falling back to RSS.
Processes: psutil when importable (any OS), otherwise `ps` (POSIX), or /proc on Linux without ps.
The Linux parsers are pure functions over file contents so they can be tested on any OS.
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
from pathlib import Path

try:
    import psutil  # type: ignore
except ImportError:  # optional on macOS/Linux; Windows needs it for process data
    psutil = None

IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
IS_WINDOWS = os.name == "nt"

PRESSURE_NAMES = {0: "unknown", 1: "normal", 2: "warn", 4: "critical"}
THERMAL_NAMES = {0: "nominal", 1: "fair", 2: "serious", 3: "critical", -1: "unknown"}


def _sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def pressure_level() -> int:
    if IS_LINUX:
        return linux_pressure(_read("/proc/pressure/memory"), free_pct())
    if not IS_MAC:
        return pressure_from_free_pct(free_pct()) if _windows_memory() else 0
    v = _sysctl("kern.memorystatus_vm_pressure_level")
    return int(v) if v.isdigit() else 0


def free_pct() -> int:
    if IS_LINUX:
        return linux_free_pct(parse_meminfo(_read("/proc/meminfo")))
    if not IS_MAC:
        m = _windows_memory()
        return m["free_pct"] if m else 100
    v = _sysctl("kern.memorystatus_level")
    return int(v) if v.isdigit() else 100


def swap_used_gb() -> float:
    if IS_LINUX:
        return linux_swap_gb(parse_meminfo(_read("/proc/meminfo")))
    if not IS_MAC:
        m = _windows_memory()
        return m["swap_gb"] if m else 0.0
    v = _sysctl("vm.swapusage")  # total = 1024.00M  used = 269.00M  free = 755.00M
    m = re.search(r"used = ([\d.]+)([MG])", v)
    if not m:
        return 0.0
    n = float(m.group(1))
    return n / 1024 if m.group(2) == "M" else n


_thermal_fn = None


def thermal_state() -> int:
    global _thermal_fn
    if IS_LINUX:
        return linux_thermal(read_thermal_zones())
    if not IS_MAC:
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


def disk_free_gb(path: str | None = None) -> float:
    """Free space on the drive holding the home directory (or `path`)."""
    try:
        return shutil.disk_usage(path or os.path.expanduser("~")).free / 2**30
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
    if IS_LINUX:  # one /proc/meminfo read for free %, swap and the PSI fallback
        mi = parse_meminfo(_read("/proc/meminfo"))
        free = linux_free_pct(mi)
        return Snapshot(time.time(), linux_pressure(_read("/proc/pressure/memory"), free), free,
                        linux_swap_gb(mi), thermal_state(), disk_free_gb())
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
    procs = _procs_psutil() if psutil is not None else None
    if procs is None and os.name == "posix":
        procs = _procs_ps()
    if procs is None and IS_LINUX:  # minimal containers ship without ps
        procs = _procs_linux()
    procs = procs or {}
    for p in procs.values():
        if p.ppid in procs and p.ppid != p.pid:
            procs[p.ppid].children.append(p.pid)
    return procs


def _procs_ps() -> dict[int, Proc] | None:
    try:
        out = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,rss=,pcpu=,etime=,stat=,command="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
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
    return procs or None


# psutil status -> the ps STAT letter the rest of the code (and tests) look at
_PSUTIL_STATE = {"running": "R", "sleeping": "S", "disk-sleep": "D", "stopped": "T", "tracing-stop": "t",
                 "zombie": "Z", "dead": "X", "idle": "I", "waking": "W", "locked": "L", "waiting": "W",
                 "suspended": "T", "parked": "P"}


def _procs_psutil() -> dict[int, Proc] | None:
    now = time.time()
    procs: dict[int, Proc] = {}
    try:
        for pr in psutil.process_iter(["pid", "ppid", "memory_info", "cpu_times", "create_time", "status",
                                       "cmdline", "name"], ad_value=None):
            i = pr.info
            if i.get("pid") is None:
                continue
            cmd = " ".join(i.get("cmdline") or []) or (i.get("name") or "")
            mem = i.get("memory_info")
            age = max(0, int(now - (i.get("create_time") or now)))
            ct = i.get("cpu_times")
            cpu = 100.0 * (ct.user + ct.system) / age if ct and age > 0 else 0.0  # lifetime average, like Linux ps
            procs[i["pid"]] = Proc(i["pid"], i.get("ppid") or 0, mem.rss / 2**20 if mem else 0.0, round(cpu, 1),
                                   age, _PSUTIL_STATE.get(i.get("status") or "", "?"), cmd)
    except Exception:
        return None
    return procs or None


def parse_proc_stat(text: str) -> tuple[str, int, int] | None:
    """(state, ppid, starttime in clock ticks) from /proc/<pid>/stat; comm may contain spaces and ')'."""
    try:
        rest = text[text.rindex(")") + 2:].split()
        return rest[0], int(rest[1]), int(rest[19])
    except (ValueError, IndexError):
        return None


def _procs_linux() -> dict[int, Proc] | None:
    try:
        uptime = float(_read("/proc/uptime").split()[0])
        hz = os.sysconf("SC_CLK_TCK")
        entries = [e for e in os.listdir("/proc") if e.isdigit()]
    except (OSError, ValueError, IndexError):
        return None
    procs: dict[int, Proc] = {}
    for e in entries:
        st = parse_proc_stat(_read(f"/proc/{e}/stat"))
        if st is None:
            continue
        state, ppid, start = st
        cmd = _read(f"/proc/{e}/cmdline", binary=True).replace(b"\0", b" ").strip().decode(errors="replace")
        cmd = cmd or _read(f"/proc/{e}/comm").strip()
        rss_kb = parse_proc_status(_read(f"/proc/{e}/status")).get("VmRSS", 0)
        procs[int(e)] = Proc(int(e), ppid, rss_kb / 1024, 0.0, max(0, int(uptime - start / hz)), state, cmd)
    return procs or None


_libproc = None


def footprint_mb(pid: int) -> float | None:
    """Physical footprint (what Activity Monitor calls Memory), including compressed pages.
    `ps` RSS misses memory that was compressed or swapped, which is exactly the memory that hurts.
    Linux: RSS + swapped-out pages. Windows: USS (private working set), else RSS."""
    global _libproc
    if IS_LINUX:
        return linux_footprint_mb(_read(f"/proc/{int(pid)}/status"))
    if not IS_MAC:
        return _windows_footprint_mb(pid)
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
    if IS_WINDOWS:  # os.kill(pid, 0) would *terminate* the process on Windows
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


_LAUNCHERS = {"python.exe", "pythonw.exe", "py.exe", "agents-balancer.exe", "agb.exe"}


def real_parent(procs: dict | None = None, pid: int | None = None) -> int:
    """The process that started us, skipping Windows launcher shims.

    On Windows a venv's python.exe and pip's console-script .exe (agents-balancer.exe) are small
    launchers that start the real interpreter as a child and exit with it. Holding a lease for the
    launcher would release it as soon as the hook returns, so skip parents that are such a launcher
    running our own arguments."""
    ppid = os.getppid()
    if os.name != "nt":
        return ppid
    procs = procs if procs is not None else process_table()
    me = procs.get(pid or os.getpid())
    tail = " ".join(sys.argv[1:]).strip()
    for _ in range(3):
        p = procs.get(ppid)
        if not p or not p.command:
            break
        m = re.search(r'([^\\/"]+?\.exe)\b', p.command, re.I)  # program name, even under "Program Files"
        exe = m.group(1).lower() if m else ""
        same_args = (tail and p.command.rstrip().endswith(tail)) or (me and p.command == me.command)
        if exe in _LAUNCHERS and same_args and p.ppid and p.ppid != ppid:
            ppid = p.ppid
            continue
        break
    return ppid


def find_agent_ancestor(agent_patterns: list[str], pid: int | None = None, procs: dict | None = None) -> int:
    """Nearest ancestor (or self) whose command looks like an agent session; else the parent pid."""
    procs = procs or process_table()
    pid = pid or real_parent(procs)
    rx = [re.compile(p) for p in agent_patterns]
    for cand in [pid] + ancestors(procs, pid):
        p = procs.get(cand)
        if p and any(r.search(p.command) for r in rx):
            return cand
    return pid


# ---------------------------------------------------------------- shared helpers
def _read(path: str, binary: bool = False):
    try:
        with open(path, "rb" if binary else "r") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return b"" if binary else ""


def pressure_from_free_pct(pct: float) -> int:
    """Pressure level when the OS gives no pressure signal: <5% available critical, <10% warn."""
    if pct < 5:
        return 4
    if pct < 10:
        return 2
    return 1


# ---------------------------------------------------------------- Linux: pure parsers + readers
def parse_meminfo(text: str) -> dict[str, int]:
    """/proc/meminfo -> {"MemTotal": kB, ...}."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        k, _, v = line.partition(":")
        f = v.split()
        if f and f[0].isdigit():
            out[k.strip()] = int(f[0])
    return out


def linux_free_pct(mi: dict[str, int]) -> int:
    total = mi.get("MemTotal", 0)
    if total <= 0:
        return 100
    avail = mi.get("MemAvailable")
    if avail is None:  # kernels before 3.14
        avail = mi.get("MemFree", 0) + mi.get("Buffers", 0) + mi.get("Cached", 0)
    return max(0, min(100, int(round(100 * avail / total))))


def linux_swap_gb(mi: dict[str, int]) -> float:
    return max(0, mi.get("SwapTotal", 0) - mi.get("SwapFree", 0)) / 2**20


def parse_psi(text: str) -> dict[str, dict[str, float]]:
    """'some avg10=0.00 avg60=0.00 avg300=0.00 total=0' lines -> {"some": {"avg10": 0.0, ...}, "full": ...}."""
    out: dict[str, dict[str, float]] = {}
    for line in text.splitlines():
        f = line.split()
        if not f:
            continue
        vals = {}
        for kv in f[1:]:
            k, _, v = kv.partition("=")
            try:
                vals[k] = float(v)
            except ValueError:
                pass
        out[f[0]] = vals
    return out


def linux_pressure(psi_text: str, free: int) -> int:
    """1 normal, 2 warn, 4 critical from PSI memory stall averages; no PSI -> derived from free %."""
    psi = parse_psi(psi_text or "")
    if "some" not in psi:
        return pressure_from_free_pct(free)
    if psi.get("full", {}).get("avg10", 0.0) > 10 or free < 5:
        return 4
    if psi["some"].get("avg10", 0.0) > 10:
        return 2
    return 1


def parse_proc_status(text: str) -> dict[str, int]:
    """Numeric kB fields of /proc/<pid>/status (VmRSS, VmSwap, ...)."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        k, _, v = line.partition(":")
        f = v.split()
        if len(f) == 2 and f[1] == "kB" and f[0].isdigit():
            out[k] = int(f[0])
    return out


def linux_footprint_mb(status_text: str) -> float | None:
    st = parse_proc_status(status_text)
    if "VmRSS" not in st:  # kernel thread, exited, or unreadable
        return None
    return (st["VmRSS"] + st.get("VmSwap", 0)) / 1024


# A zone: (temperature in millidegrees C, [(trip type, trip temperature in millidegrees C), ...]).
ThermalZone = tuple[int, list[tuple[str, int]]]
_TRIP_LEVEL = {"active": 1, "passive": 2, "hot": 3, "critical": 3}


def linux_thermal(zones: list[ThermalZone]) -> int:
    """0 nominal .. 3 critical, -1 unknown. Per zone, the highest trip point reached: active (fans
    spin up) -> fair, passive (kernel throttles) -> serious, hot/critical -> critical. Zones without
    usable trip points use absolute thresholds 75/85/95 C. The machine's state is the worst zone."""
    if not zones:
        return -1
    worst = 0
    for temp, trips in zones:
        valid = [(t, v) for t, v in trips if v > 0 and t in _TRIP_LEVEL]
        if valid:
            level = max((_TRIP_LEVEL[t] for t, v in valid if temp >= v), default=0)
        else:
            level = 3 if temp >= 95000 else 2 if temp >= 85000 else 1 if temp >= 75000 else 0
        worst = max(worst, level)
    return worst


def read_thermal_zones(base: str = "/sys/class/thermal") -> list[ThermalZone]:
    zones: list[ThermalZone] = []
    try:
        names = sorted(n for n in os.listdir(base) if n.startswith("thermal_zone"))
    except OSError:
        return zones
    for n in names:
        d = Path(base, n)
        t = _read(str(d / "temp")).strip()
        if not t.lstrip("-").isdigit():
            continue
        trips = []
        for tf in sorted(d.glob("trip_point_*_temp")):
            v = _read(str(tf)).strip()
            if v.lstrip("-").isdigit():
                trips.append((_read(str(tf)[:-len("_temp")] + "_type").strip(), int(v)))
        zones.append((int(t), trips))
    return zones


# ---------------------------------------------------------------- Windows
def _windows_memory() -> dict | None:
    """{"free_pct", "swap_gb"} via psutil, or GlobalMemoryStatusEx when psutil is missing."""
    if psutil is not None:
        try:
            vm, sw = psutil.virtual_memory(), psutil.swap_memory()
            return {"free_pct": int(round(100 * vm.available / vm.total)), "swap_gb": sw.used / 2**30}
        except Exception:
            pass
    if not IS_WINDOWS:
        return None
    try:  # pragma: no cover - Windows only
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(m)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        # commit charge beyond physical use approximates page-file use
        used_commit = m.ullTotalPageFile - m.ullAvailPageFile
        used_phys = m.ullTotalPhys - m.ullAvailPhys
        return {"free_pct": int(round(100 * m.ullAvailPhys / m.ullTotalPhys)),
                "swap_gb": max(0, used_commit - used_phys) / 2**30}
    except Exception:
        return None


def _windows_footprint_mb(pid: int) -> float | None:
    if psutil is None:
        return None
    try:
        p = psutil.Process(pid)
        try:
            return p.memory_full_info().uss / 2**20
        except (psutil.AccessDenied, AttributeError):
            return p.memory_info().rss / 2**20
    except Exception:
        return None


def _windows_pid_alive(pid: int) -> bool:
    if psutil is not None:
        return psutil.pid_exists(pid)
    try:  # pragma: no cover - Windows only
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return k32.GetLastError() == 5  # access denied: it exists
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    except Exception:
        return False
