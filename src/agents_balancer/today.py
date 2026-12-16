"""The panel's "Today" view: how the day went, in a few readable lines.

Everything is read from what the balancer already records in its home folder:
  samples.log  one machine sample per watchdog tick (pressure 1/2/4, free %, swap, disk)
  events.log   queue and watchdog events (enqueue, grant, release, watchdog-pause/-resume/-kill,
               away-start/away-end)

`summary(cfg)` returns
  series      memory pressure and swap for the day, one point per 5 minutes
  away        the periods you were away (screen locked / idle / forced on)
  incidents   numbered slow patches (pressure critical, or swap grew 2 GB in 10 minutes) with what was
              running and what the balancer did, and away runs with what ran while you were gone
  headline    "All calm. One slow patch today, at 14:12." and the status line under it
  leftovers   "Worth closing": dev servers, browser automation servers and test runners that an agent
              started and left behind when its session ended
  footer      "Today the balancer ran 47 heavy tasks; 12 waited about 3 min each. ..."

`close_leftovers(cfg, ids)` asks those leftovers to exit (SIGTERM, then SIGKILL after 5 s). It only
signals processes that are detected as leftovers again right before, never anything else.

A leftover must be all of these: an orphan (its parent is gone, so init/launchd adopted it) whose
process tree runs a dev server, a browser automation server or a test runner; not under any live agent
and not born while a live session was working in the same folder; and started by an agent, shown by an
agent's environment variable or by a recorded agent session in the same folder that was active when it
started and has ended since.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import config as cfgmod
from . import metrics

BUCKET_S = 300
DAY_FROM_HOUR = 8
SWAP_JUMP_GB = 2.0
SWAP_WINDOW_S = 600
MERGE_GAP_S = 300
WAITED_S = 10.0
MAX_READ = 16 * 2**20
LEVEL_NAMES = {1: "normal", 2: "warn", 4: "critical"}

# Environment variables agents set for the commands they run.
AGENT_ENV = {"CLAUDECODE": "claude-code", "CLAUDE_CODE_ENTRYPOINT": "claude-code", "CODEX_SANDBOX": "codex",
             "CODEX_SANDBOX_NETWORK_DISABLED": "codex", "CODEX_MANAGED_BY_NPM": "codex", "GEMINI_CLI": "gemini",
             "ANTIGRAVITY_AGENT": "antigravity", "HERMES_AGENT": "hermes", "HERMES_SESSION_ID": "hermes",
             "KIMI_CODE": "kimi", "QWEN_CODE": "qwen", "ZCODE": "zai",
             "OPENCODE": "opencode", "CURSOR_AGENT": "cursor",
             "PI_CODING_AGENT": "pi", "AGENTS_BALANCER_SESSION": ""}

# Kinds of leftover, checked in this order (a Playwright test run is a test runner, not a browser).
KINDS = [
    ("tests", re.compile(r"\b(?:pytest|py\.test|jest|vitest|mocha)\b|\bplaywright\s+test\b")),
    ("browser", re.compile(r"(?i)chromedriver|geckodriver|msedgedriver|chrome-headless|headless_shell|ms-playwright"
                           r"|puppeteer|playwright|--headless\b|--remote-debugging-(?:port|pipe)")),
    ("dev-server", re.compile(r"\bvite\b|\bnext\s+(?:dev|start)\b|next-server|webpack(?:-dev-server|\s+serve)"
                              r"|\b(?:nuxt|astro|remix|svelte-kit)\s+dev\b|-m\s+http\.server\b|\buvicorn\b"
                              r"|\bflask\s+run\b|manage\.py\s+runserver\b|\bhttp-server\b|\bjekyll\s+serve\b"
                              r"|\bhugo\s+server\b|\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:dev|start|serve|preview)\b")),
]
KIND_NAMES = {"tests": ("Test runner", "test runners"), "browser": ("Browser automation server",
              "browser automation servers"), "dev-server": ("Dev server", "dev servers")}
ADOPTERS = re.compile(r"(^|/)(launchd|init|systemd)( |$)")

_NUM = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]


# ---------------------------------------------------------------- small helpers
def _hm(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


def _count(n: int) -> str:
    return _NUM[n] if 0 <= n < len(_NUM) else str(n)


def _article(word: str) -> str:
    return "an" if word[:1] in "aeiouAEIOUX" else "a"


def _one(name: str) -> str:
    """"a Rust build", "an Xcode build", but "Python tests" (already plural)."""
    return name if name.endswith("s") else f"{_article(name)} {name}"


def _plural(name: str) -> str:
    return name if name.endswith("s") else name + "s"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _join(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _dur(seconds: float) -> str:
    m = int(round(max(0.0, seconds) / 60))
    if m < 1:
        return "under a minute"
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _ago(seconds: float) -> str:
    s = max(0.0, seconds)
    if s < 90:
        return "a minute ago"
    if s < 3600:
        return f"{int(round(s / 60))} minutes ago"
    h = int(round(s / 3600))
    return "an hour ago" if h == 1 else f"{h} hours ago"


def _wait(seconds: float) -> str:
    return f"{int(round(seconds))} s" if seconds < 90 else f"{int(round(seconds / 60))} min"


def day_start(now: float | None = None) -> float:
    lt = time.localtime(now or time.time())
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def _read_since(paths: list[Path], since: float) -> list[dict]:
    """JSON lines newer than `since` from these logs (oldest file first), at most MAX_READ from each end."""
    rows: list[dict] = []
    for path in paths:
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                start = max(0, f.tell() - MAX_READ)
                f.seek(start)
                lines = f.read().decode("utf-8", "replace").splitlines()[1 if start else 0:]
        except OSError:
            continue
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and isinstance(r.get("t"), (int, float)) and r["t"] >= since:
                rows.append(r)
    rows.sort(key=lambda r: r["t"])
    return rows


def read_samples(home: Path, since: float) -> list[dict]:
    return _read_since([home / "samples.log.1", home / "samples.log"], since)


def read_events(home: Path, since: float) -> list[dict]:
    return _read_since([home / "events.log"], since)


# ---------------------------------------------------------------- timeline
def series(samples: list[dict], start: float, bucket_s: int = BUCKET_S) -> list[dict]:
    """One point per bucket that has samples: {t, pressure (share of memory in use, 0-1, mean), level
    (worst pressure level: normal/warn/critical), swap_gb (highest)}."""
    buckets: dict[int, list[dict]] = {}
    for s in samples:
        if s["t"] >= start:
            buckets.setdefault(int((s["t"] - start) // bucket_s), []).append(s)
    out = []
    for i in sorted(buckets):
        rows = buckets[i]
        used = [1 - float(r["free_pct"]) / 100 for r in rows if isinstance(r.get("free_pct"), (int, float))]
        lvl = max((int(r.get("pressure") or 0) for r in rows), default=0)
        swaps = [float(r["swap_gb"]) for r in rows if isinstance(r.get("swap_gb"), (int, float))]
        out.append({"t": start + i * bucket_s, "pressure": round(sum(used) / len(used), 3) if used else None,
                    "level": LEVEL_NAMES.get(lvl, "unknown"), "swap_gb": round(max(swaps), 2) if swaps else None})
    return out


def away_intervals(events: list[dict], start: float, now: float, state: dict | None = None) -> list[dict]:
    """[{start, end, ongoing}] from away-start / away-end events (clamped to `start`)."""
    out: list[dict] = []
    opened: float | None = None
    since = (state or {}).get("since")
    if since and since < start:
        opened = start  # away since before the day began
    for e in events:
        if e.get("event") == "away-start":
            if opened is None:
                opened = max(start, e["t"])
        elif e.get("event") == "away-end":
            begin = opened if opened is not None else start
            if e["t"] > begin:
                out.append({"start": begin, "end": e["t"], "ongoing": False})
            opened = None
    if opened is not None:
        out.append({"start": opened, "end": now, "ongoing": True})
    return out


# ---------------------------------------------------------------- incidents
def slow_patches(samples: list[dict], start: float) -> list[tuple[float, float]]:
    """(start, end) of the times pressure was critical or swap grew >= 2 GB within 10 minutes, merged."""
    flagged: list[float] = []
    window: list[tuple[float, float]] = []
    for s in samples:
        t = s["t"]
        swap = s.get("swap_gb")
        hot = int(s.get("pressure") or 0) >= 4
        if isinstance(swap, (int, float)):
            window = [(wt, ws) for wt, ws in window if t - wt <= SWAP_WINDOW_S]
            if window and swap - min(ws for _, ws in window) >= SWAP_JUMP_GB:
                hot = True
            window.append((t, float(swap)))
        if hot and t >= start:
            flagged.append(t)
    out: list[list[float]] = []
    for t in flagged:
        if out and t - out[-1][1] <= MERGE_GAP_S:
            out[-1][1] = t
        else:
            out.append([t, t])
    return [(a, b) for a, b in out]


# What a rule's label prefix ("rust: ...") means when the command itself is not recognised.
RULE_NAMES = {"rust": "Rust build", "build": "build", "js": "JS task", "tests": "test run", "python-gen": "Python job",
              "blender-cli": "Blender render", "blender-mcp": "Blender render", "loadtest": "load-test task"}


def _task_name(label: str | None) -> str:
    """A short readable name for a lease label or a paused command; never a cut-off fragment."""
    from .ui.model import _TASKS, task_name
    text = (label or "").strip()
    m = re.match(r"^([\w-]+):\s", text)
    if m and m.group(1) == "loadtest":
        return RULE_NAMES["loadtest"]
    for pat, name in _TASKS:
        if re.search(pat, text):
            return name
    if m and m.group(1) in RULE_NAMES:
        return RULE_NAMES[m.group(1)]
    name = task_name(text)
    if len(name) >= 4 and re.fullmatch(r"[\w .+-]+", name):
        return name
    return "Python job" if re.search(r"(?i)python", text) else "heavy process"


def _project_of_label(label: str) -> str:
    from .harnesses.common import project_of
    m = re.search(r"\bcd\s+(['\"]?)([^'\"\s;&|]+)\1", label or "")
    return (project_of(m.group(2)) or "") if m else ""


@dataclass
class Lease:
    id: str
    name: str
    project: str
    start: float
    end: float | None
    waited: float
    priority: str
    label: str = ""


def leases(events: list[dict], sessions: list[dict] | None = None) -> list[Lease]:
    by_id = {str(s.get("id")): s for s in sessions or []}
    out: dict[str, Lease] = {}
    for e in events:
        ev = e.get("event")
        if ev == "grant":
            key = str(e.get("session") or "")
            s = by_id.get(key.split(":", 1)[-1]) if key else None
            out[str(e.get("lease"))] = Lease(str(e.get("lease")), _task_name(e.get("label")),
                                             e.get("project") or (s or {}).get("project") or _project_of_label(str(e.get("label") or "")),
                                             e["t"], None,
                                             float(e.get("waited") or 0), str(e.get("priority") or "normal"),
                                             str(e.get("label") or ""))
        elif ev == "release" and str(e.get("lease")) in out and out[str(e.get("lease"))].end is None:
            out[str(e.get("lease"))].end = e["t"]
    return sorted(out.values(), key=lambda l: l.start)


def _phrase_tasks(running: list[Lease]) -> str:
    groups: dict[tuple[str, str], int] = {}
    for l in running:
        groups[(l.name, l.project)] = groups.get((l.name, l.project), 0) + 1
    items = list(groups.items())
    shown = items if len(items) <= 3 else items[:2]
    parts = []
    for (name, project), n in shown:
        what = _one(name) if n == 1 else f"{_count(n)} {_plural(name)}"
        parts.append(what + (f" in {project}" if project else ""))
    if len(items) > len(shown):
        rest = sum(n for _, n in items[len(shown):])
        parts.append(f"{_count(rest)} other task{'s' if rest != 1 else ''}")
    return _cap(_join(parts))


def _cause(running: list[Lease], paused_names: list[str]) -> str:
    if running:
        text = _phrase_tasks(running)
        if len(running) >= 2:
            spread = max(l.start for l in running) - min(l.start for l in running)
            return text + (" started together." if spread <= 600 else " were running at once.")
        return text + " was running."
    if paused_names:
        names = list(dict.fromkeys(paused_names))
        return _cap(_join([_one(n) for n in names[:2]])) + (" was" if len(names) == 1 else " were") + " running."
    return "Something outside your agents filled the memory."


def _did(events: list[dict], a: float, b: float, running: list[Lease], now: float) -> str:
    pauses: list[str] = []
    dry = False
    for i, e in enumerate(events):
        if e.get("event") != "watchdog-pause" or not (a - 60 <= e["t"] <= b + 60):
            continue
        name = _task_name(e.get("command"))
        if e.get("mode") == "dry-run":
            dry = True
            pauses.append(f"the {name}")
            continue
        end = next((x for x in events[i + 1:] if x.get("pid") == e.get("pid")
                    and x.get("event") in ("watchdog-resume", "watchdog-kill", "user-resume")), None)
        if end is None:
            pauses.append(f"the {name} (still paused)" if now - e["t"] < 3600 else f"the {name}")
        elif end.get("event") == "watchdog-kill":
            pauses.append(f"the {name} and then stopped it")
        else:
            pauses.append(f"the {name} for {_dur(end['t'] - e['t'])}")
    held = [l for l in running if l.waited >= 30]
    parts = []
    if pauses:
        shown = pauses[:2] + ([f"{_count(len(pauses) - 2)} more"] if len(pauses) > 2 else [])
        verb = "would have paused" if dry else "paused"
        parts.append(f"{verb} {_join(shown)}")
    if held:
        parts.append(f"held back {_count(len(held))} task{'s' if len(held) != 1 else ''} until there was room")
    if parts:
        tail = " (it only watches; turn on pausing in Settings)" if dry else ""
        return "The balancer " + _join(parts) + tail + "."
    if running:
        return "The balancer let them finish." if len(running) > 1 else "The balancer let it finish."
    return "No agent work was running, so the balancer left it alone."


def incidents(samples: list[dict], events: list[dict], away: list[dict], start: float, now: float,
              sessions: list[dict] | None = None) -> list[dict]:
    ls = leases(events, sessions)
    out: list[dict] = []
    for a, b in slow_patches(samples, start):
        running = [l for l in ls if l.start <= b + 60 and (l.end is None or l.end >= a - 60)]
        paused = [_task_name(e.get("command")) for e in events
                  if e.get("event") == "watchdog-pause" and a - 60 <= e["t"] <= b + 60]
        out.append({"kind": "slow", "t": _hm(a), "start": a, "end": b,
                    "title": _cause(running, paused), "did": _did(events, a, b, running, now)})
    for iv in away:
        ran = [l for l in ls if iv["start"] <= l.start <= iv["end"]]
        if not ran:
            continue
        names = _cap(_join(list(dict.fromkeys(l.name for l in ran))[:3]))
        busy = [l for l in ran if l.end is None]
        if busy:
            did = f"{names} ran; {_count(len(busy))} still running."
        else:
            did = f"{names} ran and finished by {_hm(max(l.end or 0 for l in ran))}."
        out.append({"kind": "away", "t": _hm(iv["start"]), "start": iv["start"], "end": iv["end"],
                    "title": "You stepped away.", "did": did})
    out.sort(key=lambda x: x["start"])
    for i, x in enumerate(out, 1):
        x["n"] = i
    return [{"n": x["n"], **{k: v for k, v in x.items() if k != "n"}} for x in out]


# ---------------------------------------------------------------- headline
def _swap_trend(samples: list[dict], now: float, swap_now: float) -> tuple[str, float | None]:
    recent = [float(s["swap_gb"]) for s in samples
              if now - s["t"] <= SWAP_WINDOW_S and isinstance(s.get("swap_gb"), (int, float))]
    if not recent:
        return "steady", None
    delta = round(swap_now - recent[0], 2)
    if delta >= 0.25:
        return f"growing (+{delta:.1f} GB in 10 min)", delta
    if delta <= -0.25:
        return "shrinking", delta
    return "steady", delta


def headline(slow: list[dict], level: str) -> str:
    lead = {"critical": "Your Mac is short of memory right now.", "warn": "Memory is getting tight."}.get(level, "All calm.")
    if not slow:
        return f"{lead} No slow patches today."
    if len(slow) == 1:
        return f"{lead} One slow patch today, at {slow[0]['t']}."
    return f"{lead} {_cap(_count(len(slow)))} slow patches today, the last at {slow[-1]['t']}."


def status(samples: list[dict], now: float, snap: metrics.Snapshot | None = None) -> dict:
    snap = snap or metrics.snapshot()
    level = LEVEL_NAMES.get(snap.pressure, "unknown")
    trend, delta = _swap_trend(samples, now, snap.swap_gb)
    word = {"normal": "normal", "warn": "elevated", "critical": "critical"}.get(level, "unknown")
    line = (f"Memory pressure {word} · swap {snap.swap_gb:.1f} GB, {trend} · "
            f"{snap.disk_free_gb:.0f} GB free")
    return {"pressure": level, "free_pct": snap.free_pct, "swap_gb": round(snap.swap_gb, 2), "swap_trend": trend,
            "swap_delta_gb": delta, "disk_free_gb": round(snap.disk_free_gb, 1), "line": line}


# ---------------------------------------------------------------- footer
def counts(events: list[dict], cfg: dict) -> dict:
    grants = [e for e in events if e.get("event") == "grant" and not str(e.get("label") or "").startswith("loadtest:")]
    waited = [float(e.get("waited") or 0) for e in grants if float(e.get("waited") or 0) >= WAITED_S]
    cap = (cfg.get("capacity") or {}).get("cpu_heavy")
    try:
        cap = int(float(cap)) if cap is not None else None
    except (TypeError, ValueError):
        cap = None
    return {"tasks": len(grants), "waited": len(waited),
            "mean_wait_s": round(sum(waited) / len(waited), 1) if waited else 0.0,
            "paused": sum(1 for e in events if e.get("event") == "watchdog-pause" and e.get("mode") != "dry-run"),
            "capacity": cap}


def footer(c: dict) -> str:
    if not c["tasks"]:
        text = "No heavy agent work today yet."
    else:
        text = f"Today the balancer ran {c['tasks']} heavy task{'s' if c['tasks'] != 1 else ''}"
        if c["waited"]:
            each = " each" if c["waited"] > 1 else ""
            text += f"; {c['waited']} waited about {_wait(c['mean_wait_s'])}{each}."
        else:
            text += "; none had to wait."
    if c.get("capacity"):
        text += f" Your Mac handles {c['capacity']} at once without slowing down."
    return text


# ---------------------------------------------------------------- leftovers
def _env_of(pid: int) -> dict | None:
    try:
        import psutil  # type: ignore
        return dict(psutil.Process(pid).environ())
    except Exception:  # noqa: BLE001 - not ours to read, gone, or no psutil
        return None


def _ports_of(pid: int) -> list[int]:
    try:
        import psutil  # type: ignore
        p = psutil.Process(pid)
        conns = p.net_connections(kind="inet") if hasattr(p, "net_connections") else p.connections(kind="inet")
        return sorted({c.laddr.port for c in conns if c.status == psutil.CONN_LISTEN and c.laddr})
    except Exception:  # noqa: BLE001
        return []


def _kind(command: str) -> str | None:
    for kind, rx in KINDS:
        if rx.search(command or ""):
            return kind
    return None


def _orphan(p: metrics.Proc, procs: dict) -> bool:
    if p.ppid <= 1:
        return True
    parent = procs.get(p.ppid)
    return parent is None or bool(ADOPTERS.search(parent.command or ""))


def _inside(path: str | None, root: str | None) -> bool:
    if not path or not root:
        return False
    a, r = path.rstrip("/\\"), root.rstrip("/\\")
    if a == r:
        return True
    return r != str(Path.home()).rstrip("/") and a.startswith(r + os.sep)


@dataclass
class Leftover:
    pid: int
    kind: str
    command: str
    mem_mb: float
    started: float
    tree: list[int] = field(default_factory=list)
    harness: str = ""
    project: str = ""
    ended: float | None = None   # when its session ended, if known
    ports: list[int] = field(default_factory=list)


def find_leftovers(cfg: dict, sessions: list[dict], procs: dict | None = None, *,
                   cwd_fn: Callable[[int], str | None] | None = None, env_fn: Callable[[int], dict | None] | None = None,
                   mem_fn: Callable | None = None, ports_fn: Callable[[int], list[int]] | None = None,
                   now: float | None = None) -> list[Leftover]:
    """Processes an agent started and left behind (see the module docstring for the rules)."""
    from .harnesses.common import project_of
    from .harnesses.live import _mem, cwd_of
    procs = procs if procs is not None else metrics.process_table()
    cwd_fn, env_fn, mem_fn, ports_fn = cwd_fn or cwd_of, env_fn or _env_of, mem_fn or _mem, ports_fn or _ports_of
    now = now or time.time()
    wd = cfg.get("watchdog") or {}
    agent_rx = [re.compile(p) for p in wd.get("agent_process", [])]
    live = [s for s in sessions if s.get("live")]
    ended = [s for s in sessions if not s.get("live") and s.get("cwd")]
    protected = {int(x) for s in live for x in s.get("pids") or []}
    protected |= {os.getpid(), *metrics.ancestors(procs, os.getpid())}
    out: list[Leftover] = []
    for p in procs.values():
        if p.pid in protected or not _orphan(p, procs) or any(r.search(p.command or "") for r in agent_rx):
            continue
        tree = [p.pid] + metrics.descendants(procs, p.pid)
        if protected & set(tree) or any(any(r.search(procs[c].command or "") for r in agent_rx)
                                        for c in tree[1:] if c in procs):
            continue
        kind = _kind(p.command) or next((k for k in (_kind(procs[c].command) for c in tree[1:] if c in procs) if k), None)
        if not kind:
            continue
        started = now - (p.age_s or 0)
        try:
            cwd = cwd_fn(p.pid)
        except Exception:  # noqa: BLE001
            cwd = None
        # Born while a live session was working in this folder: it may be that session's; leave it.
        if any(_inside(cwd, s.get("cwd")) and started >= (s.get("started") or 0) - 60 for s in live):
            continue
        env = env_fn(p.pid) or {}
        marks = [AGENT_ENV[k] for k in AGENT_ENV if env.get(k)]
        owner = None
        for s in sorted(ended, key=lambda s: -(s.get("last_active") or 0)):
            if (_inside(cwd, s.get("cwd")) and (s.get("started") or 0) - 60 <= started
                    <= (s.get("last_active") or now) + 60):
                owner = s
                break
        if not marks and owner is None:
            continue
        mem = 0.0
        for c in tree:
            if c in procs:
                try:
                    mem += float(mem_fn(procs[c]) or 0)
                except Exception:  # noqa: BLE001
                    pass
        out.append(Leftover(pid=p.pid, kind=kind, command=p.command, mem_mb=round(mem, 1), started=started, tree=tree,
                            harness=(owner or {}).get("harness") or next((m for m in marks if m), ""),
                            project=(owner or {}).get("project") or project_of(cwd) or "",
                            ended=(owner or {}).get("last_active"),
                            ports=ports_fn(p.pid) if kind == "dev-server" else []))
    return sorted(out, key=lambda x: -x.mem_mb)


def group_leftovers(found: list[Leftover], now: float | None = None) -> list[dict]:
    from .ui.model import what
    now = now or time.time()
    out = []
    for kind, _ in KINDS:
        items = [x for x in found if x.kind == kind]
        if not items:
            continue
        one, many = KIND_NAMES[kind]
        projects = {x.project for x in items if x.project}
        where = f" in {next(iter(projects))}" if len(projects) == 1 else ""
        if len(items) == 1:
            ports = items[0].ports
            title = one + (f" on :{ports[0]}" if ports else "") + where
        else:
            title = f"{_cap(_count(len(items)))} {many}{where}"
        ends = [x.ended for x in items if x.ended]
        if ends:
            ago = _ago(now - max(ends))
            detail = f"Its session ended {ago}" if len(items) == 1 else f"Their sessions ended {ago} or earlier"
        else:
            detail = "Its agent is gone" if len(items) == 1 else "Their agents are gone"
        harnesses = list(dict.fromkeys(x.harness for x in items if x.harness))
        out.append({"id": kind, "kind": kind, "title": title, "detail": detail,
                    "mem_mb": round(sum(x.mem_mb for x in items)), "pids": [x.pid for x in items],
                    "harness": harnesses[0] if len(harnesses) == 1 else ("" if not harnesses else "several"),
                    "processes": [{"pid": x.pid, "what": what(x.command), "mem_mb": round(x.mem_mb),
                                   "project": x.project, "ports": x.ports, "age_s": round(now - x.started)}
                                  for x in items]})
    return out


def leftovers(cfg: dict, sessions: list[dict], **kw) -> dict:
    items = group_leftovers(find_leftovers(cfg, sessions, **kw), kw.get("now"))
    total = sum(i["mem_mb"] for i in items)
    return {"items": items, "total_mb": round(total), "total_gb": round(total / 1024, 1)}


def _live_sessions(cfg: dict) -> list[dict]:
    from . import harnesses
    return [s.to_dict() for s in harnesses.sessions(cfg, since_s=2 * 86400)]


def close_leftovers(cfg: dict, ids: list | str | None = None, pids: list | None = None, *,
                    sessions: list[dict] | None = None, grace: float = 5.0, **detect) -> dict:
    """SIGTERM the leftovers the user chose (all when `ids` is empty), SIGKILL whatever is left after
    `grace` seconds. They are detected again first: only processes that still are leftovers are signalled."""
    from . import procctl
    from .slots import Queue
    if isinstance(ids, str):
        ids = [i for i in ids.split(",") if i]
    want = set(ids or [])
    only = {int(p) for p in pids or []}
    sessions = sessions if sessions is not None else _live_sessions(cfg)
    procs = detect.pop("procs", None)
    procs = procs if procs is not None else metrics.process_table()
    found = [x for x in find_leftovers(cfg, sessions, procs, **detect)
             if (not want or x.kind in want) and (not only or x.pid in only)]
    if not found:
        return {"ok": True, "message": "Nothing to close", "closed": [], "killed": []}
    targets: list[int] = []
    for x in found:  # children first, so a parent cannot respawn them
        for pid in reversed(x.tree):
            if pid not in targets:
                targets.append(pid)
    killed = procctl.terminate(targets, grace=grace)
    mb = sum(x.mem_mb for x in found)
    try:
        Queue(cfg).log("close-leftovers", pids=[x.pid for x in found], kinds=sorted({x.kind for x in found}),
                       mem_mb=round(mb), killed=killed)
    except Exception:  # noqa: BLE001 - logging must not hide the result
        pass
    n = len(found)
    freed = f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb:.0f} MB"
    return {"ok": True, "message": f"Closed {n} leftover{'s' if n != 1 else ''}, about {freed} freed",
            "closed": [x.pid for x in found], "killed": killed}


# ---------------------------------------------------------------- summary
def summary(cfg: dict, sessions: list[dict] | None = None, *, home: Path | None = None, now: float | None = None,
            snap: metrics.Snapshot | None = None, leftover_kw: dict | None = None) -> dict:
    home = home or cfgmod.home()
    now = now or time.time()
    midnight = day_start(now)
    samples = read_samples(home, midnight - SWAP_WINDOW_S)
    events = read_events(home, midnight - 86400)  # leases granted yesterday may still be running
    today_events = [e for e in events if e["t"] >= midnight]
    first = next((s["t"] for s in samples if s["t"] >= midnight), None)
    frm = midnight + DAY_FROM_HOUR * 3600
    if first is not None and first < frm:
        frm = midnight + int((first - midnight) // 3600) * 3600
    frm = min(frm, now)
    try:
        from . import priorities
        away_state = priorities.load_state().get("away") or {}
    except Exception:  # noqa: BLE001
        away_state = {}
    away = away_intervals(today_events, midnight, now, away_state)
    if not away and away_state.get("last_start") and away_state.get("last_end") \
            and away_state["last_end"] >= midnight and not any(e.get("event", "").startswith("away-") for e in today_events):
        away = [{"start": max(midnight, away_state["last_start"]), "end": away_state["last_end"], "ongoing": False}]
    inc = incidents(samples, events, away, midnight, now, sessions)
    st = status(samples, now, snap)
    c = counts(today_events, cfg)
    try:
        left = leftovers(cfg, sessions if sessions is not None else _live_sessions(cfg), **(leftover_kw or {}))
    except Exception:  # noqa: BLE001 - process probing must never break the view
        left = {"items": [], "total_mb": 0, "total_gb": 0.0}
    return {"generated": now, "day_start": midnight, "from": frm, "to": now, "bucket_s": BUCKET_S,
            "series": series([s for s in samples if s["t"] >= midnight], frm), "away": away, "incidents": inc,
            "headline": headline([i for i in inc if i["kind"] == "slow"], st["pressure"]),
            "status_line": st["line"], "status": st, "leftovers": left, "footer": footer(c), "counts": c}


# ---------------------------------------------------------------- CLI
def cmd_today(args, cfg) -> int:
    s = summary(cfg)
    if args.json:
        print(json.dumps(s, indent=1))
        return 0
    print(s["headline"])
    print(s["status_line"])
    for i in s["incidents"]:
        print(f"  {i['n']}. {i['t']}  {i['title']} {i['did']}")
    if s["leftovers"]["items"]:
        print(f"Worth closing ({s['leftovers']['total_gb']} GB):")
        for it in s["leftovers"]["items"]:
            print(f"  {it['title']} — {it['detail']}, {it['mem_mb']} MB (pids {', '.join(map(str, it['pids']))})")
    print(s["footer"])
    return 0


def register(sub) -> None:
    p = sub.add_parser("today", help="how today went: slow patches, away runs, leftovers worth closing")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_today)
