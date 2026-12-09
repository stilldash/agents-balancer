"""Learned demands: the real peak memory of each heavy command, used in place of the rule's fixed `mem_gb`.

While a lease is held, the queue's GC samples the combined RSS of the processes the call started (see
`Queue._sample_peaks`). When the lease ends normally the peak is stored here, keyed by rule + working
directory + executable and script name (volatile arguments dropped). Once a key has MIN_SAMPLES runs, its
demand is the largest of the last RECENT peaks x MARGIN, clamped to [FLOOR_GB, rule mem_gb x CEIL_FACTOR].
Runs the watchdog paused or killed, and leases that expired or lost their owner, are never learned.

Store: <home>/demands.json, written only under the queue's state lock.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

MIN_SAMPLES = 2
MARGIN = 1.25
FLOOR_GB = 0.25
CEIL_FACTOR = 2.0
RECENT = 5          # the estimate looks at this many latest peaks, so old peaks age out
MAX_KEYS = 500      # least recently used keys are dropped past this

_SCRIPT_EXT = re.compile(r"\.(py|blend|js|mjs|cjs|ts|sh|rb|lua|pl|ipynb)$", re.I)
_WORD = re.compile(r"^[A-Za-z][\w:.-]*$")
_ENV = re.compile(r"^[A-Za-z_]\w*=")
_SEP = re.compile(r"&&|\|\||[;|\n]")


def enabled(cfg: dict) -> bool:
    return bool(cfg.get("general", {}).get("learn_demands", True))


def _base(tok: str) -> str:
    b = re.split(r"[/\\]", tok.rstrip("/\\"))[-1]
    return re.sub(r"\.(exe|cmd|bat)$", "", b, flags=re.I)


def command_key(rule: dict, command: str = "", tool: str = "") -> str:
    """Executable and script name of the part of `command` the rule matched, e.g. "blender scene.blend render.py",
    "cargo build", "python3 gen_terrain.py". Output paths, numbers and flags are dropped."""
    command = command or ""
    seg = command
    rx = rule.get("command")
    m = re.search(rx, command) if rx else None
    if m:  # the shell segment (between ;, &&, ||, |) that holds the match
        starts = [0] + [s.end() for s in _SEP.finditer(command) if s.end() <= m.start()]
        ends = [s.start() for s in _SEP.finditer(command) if s.start() >= m.end()]
        seg = command[max(starts):(min(ends) if ends else len(command))]
    try:
        toks = shlex.split(seg, posix=os.name != "nt")
    except ValueError:
        toks = seg.split()
    toks = [t for t in toks if t]
    while toks and (_ENV.match(toks[0]) or _base(toks[0]) in ("env", "exec", "time", "nice", "sudo", "command",
                                                                "uv", "poetry", "pipenv") or toks[0] == "run"):
        toks.pop(0)
    if not toks:
        return tool or rule.get("name", "")
    exe, rest = _base(toks[0]), toks[1:]
    parts = [exe]
    scripts = []
    i = 0
    while i < len(rest):
        t = rest[i]
        if t == "--":
            break
        if t == "-m" and i + 1 < len(rest):  # python -m module
            scripts.append(rest[i + 1])
            break
        if _SCRIPT_EXT.search(t) and not t.startswith("-"):
            scripts.append(_base(t))
            if len(scripts) == 2:
                break
        i += 1
    if scripts:
        parts += scripts
    else:  # a subcommand: `cargo build`, `npm run build`, `make` (first one or two bare words)
        for t in rest:
            if t.startswith("-") or not _WORD.match(t):
                break
            parts.append(t)
            if len(parts) == 3 or t not in ("run", "exec", "x"):
                break
    return " ".join(parts)


def key_for(rule: dict, command: str = "", cwd: str = "", tool: str = "") -> str:
    return f"{rule.get('name', '')}|{(cwd or '').rstrip('/' + chr(92))}|{command_key(rule, command, tool)}"


class Profiles:
    def __init__(self, home: Path):
        self.path = Path(home) / "demands.json"

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def record(self, key: str, peak_gb: float, rule_mem: float = 0.0) -> dict:
        """Add one observed peak. Callers hold the queue's state lock."""
        d = self.load()
        p = d.get(key) or {"n": 0, "recent": []}
        p["n"] = int(p.get("n", 0)) + 1
        p["recent"] = (list(p.get("recent") or []) + [round(float(peak_gb), 3)])[-RECENT:]
        p["last"] = round(time.time())
        p["rule_mem"] = rule_mem
        d[key] = p
        if len(d) > MAX_KEYS:
            for k in sorted(d, key=lambda k: d[k].get("last", 0))[:len(d) - MAX_KEYS]:
                del d[k]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
        return p


def estimate(profile: dict | None) -> float | None:
    """Peak GB to plan for, or None below MIN_SAMPLES runs."""
    if not profile or int(profile.get("n", 0)) < MIN_SAMPLES or not profile.get("recent"):
        return None
    return max(profile["recent"])


def learned_mem(profile: dict | None, rule_mem: float) -> float | None:
    est = estimate(profile)
    if est is None:
        return None
    ceil = max(FLOOR_GB, rule_mem * CEIL_FACTOR) if rule_mem > 0 else float("inf")
    return round(min(max(est * MARGIN, FLOOR_GB), ceil), 2)


def demand_for(cfg: dict, home: Path, rule: dict, command: str = "", cwd: str = "",
               tool: str = "") -> tuple[dict, dict | None]:
    """The rule's demand with mem_gb replaced by the learned one when there is enough history.
    Returns (demand, learn): `learn` goes on the lease so its peak can be recorded (None when off)."""
    demand = dict(rule.get("demand") or {})
    if not enabled(cfg):
        return demand, None
    rule_mem = float(demand.get("mem_gb", 0) or 0)
    key = key_for(rule, command, cwd, tool)
    learn = {"key": key, "rule_mem": rule_mem}
    mem = learned_mem(Profiles(home).load().get(key), rule_mem)
    if mem is not None and "mem_gb" in demand:
        demand["mem_gb"] = mem
        learn["learned"] = True
    return demand, learn


def _gb(x: float) -> str:
    return f"{x:.1f}" if x >= 1 else f"{x:.2f}"


def describe(key: str, p: dict) -> str:
    """One line for `status`: "python-gen  python3 gen.py  (~/proj)  learned 1.4 GB from 5 runs (rule default 3 GB)"."""
    rule, cwd, cmd = (key.split("|", 2) + ["", ""])[:3]
    home = str(Path.home())
    if cwd.startswith(home):
        cwd = "~" + cwd[len(home):]
    rule_mem = float(p.get("rule_mem") or 0)
    est = estimate(p)
    n = int(p.get("n", 0))
    where = f"  ({cwd})" if cwd else ""
    default = f" (rule default {rule_mem:g} GB)" if rule_mem else ""
    if est is None:
        return f"{rule}  {cmd}{where}  learning: {n} run{'s' if n != 1 else ''} so far{default}"
    mem = learned_mem(p, rule_mem)
    return (f"{rule}  {cmd}{where}  learned {_gb(est)} GB from {n} runs{default}"
            f" -> demand {mem:g} GB")
