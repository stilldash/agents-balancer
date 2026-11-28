"""Watchdog: the escalation ladder.

Every tick:
  trigger firing  -> SIGSTOP the youngest running heavy process (with its subtree)
  calm N ticks    -> SIGCONT the oldest paused process (one per tick)
  paused > K s and a memory/disk trigger still firing -> SIGTERM (then SIGKILL) the youngest paused

Candidates are heavy processes that run *under* an agent session (claude / pi / orca) or under a
`agents-balancer run` wrapper. Agent processes themselves, their ancestors and `never_touch` matches
are never signalled. Without enforce the watchdog only logs what it would do.
"""
from __future__ import annotations

import os
import re
import signal
import time

from . import metrics
from .slots import Queue


class Watchdog:
    def __init__(self, queue: Queue, enforce: bool | None = None, only_tree: int | None = None, log=print):
        self.q = queue
        self.cfg = queue.cfg
        self.w = self.cfg["watchdog"]
        self.enforce = self.cfg["general"]["enforce"] if enforce is None else enforce
        self.only_tree = only_tree
        self.calm = 0
        self.swap_hist: list[tuple[float, float]] = []
        self.out = log
        self.stats = {"paused": 0, "resumed": 0, "killed": 0}
        self._rx = {k: [re.compile(p) for p in self.w[k]] for k in ("heavy_process", "agent_process", "never_touch")}

    # ---------- triggers ----------
    def triggers(self, s: metrics.Snapshot) -> list[str]:
        w = self.w
        t = []
        if w["pause_on_critical_pressure"] and s.pressure >= 4:
            t.append("mem:pressure-critical")
        if s.free_pct < w["pause_free_pct"]:
            t.append(f"mem:free {s.free_pct}%")
        if s.swap_gb > w["pause_swap_gb"]:
            t.append(f"mem:swap {s.swap_gb:.1f}G")
        growth = self.swap_growth_per_min()
        if growth > w.get("pause_swap_growth_gb_per_min", 1e9):
            t.append(f"mem:swap +{growth:.1f}G/min")
        if s.disk_free_gb < w["pause_disk_free_gb"]:
            t.append(f"disk:free {s.disk_free_gb:.1f}G")
        if s.thermal >= w["pause_thermal_state"]:
            t.append(f"thermal:{metrics.THERMAL_NAMES.get(s.thermal)}")
        return t

    def record(self, s: metrics.Snapshot) -> None:
        self.swap_hist.append((s.t, s.swap_gb))
        self.swap_hist = [(t, v) for t, v in self.swap_hist if s.t - t <= 90]

    def swap_growth_per_min(self) -> float:
        """Swap growth over the last ~minute, GB/min (0 until there are two samples 20 s apart)."""
        if len(self.swap_hist) < 2:
            return 0.0
        (t0, v0), (t1, v1) = self.swap_hist[0], self.swap_hist[-1]
        if t1 - t0 < 20:
            return 0.0
        return max(0.0, (v1 - v0) / (t1 - t0) * 60)

    def is_calm(self, s: metrics.Snapshot) -> bool:
        return (not self.triggers(s) and s.free_pct >= self.w["resume_free_pct"]
                and s.thermal < self.w["pause_thermal_state"] and s.pressure < 4)

    # ---------- candidates ----------
    def _match(self, key: str, cmd: str) -> bool:
        return any(r.search(cmd) for r in self._rx[key])

    def candidates(self, procs: dict) -> list[metrics.Proc]:
        """Heavy processes we may pause, youngest first."""
        roots: set[int] = set()
        if self.only_tree:
            roots = {self.only_tree}
        else:
            roots = {p.pid for p in procs.values() if self._match("agent_process", p.command)}
            roots |= {l["owner_pid"] for l in self.q.read()["leases"].values()}
        protected: set[int] = {os.getpid()} | set(metrics.ancestors(procs, os.getpid()))
        for r in roots:
            if not self.only_tree:
                protected.add(r)
            protected |= set(metrics.ancestors(procs, r))
        under: set[int] = set()
        for r in roots:
            under |= set(metrics.descendants(procs, r))
        out = []
        for pid in under - protected:
            p = procs.get(pid)
            if not p or self._match("never_touch", p.command) or self._match("agent_process", p.command):
                continue
            fp = metrics.footprint_mb(pid)
            if fp is not None:
                p.rss_mb = max(p.rss_mb, fp)
            heavy = p.rss_mb >= self.w["heavy_rss_mb"] or (
                self._match("heavy_process", p.command) and p.rss_mb >= self.w["heavy_min_rss_mb"])
            if heavy:
                out.append(p)
        # skip children of another candidate: pausing the parent subtree covers them
        ids = {p.pid for p in out}
        out = [p for p in out if not set(metrics.ancestors(procs, p.pid)) & ids]
        return sorted(out, key=lambda p: (p.age_s, -p.pid))  # youngest first; pid breaks 1 s ties

    # ---------- actions ----------
    def _signal_tree(self, procs: dict, pid: int, sig: int) -> None:
        targets = [pid] + metrics.descendants(procs, pid)
        if sig == signal.SIGCONT:
            targets.reverse()
        for t in targets:
            try:
                os.kill(t, sig)
            except (ProcessLookupError, PermissionError):
                pass

    def _act(self, verb: str, p: metrics.Proc | None, pid: int, procs: dict, why: str) -> None:
        mode = "enforce" if self.enforce else "dry-run"
        desc = (p.command[:120] if p else "")
        self.out(f"[{mode}] {verb} pid={pid} ({why}) {desc}")
        self.q.log(f"watchdog-{verb}", pid=pid, why=why, mode=mode, command=desc,
                   rss_mb=round(p.rss_mb) if p else None)
        if not self.enforce:
            return
        if verb == "pause":
            self._signal_tree(procs, pid, signal.SIGSTOP)
        elif verb == "resume":
            self._signal_tree(procs, pid, signal.SIGCONT)
        elif verb == "kill":
            self._signal_tree(procs, pid, signal.SIGCONT)
            self._signal_tree(procs, pid, signal.SIGTERM)
            deadline = time.time() + 5
            while time.time() < deadline and metrics.pid_alive(pid):
                time.sleep(0.2)
            if metrics.pid_alive(pid):
                self._signal_tree(metrics.process_table(), pid, signal.SIGKILL)

    def tick(self, snap: metrics.Snapshot | None = None, procs: dict | None = None) -> dict:
        snap = snap or metrics.snapshot()
        procs = procs if procs is not None else metrics.process_table()
        self.record(snap)
        self.q.gc()
        paused = self.q.read()["paused"]
        trig = self.triggers(snap)
        action = None
        if trig:
            self.calm = 0
            mem_trig = [t for t in trig if t.startswith(("mem:", "disk:"))]
            running = [p for p in self.candidates(procs) if str(p.pid) not in paused]
            if running:
                p = running[0]
                self._act("pause", p, p.pid, procs, ",".join(trig))
                self.q.mark_paused(p.pid, {"since": time.time(), "started": time.time() - p.age_s + p.pid * 1e-9,
                                           "why": trig, "command": p.command[:200],
                                           "dry_run": not self.enforce})
                self.stats["paused"] += 1
                action = ("pause", p.pid)
            elif mem_trig and paused:
                # nothing left to pause: kill the youngest paused one that has waited long enough
                old = [(pid, i) for pid, i in paused.items()
                       if time.time() - i["since"] >= self.w["kill_after_seconds"]]
                if old:
                    pid, info = max(old, key=lambda kv: kv[1].get("started", kv[1]["since"]))  # youngest process
                    self._act("kill", procs.get(int(pid)), int(pid), procs, ",".join(mem_trig))
                    self.q.unmark_paused(int(pid))
                    self.stats["killed"] += 1
                    action = ("kill", int(pid))
        elif paused:
            if self.is_calm(snap):
                self.calm += 1
            if self.calm >= self.w["resume_calm_ticks"]:
                pid, info = min(paused.items(), key=lambda kv: kv[1]["since"])
                self._act("resume", procs.get(int(pid)), int(pid), procs, "calm")
                self.q.unmark_paused(int(pid))
                self.stats["resumed"] += 1
                self.calm = 0
                action = ("resume", int(pid))
        return {"snapshot": snap.as_dict(), "triggers": trig, "action": action}

    def run(self, interval: float | None = None, max_ticks: int | None = None) -> None:
        interval = interval or self.cfg["general"]["poll_seconds"]
        n = 0
        stop = {"flag": False}

        def _stop(*_):
            stop["flag"] = True
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        self.out(f"agents-balancer watchdog: {'ENFORCE' if self.enforce else 'dry-run'}, every {interval}s")
        try:
            while not stop["flag"] and (max_ticks is None or n < max_ticks):
                r = self.tick()
                if r["triggers"] and not r["action"]:
                    self.q.log("watchdog-trigger", triggers=r["triggers"])
                n += 1
                end = time.time() + interval
                while time.time() < end and not stop["flag"]:
                    time.sleep(min(0.5, interval))
        finally:
            self.resume_all()

    def resume_all(self) -> None:
        """Never leave processes stopped behind us."""
        if not self.enforce:
            return
        procs = metrics.process_table()
        for pid in list(self.q.read()["paused"]):
            self._act("resume", procs.get(int(pid)), int(pid), procs, "watchdog-exit")
            self.q.unmark_paused(int(pid))
