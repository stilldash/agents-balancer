"""Watchdog: the escalation ladder.

Every tick:
  trigger firing  -> SIGSTOP the lowest-priority, youngest running heavy process (with its subtree)
  calm N ticks    -> SIGCONT the oldest paused process (one per tick)
  paused > K s and a memory/disk trigger still firing -> SIGTERM (then SIGKILL) the youngest paused

Priority comes from the lease whose owner the process runs under (later < low < normal < high), so
later and low work is paused first. Processes the user paused by hand (`manual`) are never resumed
or killed by the watchdog. With enforce, heavy processes of low/later leases are reniced. Every
tick of `run()` appends one machine sample to <home>/samples.log (the queue reads swap growth from it).

Candidates are heavy processes that run *under* an agent session (claude / pi / orca) or under a
`agents-balancer run` wrapper. Agent processes themselves, their ancestors and `never_touch` matches
are never signalled. Without enforce the watchdog only logs what it would do.
"""
from __future__ import annotations

import json
import os
import re
import signal
import time

from . import config as cfgmod
from . import metrics, priorities, procctl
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
        self.reniced: dict[int, str] = {}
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
        levels = self.levels(procs, out)
        for p in out:
            p.level = levels.get(p.pid, "normal")  # type: ignore[attr-defined]
        # lowest priority first (later, low, normal, high), then youngest; pid breaks 1 s ties
        return sorted(out, key=lambda p: (-priorities.rank(p.level), p.age_s, -p.pid))  # type: ignore[attr-defined]

    def levels(self, procs: dict, cands: list) -> dict[int, str]:
        """Priority of each candidate: the level of the lease whose owner it runs under (nearest
        ancestor wins), else the configured default."""
        default = (self.cfg.get("priorities") or {}).get("default", "normal")
        owners: dict[int, str] = {}
        for l in self.q.read()["leases"].values():
            lvl = priorities.normalize(l.get("priority") or default)
            o = l.get("owner_pid")
            if o and (o not in owners or priorities.rank(lvl) < priorities.rank(owners[o])):
                owners[o] = lvl
        out = {}
        for p in cands:
            out[p.pid] = priorities.normalize(default)
            for a in [p.pid, *metrics.ancestors(procs, p.pid)]:
                if a in owners:
                    out[p.pid] = owners[a]
                    break
        return out

    def renice(self, cands: list) -> None:
        """Lower the CPU priority of heavy low/later work (enforce only; never raises priority)."""
        if not self.enforce:
            return
        want = {"low": "low", "later": "background"}
        for p in cands:
            lvl = want.get(getattr(p, "level", "normal"))
            if lvl and self.reniced.get(p.pid) != lvl:
                try:
                    if procctl.set_priority(p.pid, lvl):
                        self.q.log("watchdog-renice", pid=p.pid, level=lvl, command=p.command[:120])
                except Exception:
                    pass
                self.reniced[p.pid] = lvl

    # ---------- actions ----------
    @staticmethod
    def _tree(procs: dict, pid: int) -> list[int]:
        return [pid] + metrics.descendants(procs, pid)

    def _resume_tree(self, procs: dict, pid: int) -> None:
        procctl.resume(list(reversed(self._tree(procs, pid))))  # children first, then the parent

    def _act(self, verb: str, p: metrics.Proc | None, pid: int, procs: dict, why: str) -> None:
        mode = "enforce" if self.enforce else "dry-run"
        desc = (p.command[:120] if p else "")
        self.out(f"[{mode}] {verb} pid={pid} ({why}) {desc}")
        self.q.log(f"watchdog-{verb}", pid=pid, why=why, mode=mode, command=desc,
                   rss_mb=round(p.rss_mb) if p else None)
        if not self.enforce:
            return
        if verb == "pause":
            procctl.suspend(self._tree(procs, pid))
        elif verb == "resume":
            self._resume_tree(procs, pid)
        elif verb == "kill":
            self._resume_tree(procs, pid)
            procctl.request_exit(self._tree(procs, pid))
            deadline = time.time() + 5
            while time.time() < deadline and metrics.pid_alive(pid):
                time.sleep(0.2)
            if metrics.pid_alive(pid):
                procctl.kill(self._tree(metrics.process_table(), pid))

    def tick(self, snap: metrics.Snapshot | None = None, procs: dict | None = None) -> dict:
        snap = snap or metrics.snapshot()
        procs = procs if procs is not None else metrics.process_table()
        self.record(snap)
        self.last_snap = snap
        self.q.gc(procs)
        try:  # sessions sent to Night carry on when the night window starts
            from . import night
            for k in night.tick(self.q.cfg):
                self.out(f"night: woke {k}")
        except Exception as e:  # noqa: BLE001 - never in the way of the watchdog itself
            self.out(f"night wake failed: {e}")
        paused = self.q.read()["paused"]
        trig = self.triggers(snap)
        action = None
        auto = {pid: i for pid, i in paused.items() if not i.get("manual")}  # the user's pauses stay
        if self.enforce:
            self.renice([p for p in self.candidates(procs) if str(p.pid) not in paused])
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
            elif mem_trig and auto:
                # nothing left to pause: kill the youngest paused one that has waited long enough
                old = [(pid, i) for pid, i in auto.items()
                       if time.time() - i["since"] >= self.w["kill_after_seconds"]]
                if old:
                    pid, info = max(old, key=lambda kv: kv[1].get("started", kv[1]["since"]))  # youngest process
                    self._act("kill", procs.get(int(pid)), int(pid), procs, ",".join(mem_trig))
                    self.q.unmark_paused(int(pid))
                    self.stats["killed"] += 1
                    action = ("kill", int(pid))
        elif auto:
            if self.is_calm(snap):
                self.calm += 1
            if self.calm >= self.w["resume_calm_ticks"]:
                pid, info = min(auto.items(), key=lambda kv: kv[1]["since"])
                self._act("resume", procs.get(int(pid)), int(pid), procs, "calm")
                self.q.unmark_paused(int(pid))
                self.stats["resumed"] += 1
                self.calm = 0
                action = ("resume", int(pid))
        unloaded = None
        if action is None:
            try:  # off unless the user turned it on: free idle Claude Code sessions while memory is short
                from . import claude_sessions
                unloaded = claude_sessions.auto_tick(self.q.cfg, snap.free_pct)
            except Exception as e:  # noqa: BLE001 - never in the way of the watchdog itself
                self.out(f"auto-unload failed: {e}")
        if unloaded:
            self.out(unloaded["message"])
        return {"snapshot": snap.as_dict(), "triggers": trig, "action": action, "unloaded": unloaded}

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
                self.sample(self.last_snap)
                try:  # "Send automatically": at most one share a day, never in the way of the watchdog
                    from . import share
                    share.maybe_auto(self.q.cfg)
                except Exception:  # noqa: BLE001
                    pass
                if r["triggers"] and not r["action"]:
                    self.q.log("watchdog-trigger", triggers=r["triggers"])
                n += 1
                end = time.time() + interval
                while time.time() < end and not stop["flag"]:
                    time.sleep(min(0.5, interval))
        finally:
            self.resume_all()

    def sample(self, snap: metrics.Snapshot, max_bytes: int = 5 * 2**20) -> None:
        """Append one machine sample to <home>/samples.log (rotated to samples.log.1 past max_bytes)."""
        try:
            path = self.q.home / "samples.log"
            if path.exists() and path.stat().st_size > max_bytes:
                os.replace(path, path.with_suffix(".log.1"))
            st = self.q.read()
            # raw numbers (pressure 1/2/4, thermal 0-3)
            row = {"t": round(time.time(), 1), "pressure": snap.pressure, "free_pct": round(snap.free_pct, 1),
                   "swap_gb": round(snap.swap_gb, 2), "thermal": snap.thermal,
                   "disk_free_gb": round(snap.disk_free_gb, 1),
                   "leases": len(st["leases"]), "waiters": len(st["waiters"]), "paused": len(st["paused"])}
            if self.q.home == cfgmod.home():  # checking presence also records away-start / away-end
                try:
                    row["away"] = int(priorities.away_active(self.cfg))
                except Exception:  # noqa: BLE001
                    pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except OSError:
            pass

    def resume_all(self) -> None:
        """Never leave processes stopped behind us."""
        if not self.enforce:
            return
        procs = metrics.process_table()
        for pid, info in list(self.q.read()["paused"].items()):
            if info.get("manual"):
                continue  # paused by the user: it stays paused until they resume it
            self._act("resume", procs.get(int(pid)), int(pid), procs, "watchdog-exit")
            self.q.unmark_paused(int(pid))
