"""Slot queue: leases on resource classes, stored in one JSON file under an flock.

Every client (Claude Code hook, pi extension, `agents-balancer run`) goes through `Queue`.
There is no server process to keep alive: whoever touches the state cleans it up.

A lease is freed when
  - its owner releases it, or
  - its owner pid is gone, or
  - it was released "soft" (the tool call returned) and no matching heavy process is left
    under the owner agent (covers `blender ... &` and background shells), or
  - it outlived general.lease_max_seconds.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import config as cfgmod
from . import learn, metrics, priorities
from .locking import locked


# Resource classes that live on another machine (see offload.py).
REMOTE_CLASSES = {"offload"}


def notify(title: str, text: str) -> None:
    """Best-effort desktop notification; through the desktop app when it runs. Never blocks or raises."""
    from .notes import notify as _notify
    _notify(title, text)


# Our own processes (hooks, `run` wrappers) are python too: a hook waiting for the agent's next slot must
# not look like the tail of its previous python tool call.
_OWN_PROCESS = re.compile(r"-m agents_balancer\b|(^|[/\\\s])agents-balancer(\.exe|\.cmd)?(\s|$)")


class Queue:
    def __init__(self, cfg: dict | None = None, home: Path | None = None):
        self.cfg = cfg or cfgmod.load()
        self.home = home or cfgmod.home()
        self.home.mkdir(parents=True, exist_ok=True)
        self.state_path = self.home / "state.json"
        self.lock_path = self.home / "state.lock"
        self.log_path = self.home / "events.log"

    # ---------- storage ----------
    @contextmanager
    def _locked(self):
        with locked(self.lock_path):
            try:
                st = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                st = {}
            st.setdefault("leases", {})
            st.setdefault("waiters", {})
            st.setdefault("sessions", {})
            st.setdefault("paused", {})
            st.setdefault("turns", {})
            yield st
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
            os.replace(tmp, self.state_path)

    def read(self) -> dict:
        with self._locked() as st:
            self._gc(st)
            return json.loads(json.dumps(st))

    def log(self, event: str, **kw) -> None:
        kw = {"t": round(time.time(), 2), "event": event, **kw}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(kw) + "\n")

    # ---------- garbage collection ----------
    def _gc(self, st: dict, procs: dict | None = None) -> None:
        now = time.time()
        gen = self.cfg["general"]
        procs = self._sample_peaks(st, procs)
        for lid, l in list(st["leases"].items()):
            reason = None
            if not metrics.pid_alive(l["owner_pid"]):
                reason = "owner-dead"
            elif now - l["created"] > gen["lease_max_seconds"]:
                reason = "expired"
            elif l.get("soft_released"):
                if procs is None:
                    procs = metrics.process_table()
                if not self._tracked_alive(l, procs):
                    reason = "tracked-done"
            if reason:
                del st["leases"][lid]
                self.log("release", lease=lid, reason=reason, label=l.get("label"))
                if reason == "tracked-done":
                    self._learn(l)
                self._later_done(st, l)
        for wid, w in list(st["waiters"].items()):
            if not metrics.pid_alive(w["pid"]) or now - w["seen"] > gen["waiter_stale_seconds"]:
                del st["waiters"][wid]
        # A session counts towards the ceiling while it holds work and for a short grace period after,
        # so a build-test loop keeps its place, but a session that finished long ago frees it.
        holding = {l.get("session") for l in st["leases"].values()}
        idle_s = gen.get("session_idle_seconds", 300)
        for sk, s in list(st["sessions"].items()):
            if sk in holding:
                s["last"] = now
            if not metrics.pid_alive(s["pid"]) or (sk not in holding and now - s.get("last", s["since"]) > idle_s):
                del st["sessions"][sk]
        for pid in list(st["paused"]):
            if not metrics.pid_alive(int(pid)):
                del st["paused"][pid]
        # A turn whose agent died, or that never got its end event, stops counting after a while.
        for sk, tr in list(st.get("turns", {}).items()):
            if not metrics.pid_alive(tr.get("pid", 0)) or now - tr.get("seen", tr["since"]) > gen.get("turn_max_seconds", 3 * 3600):
                del st["turns"][sk]

    @staticmethod
    def _call_procs(lease: dict, procs: dict, rx: str = "") -> list:
        """Processes under the lease's owner that the call started (matching `rx` when given)."""
        r = re.compile(rx) if rx else None
        now = time.time()
        # Only processes started while the tool call ran count: from the lease (a few seconds of slack)
        # to the soft release. A matching process the agent starts later belongs to a later call (its next
        # `python3 ...`, or the hook that waits for the next slot) and must not keep this lease alive.
        until = lease.get("soft_released", now) + 2
        out = []
        for pid in metrics.descendants(procs, lease["owner_pid"]):
            p = procs.get(pid)
            if (p and (r is None or r.search(p.command)) and not _OWN_PROCESS.search(p.command)
                    and lease["created"] - 5 <= now - p.age_s <= until):
                out.append(p)
        return out

    @classmethod
    def _tracked_alive(cls, lease: dict, procs: dict) -> bool:
        rx = lease.get("track")
        return bool(rx) and bool(cls._call_procs(lease, procs, rx))

    # ---------- learned demands ----------
    def _sample_peaks(self, st: dict, procs: dict | None) -> dict | None:
        """Raise each learnable lease's peak to the combined RSS its call's processes use now. Piggybacks on
        whoever runs the GC (waiting hooks every second, the watchdog every tick), at most once a second."""
        live = [l for l in st["leases"].values() if l.get("learn") and not l["learn"].get("skip")]
        now = time.time()
        if not live or now - st.get("sampled", 0) < 1.0:
            return procs
        st["sampled"] = now
        if procs is None:
            procs = metrics.process_table()
        paused = {int(pid) for pid, i in st["paused"].items() if not i.get("dry_run")}
        for l in live:
            if not metrics.pid_alive(l["owner_pid"]):
                continue
            mine = self._call_procs(l, procs)
            if any(p.pid in paused for p in mine):
                l["learn"]["skip"] = "paused"  # a paused or killed run says nothing about the command's peak
                continue
            # Physical footprint where the OS has it: RSS misses compressed pages, which macOS makes fast.
            gb = sum(max(p.rss_mb, metrics.footprint_mb(p.pid) or 0) for p in mine) / 1024
            if gb > l["learn"].get("peak_gb", 0):
                l["learn"]["peak_gb"] = round(gb, 3)
        return procs

    def _learn(self, lease: dict) -> None:
        """Store the peak of a lease that ended normally."""
        info = lease.get("learn") or {}
        if not info.get("key") or info.get("skip") or not learn.enabled(self.cfg) or info.get("peak_gb", 0) <= 0:
            return
        try:
            p = learn.Profiles(self.home).record(info["key"], info["peak_gb"], info.get("rule_mem", 0))
            self.log("learned", key=info["key"], peak_gb=info["peak_gb"], runs=p["n"])
        except OSError:
            pass

    # ---------- admission ----------
    def capacity(self) -> dict:
        return {k: float(v) for k, v in self.cfg["capacity"].items()}

    def usage(self, st: dict) -> dict:
        used: dict[str, float] = {}
        for l in st["leases"].values():
            for k, v in l["demand"].items():
                used[k] = used.get(k, 0) + v
        return used

    def gate_reason(self, snap: metrics.Snapshot) -> str | None:
        g = self.cfg["gates"]
        if snap.pressure >= 4:
            return "memory pressure critical"
        if snap.free_pct < g["min_free_pct"]:
            return f"available memory {snap.free_pct}% < {g['min_free_pct']}%"
        if snap.swap_gb > g["max_swap_gb"]:
            return f"swap {snap.swap_gb:.1f} GB > {g['max_swap_gb']} GB"
        grew = self.swap_growth(snap.swap_gb)
        if grew > g.get("max_swap_growth_gb", 1.5):
            return f"swap grew {grew:.1f} GB in 10 min"
        if snap.disk_free_gb < g["min_disk_free_gb"]:
            return f"disk free {snap.disk_free_gb:.0f} GB < {g['min_disk_free_gb']} GB"
        if snap.thermal > g["max_thermal_state"]:
            return f"thermal {metrics.THERMAL_NAMES.get(snap.thermal)}"
        return None

    def swap_growth(self, swap_now: float, window_s: float = 600) -> float:
        """GB of swap gained since the lowest point of the last `window_s` (watchdog samples)."""
        path = self.home / "samples.log"
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                start = max(0, f.tell() - 16384)  # ~10 min of 10 s samples is about 7 KB
                f.seek(start)
                tail = f.read().decode("utf-8", "replace").splitlines()[1 if start else 0:]
        except OSError:
            return 0.0
        cutoff = time.time() - window_s
        low = None
        for line in tail:
            try:
                s = json.loads(line)
            except json.JSONDecodeError:
                continue
            if s.get("t", 0) >= cutoff and isinstance(s.get("swap_gb"), (int, float)):
                low = s["swap_gb"] if low is None else min(low, s["swap_gb"])
        return max(0.0, swap_now - low) if low is not None else 0.0

    def _fits(self, demand: dict, used: dict, cap: dict) -> list[str]:
        """Resource names that are short for this demand."""
        short = []
        for k, v in demand.items():
            if v <= 0:
                continue
            c = cap.get(k)
            if c is None:
                continue
            # A single request bigger than the whole capacity still runs, alone.
            if used.get(k, 0) > 0 and used.get(k, 0) + v > c:
                short.append(k)
        return short

    def _decide(self, st: dict, wid: str, snap: metrics.Snapshot) -> tuple[bool, str]:
        """Grant waiter `wid` now? FIFO with backfill: a later waiter may pass an earlier one
        only if it needs none of the resources the earlier one is waiting for."""
        cap = self.capacity()
        used = self.usage(st)
        blocked: set[str] = set()
        gate = self.gate_reason(snap)
        if not st["leases"] and gate and not (gate.startswith("memory pressure") or gate.startswith("disk")):
            gate = None  # nothing of ours is running: soft gates must not stall the queue forever
        # Leases granted moments ago have not allocated their memory yet; count it as already gone.
        ram = cfgmod.physical_ram_gb()
        ramp = self.cfg["general"].get("ramp_seconds", 30)
        now = time.time()
        pending_gb = sum(l["demand"].get("mem_gb", 0) for l in st["leases"].values() if now - l["created"] < ramp)
        min_free = self.cfg["gates"]["min_free_pct"]
        maxs = self.cfg["general"]["max_active_sessions"]
        admitted = {k for k in st["sessions"]}
        away = None
        pstate = priorities.load_state()
        order = sorted(st["waiters"].items(), key=lambda kv: (
            priorities.rank(kv[1].get("priority")), priorities.order_index(kv[1].get("project"), pstate),
            kv[1]["enqueued"]))
        for oid, w in order:
            needs = {k for k, v in w["demand"].items() if v > 0}
            if priorities.normalize(w.get("priority")) == "later":
                if away is None:
                    away = priorities.away_active(self.cfg) or bool(
                        priorities.away_prefs(self.cfg, pstate)["run_when_idle"] and not st["leases"])
                if not away:
                    reason = "saved for later: starts when you step away"
                    if oid == wid:
                        return (False, reason)
                    continue  # does not hold anything up
            short = self._fits(w["demand"], used, cap)
            local = bool(needs - REMOTE_CLASSES)  # remote-only demands skip local gates and the ceiling
            reason = None
            if short:
                reason = "waiting for " + ", ".join(short)
            elif needs & blocked:
                reason = "queued behind earlier request for " + ", ".join(sorted(needs & blocked))
            elif not local:
                pass
            elif gate:
                reason = gate
            elif st["leases"] and (snap.free_pct - 100 * (pending_gb + w["demand"].get("mem_gb", 0)) / ram) < min_free:
                reason = (f"not enough headroom: {snap.free_pct}% available, {pending_gb:g} GB just granted, "
                          f"{w['demand'].get('mem_gb', 0):g} GB requested")
            elif maxs and w.get("session") and w["session"] not in admitted and len(admitted) >= maxs:
                reason = f"session ceiling ({len(admitted)}/{maxs} sessions active)"
            if oid == wid:
                return (reason is None, reason or "ok")
            if reason:
                # Hold back only what this waiter is short of, so a queued Rust build does not stop
                # a small test run that needs only a free CPU slot.
                blocked |= set(short) if short else (needs & blocked)
            else:
                # an earlier waiter would be granted first; account for it
                for k, v in w["demand"].items():
                    used[k] = used.get(k, 0) + v
                pending_gb += w["demand"].get("mem_gb", 0)
                if w.get("session"):
                    admitted.add(w["session"])
        return (False, "not queued")

    # ---------- public API ----------
    def try_acquire(self, wid: str, demand: dict, owner_pid: int, *, label: str = "", session: str = "",
                    track: str = "", client_pid: int | None = None, snap: metrics.Snapshot | None = None,
                    priority: str = "normal", project: str = "", cwd: str = "", learn: dict | None = None) -> dict:
        """Register/refresh waiter `wid`; grant it if possible. Returns {granted, reason, position}."""
        snap = snap or metrics.snapshot()
        priority = priorities.normalize(priority)
        with self._locked() as st:
            self._gc(st)
            now = time.time()
            if wid in st["leases"]:
                st["leases"][wid].pop("soft_released", None)
                st["waiters"].pop(wid, None)
                if session:
                    st["sessions"].setdefault(session, {"pid": owner_pid, "since": now})["last"] = now
                return {"granted": True, "reason": "ok", "position": 0}
            w = st["waiters"].get(wid)
            if w is None:
                w = st["waiters"][wid] = {"demand": demand, "pid": client_pid or os.getpid(), "owner_pid": owner_pid,
                                          "label": label, "session": session, "enqueued": now, "track": track,
                                          "priority": priority, "project": project, "cwd": cwd}
                self.log("enqueue", waiter=wid, label=label, demand=demand, session=session, priority=priority)
            w["seen"] = now
            ok, reason = self._decide(st, wid, snap)
            w["reason"] = None if ok else reason
            pos = 1 + sum(1 for x in st["waiters"].values() if x["enqueued"] < w["enqueued"])
            if ok:
                del st["waiters"][wid]
                st["leases"][wid] = {"demand": demand, "owner_pid": owner_pid, "label": label, "session": session,
                                     "created": now, "track": track, "waited": round(now - w["enqueued"], 1),
                                     "priority": w.get("priority", "normal"), "project": w.get("project", ""),
                                     "cwd": w.get("cwd", "")}
                if learn:
                    st["leases"][wid]["learn"] = dict(learn)
                if session:
                    st["sessions"].setdefault(session, {"pid": owner_pid, "since": now})["last"] = now
                self.log("grant", lease=wid, label=label, demand=demand, waited=round(now - w["enqueued"], 1),
                         session=session, priority=w.get("priority", "normal"), project=w.get("project", ""))
            return {"granted": ok, "reason": reason, "position": pos}

    def acquire(self, demand: dict, owner_pid: int, *, label: str = "", session: str = "", track: str = "",
                timeout: float | None = None, poll: float = 1.0, on_wait=None, lease_id: str | None = None,
                priority: str = "normal", project: str = "", cwd: str = "", learn: dict | None = None) -> str | None:
        """Block until granted. Returns lease id, or None on timeout."""
        wid = lease_id or uuid.uuid4().hex[:12]
        start = time.time()
        last_reason = None
        while True:
            r = self.try_acquire(wid, demand, owner_pid, label=label, session=session, track=track, priority=priority,
                                 project=project, cwd=cwd, learn=learn)
            if r["granted"]:
                return wid
            if on_wait and r["reason"] != last_reason:
                on_wait(r)
                last_reason = r["reason"]
            if timeout is not None and time.time() - start >= timeout:
                self.cancel(wid)
                return None
            time.sleep(poll)

    def cancel(self, wid: str) -> None:
        with self._locked() as st:
            st["waiters"].pop(wid, None)

    def release(self, lid: str, soft: bool = False) -> bool:
        """Hard release frees now. Soft release frees once the tracked process is gone."""
        with self._locked() as st:
            l = st["leases"].get(lid)
            st["waiters"].pop(lid, None)
            if not l:
                return False
            if soft and l.get("track"):
                l["soft_released"] = time.time()
                self._gc(st)
            else:
                del st["leases"][lid]
                self.log("release", lease=lid, reason="released", label=l.get("label"))
                self._learn(l)
                self._later_done(st, l)
            return True

    def _later_done(self, st: dict, lease: dict) -> None:
        """Count finished `later` work; one notification once none is left running or waiting."""
        if priorities.normalize(lease.get("priority")) != "later":
            return
        st["later_done"] = st.get("later_done", 0) + 1
        busy = any(priorities.normalize(x.get("priority")) == "later"
                   for x in [*st["leases"].values(), *st["waiters"].values()])
        if busy:
            return
        n, st["later_done"] = st["later_done"], 0
        self.log("later-done", tasks=n)
        if priorities.away_prefs(self.cfg)["notify"]:
            notify("Agents Balancer", f"Saved work finished: {n} task{'s' if n != 1 else ''}.")

    def set_waiting_priority(self, level: str, *, session: str = "", project: str = "") -> int:
        """Re-level queued work of a session ("<id>" or "<harness>:<id>") or project. Returns how many moved."""
        level = priorities.normalize(level)
        n = 0
        with self._locked() as st:
            for w in st["waiters"].values():
                ws = str(w.get("session") or "")
                if (session and session in (ws, ws.split(":", 1)[-1])) or (project and w.get("project") == project):
                    w["priority"] = level
                    n += 1
        return n

    def release_session(self, session: str) -> int:
        n = 0
        with self._locked() as st:
            for lid, l in list(st["leases"].items()):
                if l.get("session") == session:
                    l["soft_released"] = time.time()
                    n += 1
            for wid, w in list(st["waiters"].items()):
                if w.get("session") == session:
                    del st["waiters"][wid]
            self._gc(st)
        return n

    # ---------- agent turns ----------
    def turn(self, session: str, active: bool, pid: int = 0) -> None:
        """Record that an agent is working on a prompt (from the prompt until it stops)."""
        now = time.time()
        with self._locked() as st:
            if not active:
                st["turns"].pop(session, None)
                return
            if session not in st["turns"] and not pid:
                return
            tr = st["turns"].setdefault(session, {"since": now, "pid": pid})
            tr["seen"] = now
            if pid:
                tr["pid"] = pid

    def gc(self, procs: dict | None = None) -> None:
        with self._locked() as st:
            self._gc(st, procs)

    # ---------- watchdog bookkeeping ----------
    def mark_paused(self, pid: int, info: dict) -> None:
        with self._locked() as st:
            st["paused"][str(pid)] = info

    def unmark_paused(self, pid: int) -> None:
        with self._locked() as st:
            st["paused"].pop(str(pid), None)


_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w-]*)\1")
_DATA_CMDS = {"cat", "tee", "printf", "echo", "read"}


def strip_data_heredocs(command: str) -> str:
    """Drop heredoc bodies that are only text written to a file (`cat >> notes.md <<'EOF' ... EOF`), so a note
    that mentions `cargo build` is not mistaken for a build. Bodies fed to an interpreter (`python3 - <<EOF`)
    are kept: they are the program."""
    if "<<" not in (command or ""):
        return command
    lines, out, i = command.split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = _HEREDOC.search(line)
        i += 1
        if not m:
            continue
        seg = re.split(r"&&|\|\||;|\|", line[:m.start()])[-1].split()
        if not seg or seg[0].rsplit("/", 1)[-1] not in _DATA_CMDS:
            continue
        end = m.group(2)
        while i < len(lines) and lines[i].strip() != end:
            i += 1
        if i < len(lines):
            out.append(lines[i])
            i += 1
    return "\n".join(out)


def classify(cfg: dict, tool: str, command: str = "") -> dict | None:
    """Return the first rule matching this tool call, or None for light work."""
    import fnmatch
    command = strip_data_heredocs(command or "")
    if "agents-balancer" in command and re.search(r"\bagents-balancer\s+(run|offload)\b", command):
        return None  # already wrapped; the wrapper holds its own lease
    for rule in cfg["rules"]:
        tools = rule.get("tool", [])
        if tools and not any(fnmatch.fnmatchcase(tool, t) or fnmatch.fnmatchcase(tool.lower(), t.lower()) for t in tools):
            continue
        rx = rule.get("command")
        if rx and not re.search(rx, command or ""):
            continue
        return rule
    return None
