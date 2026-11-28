"""Pause, resume, stop and renice processes on POSIX and Windows.

POSIX: SIGSTOP / SIGCONT / SIGTERM then SIGKILL, `os.setpriority` (nice).
Windows: psutil `suspend` / `resume` / `terminate` / `kill` and priority classes; without psutil the
Windows functions do nothing (psutil is a declared dependency).

Every function takes pids it was handed and never looks for targets itself; callers decide what may
be touched. Each returns the pids it acted on; vanished or foreign (permission denied) pids are skipped.
"""
from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterable

from . import metrics

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

IS_WINDOWS = os.name == "nt"

LEVELS = ("high", "normal", "low", "background")
NICE = {"high": 0, "normal": 0, "low": 10, "background": 19}


def _win_priority(level: str) -> int | None:
    if psutil is None or not hasattr(psutil, "IDLE_PRIORITY_CLASS"):
        return None
    return {"high": psutil.HIGH_PRIORITY_CLASS, "normal": psutil.NORMAL_PRIORITY_CLASS,
            "low": psutil.BELOW_NORMAL_PRIORITY_CLASS, "background": psutil.IDLE_PRIORITY_CLASS}[level]


def _signal(pids: Iterable[int], sig_name: str, method: str) -> list[int]:
    """POSIX: send signal `sig_name`; Windows: call psutil.Process.<method>()."""
    done = []
    for pid in pids:
        pid = int(pid)
        if pid <= 0:
            continue
        if IS_WINDOWS:
            if psutil is None:
                continue
            try:
                getattr(psutil.Process(pid), method)()
            except psutil.Error:
                continue
        else:
            import signal
            try:
                os.kill(pid, getattr(signal, sig_name))
            except (ProcessLookupError, PermissionError):
                continue
        done.append(pid)
    return done


def suspend(pids: Iterable[int]) -> list[int]:
    """Stop the processes (SIGSTOP / NtSuspendProcess). They keep their memory but stop running."""
    return _signal(pids, "SIGSTOP", "suspend")


def resume(pids: Iterable[int]) -> list[int]:
    """Continue suspended processes, in the order given."""
    return _signal(pids, "SIGCONT", "resume")


def request_exit(pids: Iterable[int]) -> list[int]:
    """Ask the processes to exit: SIGTERM (POSIX) / TerminateProcess via psutil (Windows)."""
    return _signal(pids, "SIGTERM", "terminate")


def kill(pids: Iterable[int]) -> list[int]:
    """Kill immediately: SIGKILL (POSIX) / psutil kill (Windows)."""
    return _signal(pids, "SIGKILL", "kill")


def terminate(pids: Iterable[int], grace: float = 5) -> list[int]:
    """Resume (a stopped process cannot handle SIGTERM), ask to exit, wait up to `grace` seconds for
    all of them to go, then kill the survivors. Returns the pids that had to be killed."""
    pids = [int(p) for p in pids]
    resume(pids)
    request_exit(pids)
    deadline = time.time() + grace
    while time.time() < deadline and not all(_gone(p) for p in pids):
        time.sleep(0.1)
    survivors = [p for p in pids if not _gone(p)]
    return kill(survivors) if survivors else []


def _gone(pid: int) -> bool:
    """Exited, or a zombie waiting for its parent to reap it (it no longer runs or holds memory)."""
    if not metrics.pid_alive(pid):
        return True
    if IS_WINDOWS:
        return False
    if psutil is not None:
        try:
            return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return True
        except psutil.Error:
            return False
    stat = metrics.parse_proc_stat(metrics._read(f"/proc/{pid}/stat")) if metrics.IS_LINUX else None
    if stat:
        return stat[0] == "Z"
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return out.strip().startswith("Z") or not out.strip()


def set_priority(pid: int, level: str) -> bool:
    """Set CPU priority: high | normal | low | background.

    POSIX uses nice 0/0/10/19. Without privileges the nice value can only go up, so a request that
    would lower it (raise priority) keeps the current value instead of failing.
    Windows uses HIGH / NORMAL / BELOW_NORMAL / IDLE priority classes."""
    if level not in LEVELS:
        raise ValueError(f"priority level must be one of {', '.join(LEVELS)}")
    if IS_WINDOWS:
        cls = _win_priority(level)
        if cls is None:
            return False
        try:
            psutil.Process(int(pid)).nice(cls)
            return True
        except psutil.Error:
            return False
    try:
        current = os.getpriority(os.PRIO_PROCESS, int(pid))
    except OSError:  # gone
        return False
    target = NICE[level]
    if target == current:
        return True
    try:
        os.setpriority(os.PRIO_PROCESS, int(pid), target)
        return True
    except PermissionError:
        # lowering nice needs root / CAP_SYS_NICE: keep the current value; raising it failing means
        # the process isn't ours
        return target < current
    except OSError:
        return False
