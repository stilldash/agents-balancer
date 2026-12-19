"""Live agent processes: which harness each belongs to, which session, and the load of its tree.

Input is `metrics.process_table()` (pid, ppid, rss_mb, cpu, age_s, command). The working directory
comes from psutil when it is importable, else /proc on Linux or libproc on macOS. Memory is the
physical footprint on macOS (what Activity Monitor shows), RSS elsewhere. Nothing is signalled.
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .base import SessionInfo
from .common import UUID_RX, project_of
from .orca import ANCESTOR_RX as ORCA_RX

INTERPRETERS = re.compile(r"^(node|nodejs|bun|deno|python[0-9.]*|ruby)$")
SESSION_FLAG_RX = re.compile(r"--session(?:=|\s+)(\S+\.jsonl)")
# Cheap prefilter before resolving argv0 (which may stat the disk).
CANDIDATE_RX = re.compile(
    r"claude|codex|agy|Antigravity|(^|/)pi( |$)|pi-coding-agent|opencode|gemini|cursor-agent|hermes|Hermes\.app|kimi|qwen|zcode|zai|glm|aider"
)


@dataclass
class LiveProc:
    pid: int
    harness: str
    command: str
    cwd: str | None = None
    started: float | None = None
    ids: list[str] = field(default_factory=list)   # session ids seen in the command line
    path: str | None = None                          # session file passed on the command line
    orca: bool = False
    pids: list[int] = field(default_factory=list)
    cpu_pct: float = 0.0
    mem_mb: float = 0.0
    heavy: list[str] = field(default_factory=list)
    heavy_procs: list[dict] = field(default_factory=list)  # {pid, command, mem_mb, cpu_pct} per heavy process


_WIN_ABS = re.compile(r"^[A-Za-z]:[\\/]")
_WIN_EXT = re.compile(r"\.(exe|cmd|bat)$", re.I)


def _norm(path: str) -> str:
    """Windows paths look like POSIX ones to the patterns: `C:\\x\\claude.exe` -> `C:/x/claude`."""
    return _WIN_EXT.sub("", path.replace("\\", "/"))


def program_of(command: str, exists: Callable[[str], bool] = os.path.isfile) -> str:
    """argv0 of a `ps` command line (paths may contain spaces); for interpreters, the script.
    Windows paths (drive letters, backslashes, quotes, .exe/.cmd) are normalised to forward slashes
    without the extension."""
    if command.startswith('"') and '"' in command[1:]:  # "C:\Program Files\x\node.exe" args
        q = command.index('"', 1)
        toks, first = command[q + 1:].split(" "), command[1:q]
        toks = [first] + [t for t in toks if t]
        end = 1
    else:
        toks = command.split(" ")
        if not toks:
            return ""
        end = 1
        if (toks[0].startswith("/") or _WIN_ABS.match(toks[0])) and len(toks) > 1:
            for i in range(1, min(len(toks), 12) + 1):  # shortest prefix that is an existing file
                if exists(" ".join(toks[:i])):
                    end = i
                    break
    prog = _norm(" ".join(toks[:end]))
    if INTERPRETERS.match(os.path.basename(prog).lower()):
        rest = [t for t in toks[end:] if t and not t.startswith("-")]
        if rest:
            return _norm(rest[0].strip('"'))
    return prog


_libproc = None


def cwd_of(pid: int) -> str | None:
    try:
        import psutil  # type: ignore
        try:
            return psutil.Process(pid).cwd() or None
        except Exception:
            return None
    except ImportError:
        pass
    if sys.platform.startswith("linux"):
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return None
    if sys.platform == "darwin":
        global _libproc
        try:
            if _libproc is None:
                _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            buf = ctypes.create_string_buffer(2352)  # struct proc_vnodepathinfo
            n = _libproc.proc_pidinfo(ctypes.c_int(pid), ctypes.c_int(9), ctypes.c_uint64(0), buf, ctypes.c_int(2352))
            if n <= 0:
                return None
            return buf.raw[152:152 + 1024].split(b"\0", 1)[0].decode("utf-8", "replace") or None
        except Exception:
            return None
    return None


def env_of(pid: int) -> dict[str, str]:
    try:
        import psutil  # type: ignore
        return dict(psutil.Process(pid).environ())
    except Exception:
        return {}


def _mem(p) -> float:
    try:
        from .. import metrics
        fp = metrics.footprint_mb(p.pid)
    except Exception:
        fp = None
    return fp if fp is not None else float(p.rss_mb or 0)


def find(cfg: dict, procs: dict | None = None, cwd_fn: Callable[[int], str | None] | None = None,
         now: float | None = None, mem_fn: Callable | None = None, adapters=None) -> list[LiveProc]:
    """Top-level agent processes with their tree load."""
    from .. import metrics
    from .registry import ADAPTERS
    if procs is None:
        procs = metrics.process_table()
    cwd_fn = cwd_fn or cwd_of
    mem_fn = mem_fn or _mem
    now = now or time.time()
    pats = [(a.name, [re.compile(p) for p in a.process_patterns], [re.compile(p) for p in getattr(a, "command_patterns", ())])
            for a in (adapters or ADAPTERS) if a.process_patterns or getattr(a, "command_patterns", ())]
    from .hermes import HERMES_ADMIN_RX
    matched: dict[int, str] = {}
    for p in procs.values():
        cmd = p.command or ""
        if not CANDIDATE_RX.search(cmd):
            continue
        prog = program_of(cmd)
        for name, rxs, cmd_rxs in pats:
            if any(r.search(prog) for r in rxs) or any(r.search(cmd) for r in cmd_rxs):
                if name == "hermes" and HERMES_ADMIN_RX.search(cmd):
                    continue
                matched[p.pid] = name
                break
    wd = cfg.get("watchdog", {}) if isinstance(cfg.get("watchdog"), dict) else {}
    heavy_min = float(wd.get("heavy_min_rss_mb", 200))
    never_rxs = [re.compile(p) for p in (wd.get("never_touch") or ())]
    out: list[LiveProc] = []
    for pid, name in matched.items():
        p = procs[pid]
        if matched.get(p.ppid) == name:
            continue  # wrapper/child of the same agent (e.g. node shim -> native binary)
        lp = LiveProc(pid=pid, harness=name, command=p.command, started=now - (p.age_s or 0))
        lp.ids = UUID_RX.findall(p.command)
        m = SESSION_FLAG_RX.search(p.command)
        if m:
            lp.path = m.group(1)
        # tree: descendants, stopping at other top-level agents (their own sessions)
        tree, stack = [pid], list(p.children)
        while stack:
            c = stack.pop()
            if c not in procs or (c in matched and matched.get(procs[c].ppid) != matched[c]):
                continue
            tree.append(c)
            stack.extend(procs[c].children)
        lp.pids = tree
        for c in tree:
            q = procs[c]
            mb = mem_fn(q)
            lp.cpu_pct += float(getattr(q, "cpu", 0.0) or 0.0)
            lp.mem_mb += mb
            if c != pid and mb >= heavy_min and not any(r.search(q.command or "") for r in never_rxs):
                lp.heavy.append(q.command[:300])
                lp.heavy_procs.append({"pid": c, "command": q.command[:300], "mem_mb": round(mb, 1),
                                       "cpu_pct": round(float(getattr(q, "cpu", 0.0) or 0.0), 1)})
        lp.cpu_pct = round(lp.cpu_pct, 1)
        lp.mem_mb = round(lp.mem_mb, 1)
        anc, seen, cur = [], set(), p.ppid
        while cur in procs and cur not in seen and cur > 1:
            seen.add(cur)
            anc.append(procs[cur].command or "")
            cur = procs[cur].ppid
        lp.orca = any(ORCA_RX.search(c) for c in anc)
        try:
            lp.cwd = cwd_fn(pid)
        except Exception:
            lp.cwd = None
        out.append(lp)
    return out


def _same_dir(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    if a.rstrip("/") == b.rstrip("/"):
        return True
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except OSError:
        return False


def _under_dir(child: str | None, root: str | None, home_str: str) -> bool:
    if not child or not root:
        return False
    if _same_dir(child, root):
        return True
    if _same_dir(root, "/") or _same_dir(root, home_str):
        return False
    try:
        rc = os.path.realpath(child).rstrip(os.sep)
        rr = os.path.realpath(root).rstrip(os.sep)
    except OSError:
        rc = child.rstrip("/\\")
        rr = root.rstrip("/\\")
    return bool(rr) and rc.startswith(rr + os.sep)


def _hermes_owner(branch_pids: list[int], candidates: list[SessionInfo],
                  cwd_fn: Callable[[int], str | None], env_fn: Callable[[int], dict[str, str]],
                  h_home: Path) -> SessionInfo | None:
    """Resolve which Hermes session owns a subprocess subtree under the gateway."""
    by_id = {s.id: s for s in candidates}
    for pid in branch_pids:
        try:
            env = env_fn(pid) or {}
        except Exception:
            env = {}
        for k in ("HERMES_SESSION_CHAT_ID", "HERMES_SESSION_ID", "HERMES_SESSION_KEY"):
            v = env.get(k)
            if isinstance(v, str) and v:
                if v in by_id:
                    return by_id[v]
                tail = v.rsplit(":", 1)[-1]
                if tail in by_id:
                    return by_id[tail]
    home_str = str(Path.home())
    h_home_str = str(h_home)
    for pid in branch_pids:
        try:
            cwd = cwd_fn(pid)
        except Exception:
            cwd = None
        if not cwd or _same_dir(cwd, "/") or _same_dir(cwd, home_str) or _same_dir(cwd, h_home_str):
            continue
        exact = [s for s in candidates if _same_dir(cwd, s.cwd)]
        if exact:
            return max(exact, key=lambda s: s.last_active or 0)
        inside = [s for s in candidates if _under_dir(cwd, s.cwd, home_str)]
        if inside:
            return max(inside, key=lambda s: (len(s.cwd or ""), s.last_active or 0))
    return None


def _attach_hermes_hubs(hermes_hubs: list[LiveProc], candidates: list[SessionInfo], claimed: set[int],
                        now: float, *, cfg: dict | None, procs: dict | None,
                        cwd_fn: Callable[[int], str | None] | None,
                        env_fn: Callable[[int], dict[str, str]] | None,
                        mem_fn: Callable | None) -> None:
    """Attribute each Hermes session's own subprocess memory/CPU/heavy work per session instead of
    lumping the entire gateway + Electron UI onto one arbitrary lead chat."""
    from .. import metrics
    from . import hermes as _hermes
    h_home = _hermes.hermes_home()
    active_ids = _hermes.active_session_ids(h_home)
    min_started = min((lp.started or now) for lp in hermes_hubs)
    hub_cands = [s for s in candidates if s.id in active_ids or (
        (s.last_active or 0) >= max(min_started - 120, now - 1800))]
    hub_cands.sort(key=lambda s: (s.id in active_ids, s.last_active or 0), reverse=True)
    if not hub_cands:
        return

    hub_roots = {lp.pid for lp in hermes_hubs}
    for s in hub_cands:
        claimed.add(id(s))
        s.live = True
        s.pids = []
        s.cpu_pct = 0.0
        s.mem_mb = 0.0
        s.heavy = []
        s.heavy_procs = []
        s.shared_mem = False

    if procs is None:
        try:
            procs = metrics.process_table()
        except Exception:
            procs = {}
    if not procs:
        return

    cwd_lookup = cwd_fn or cwd_of
    env_lookup = env_fn or env_of
    mem_lookup = mem_fn or _mem
    wd = (cfg or {}).get("watchdog", {}) if isinstance((cfg or {}).get("watchdog"), dict) else {}
    heavy_min = float(wd.get("heavy_min_rss_mb", 200))
    never_rxs = [re.compile(p) for p in (wd.get("never_touch") or ())]

    # Identify core gateway processes (`gateway run` wrapper + main gateway interpreter) vs per-session workers.
    core_pids: set[int] = set()
    worker_roots: list[int] = []
    for lp in hermes_hubs:
        if "Hermes.app/Contents/MacOS/Hermes" in lp.command:
            core_pids.update(lp.pids)
            continue
        # Walk gateway wrapper chain: any process in lp.pids whose command is the gateway itself is core;
        # its children that are NOT gateway processes are top-level worker branches (terminal, kernel, LSP, MCP).
        gw_self = {pid for pid in lp.pids if pid in procs and (
            pid == lp.pid or bool(re.search(r"(^|\s)gateway(\s|$)", procs[pid].command or "")))}
        core_pids.update(gw_self)
        allowed = set(lp.pids)
        for gpid in gw_self:
            for ch in procs[gpid].children:
                if ch in allowed and ch not in gw_self:
                    worker_roots.append(ch)

    unattributed_pids: list[int] = list(core_pids)
    for root_pid in worker_roots:
        if root_pid not in procs:
            continue
        # Subtree of this worker within the hub's pids
        branch, stack = [root_pid], list(procs[root_pid].children)
        while stack:
            c = stack.pop()
            if c in procs and c not in core_pids:
                branch.append(c)
                stack.extend(procs[c].children)
        owner = _hermes_owner(branch, hub_cands, cwd_lookup, env_lookup, h_home)
        if owner is None:
            unattributed_pids.extend(branch)
            continue
        owner.pids.extend(branch)
        for c in branch:
            q = procs[c]
            mb = mem_lookup(q)
            cpu = float(getattr(q, "cpu", 0.0) or 0.0)
            owner.mem_mb += mb
            owner.cpu_pct += cpu
            if mb >= heavy_min and not any(r.search(q.command or "") for r in never_rxs):
                owner.heavy.append((q.command or "")[:300])
                owner.heavy_procs.append({"pid": c, "command": (q.command or "")[:300],
                                          "mem_mb": round(mb, 1), "cpu_pct": round(cpu, 1)})

    for s in hub_cands:
        # Keep only the session's own worker PIDs in s.pids so pause_session only pauses THIS session's heavy
        # children (never another chat's build/render under the shared gateway). Leftover detection protects
        # hub descendants directly via agent_process patterns.
        s.pids = list(dict.fromkeys(s.pids))
        s.mem_mb = round(s.mem_mb, 1)
        s.cpu_pct = round(s.cpu_pct, 1)

    unattr_heavy: list[dict] = []
    unattr_cmds: list[str] = []
    unattr_mem = 0.0
    unattr_cpu = 0.0
    for c in dict.fromkeys(unattributed_pids):
        if c not in procs or c in core_pids:
            continue
        q = procs[c]
        mb = mem_lookup(q)
        cpu = float(getattr(q, "cpu", 0.0) or 0.0)
        if mb >= heavy_min and not any(r.search(q.command or "") for r in never_rxs):
            cmd_str = (q.command or "")[:300]
            unattr_cmds.append(cmd_str)
            unattr_heavy.append({"pid": c, "command": cmd_str,
                                 "mem_mb": round(mb, 1), "cpu_pct": round(cpu, 1)})
            unattr_mem += mb
            unattr_cpu += cpu
    if unattr_heavy:
        lead = hub_cands[0]
        lead.pids = list(dict.fromkeys([*lead.pids, *(int(hp["pid"]) for hp in unattr_heavy)]))
        lead.heavy.extend(unattr_cmds)
        lead.heavy_procs.extend(unattr_heavy)
        lead.mem_mb = round(lead.mem_mb + unattr_mem, 1)
        lead.cpu_pct = round(lead.cpu_pct + unattr_cpu, 1)
        lead.shared_mem = True


def attach(sessions: list[SessionInfo], lives: list[LiveProc], now: float | None = None, *,
           cfg: dict | None = None, procs: dict | None = None,
           cwd_fn: Callable[[int], str | None] | None = None,
           env_fn: Callable[[int], dict[str, str]] | None = None,
           mem_fn: Callable | None = None) -> list[SessionInfo]:
    """Mark sessions that a live process belongs to; add pid-<pid> sessions for the rest."""
    now = now or time.time()
    claimed: set[int] = set()

    def fill(s: SessionInfo, lp: LiveProc) -> None:
        claimed.add(id(s))
        s.live = True
        s.pids = list(lp.pids)
        s.cpu_pct = lp.cpu_pct
        s.mem_mb = lp.mem_mb
        s.heavy = list(lp.heavy)
        s.heavy_procs = list(lp.heavy_procs)
        if lp.orca and s.harness == "pi":
            s.harness = "orca"
        if not s.cwd and lp.cwd:
            s.cwd, s.project = lp.cwd, project_of(lp.cwd)

    by_harness: dict[str, list[SessionInfo]] = {}
    for s in sessions:
        by_harness.setdefault(s.harness, []).append(s)
    pending: list[LiveProc] = []
    for lp in lives:  # 1) explicit session id / file on the command line
        cands = by_harness.get(lp.harness, [])
        hit = next((s for s in cands if id(s) not in claimed and
                    ((lp.ids and s.id in lp.ids) or (lp.path and s.path and _same_dir(s.path, lp.path)))), None)
        if hit:
            fill(hit, lp)
        else:
            pending.append(lp)
    # 1.5) Hermes gateway + Hermes.app: attribute per-session subprocess trees (by HERMES_SESSION_ID env
    # or project cwd) directly to their owning session; never dump shared Electron/gateway RAM onto one chat.
    hermes_hubs = [lp for lp in pending
                   if lp.harness == "hermes"
                   and ("Hermes.app/Contents/MacOS/Hermes" in lp.command
                        or bool(re.search(r"(^|\s)gateway(\s|$)", lp.command)))]
    if hermes_hubs:
        pending = [lp for lp in pending if lp not in hermes_hubs]
        h_cands = [s for s in by_harness.get("hermes", []) if id(s) not in claimed]
        _attach_hermes_hubs(hermes_hubs, h_cands, claimed, now, cfg=cfg, procs=procs,
                            cwd_fn=cwd_fn, env_fn=env_fn, mem_fn=mem_fn)

    # 2) same cwd: youngest process takes the most recently active session that started after it
    for lp in sorted(pending, key=lambda x: -(x.started or 0)):
        cands = [s for s in by_harness.get(lp.harness, []) if id(s) not in claimed and _same_dir(s.cwd, lp.cwd)
                 and (s.last_active or 0) >= (lp.started or 0) - 120]
        cands.sort(key=lambda s: s.last_active or 0, reverse=True)
        if cands:
            fill(cands[0], lp)
            continue
        if lp.harness == "antigravity" and lp.cwd in (None, "/"):
            hub_cands = [s for s in by_harness.get(lp.harness, []) if id(s) not in claimed
                         and (s.last_active or 0) >= (lp.started or 0) - 120]
            hub_cands.sort(key=lambda s: s.last_active or 0, reverse=True)
            if hub_cands:
                fill(hub_cands[0], lp)
                hub_cands[0].shared_mem = True
                for s in hub_cands[1:]:
                    if (s.last_active or 0) >= now - 1800:
                        claimed.add(id(s))
                        s.live = True
                        s.pids = list(lp.pids)
                        s.shared_mem = True
                continue
        harness = "orca" if (lp.orca and lp.harness == "pi") else lp.harness
        s = SessionInfo(harness=harness, id=f"pid-{lp.pid}", cwd=lp.cwd, project=project_of(lp.cwd),
                        started=lp.started, last_active=now)
        fill(s, lp)
        sessions.append(s)
    return sessions
