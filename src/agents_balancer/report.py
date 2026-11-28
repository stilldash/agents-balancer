"""Morning report: what happened on the machine since the night window started.

Sources: <home>/events.log (queue and watchdog events), <home>/samples.log (machine samples the
watchdog writes once per tick), and the harness scan for tokens/limits. Nothing leaves the machine.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from . import config as cfgmod
from . import priorities


def parse_since(text: str | None, cfg: dict) -> float:
    """'12h', '90m', '2d', an ISO date/time, or None (= start of the last night window)."""
    if not text:
        return priorities.last_night_start(cfg)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhd])", text.strip())
    if m:
        return time.time() - float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    return datetime.fromisoformat(text).timestamp()


def _read_jsonl(path: Path, since: float) -> list[dict]:
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if e.get("t", 0) >= since:
                    out.append(e)
    except FileNotFoundError:
        pass
    return out


def _rule(label: str | None) -> str:
    return (label or "?").split(":", 1)[0].strip() or "?"


def summary(cfg: dict, since: float | None = None, home: Path | None = None, with_harnesses: bool = True) -> dict:
    home = home or cfgmod.home()
    since = parse_since(None, cfg) if since is None else since
    events = _read_jsonl(home / "events.log", since)
    samples = _read_jsonl(home / "samples.log", since)

    grants = [e for e in events if e["event"] == "grant"]
    waits = sorted((e.get("waited", 0) for e in grants), reverse=True)
    longest = max(grants, key=lambda e: e.get("waited", 0), default=None)
    by_rule = Counter(_rule(e.get("label")) for e in grants)
    by_prio = Counter(e.get("priority", "normal") for e in grants)
    sessions: dict[str, dict] = defaultdict(lambda: {"tasks": 0, "waited_s": 0.0})
    for e in grants:
        s = sessions[e.get("session") or "(none)"]
        s["tasks"] += 1
        s["waited_s"] = round(s["waited_s"] + e.get("waited", 0), 1)
    releases = Counter(e.get("reason") for e in events if e["event"] == "release")
    wd = Counter(e["event"].removeprefix("watchdog-") for e in events if e["event"].startswith("watchdog-"))
    kills = [{"t": e["t"], "command": (e.get("command") or "")[:120], "why": e.get("why"), "mode": e.get("mode")}
             for e in events if e["event"] == "watchdog-kill"]
    granted = {e.get("lease") for e in grants}
    never = [e for e in events if e["event"] == "enqueue" and e.get("waiter") not in granted]

    out: dict = {
        "since": since, "until": time.time(),
        "tasks": {"granted": len(grants), "by_rule": dict(by_rule), "by_priority": dict(by_prio),
                  "not_granted": len(never)},
        "waits": {"total_s": round(sum(waits), 1), "max_s": waits[0] if waits else 0,
                  "median_s": waits[len(waits) // 2] if waits else 0,
                  "longest": {"label": longest.get("label"), "waited_s": longest.get("waited")} if longest else None},
        "sessions": dict(sorted(sessions.items(), key=lambda kv: -kv[1]["tasks"])),
        "releases": dict(releases),
        "watchdog": {"pause": wd.get("pause", 0), "resume": wd.get("resume", 0), "kill": wd.get("kill", 0),
                     "trigger": wd.get("trigger", 0), "kills": kills},
    }
    if samples:
        dt = [b["t"] - a["t"] for a, b in zip(samples, samples[1:])]
        step = sorted(dt)[len(dt) // 2] if dt else 10
        out["machine"] = {
            "samples": len(samples),
            "min_free_pct": min(s.get("free_pct", 100) for s in samples),
            "max_swap_gb": max(s.get("swap_gb", 0) for s in samples),
            "critical_min": round(sum(step for s in samples if s.get("pressure", 0) >= 4) / 60, 1),
            "warn_min": round(sum(step for s in samples if s.get("pressure", 0) == 2) / 60, 1),
            "max_thermal": max(s.get("thermal", -1) for s in samples),
        }
    if with_harnesses:
        try:
            from . import harnesses
            out["tokens"] = harnesses.usage(cfg, since_s=time.time() - since)
            out["limits"] = [lim.to_dict() for lim in harnesses.limits(cfg)]
        except Exception as exc:  # the report must render even if a harness parser breaks
            out["tokens_error"] = str(exc)
    return out


def _fmt_s(s: float) -> str:
    s = int(s)
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else (f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s")


def render(r: dict) -> str:
    t0 = datetime.fromtimestamp(r["since"]).strftime("%a %H:%M")
    t1 = datetime.fromtimestamp(r["until"]).strftime("%a %H:%M")
    lines = [f"# agents-balancer report {t0} → {t1}", ""]
    tk, w, wd = r["tasks"], r["waits"], r["watchdog"]
    lines.append(f"- **{tk['granted']} heavy tasks** ran"
                 + (f" ({', '.join(f'{k} {v}' for k, v in sorted(tk['by_rule'].items(), key=lambda kv: -kv[1]))})"
                    if tk["by_rule"] else "")
                 + (f"; {tk['not_granted']} never got a slot" if tk["not_granted"] else ""))
    if tk["granted"]:
        lw = w["longest"] or {}
        lines.append(f"- queue waits: total {_fmt_s(w['total_s'])}, median {_fmt_s(w['median_s'])}, "
                     f"longest {_fmt_s(w['max_s'])} ({(lw.get('label') or '')[:60]})")
    if tk["by_priority"]:
        lines.append("- by priority: " + ", ".join(f"{k} {v}" for k, v in tk["by_priority"].items()))
    lines.append(f"- watchdog: {wd['pause']} pauses, {wd['resume']} resumes, {wd['kill']} kills")
    for k in wd["kills"]:
        lines.append(f"  - killed at {datetime.fromtimestamp(k['t']).strftime('%H:%M')}: {k['command']} ({k['why']})")
    lost = {k: v for k, v in r["releases"].items() if k in ("owner-dead", "expired")}
    if lost:
        lines.append("- leases cleaned up: " + ", ".join(f"{k} {v}" for k, v in lost.items()))
    m = r.get("machine")
    if m:
        lines.append(f"- machine: lowest available memory {m['min_free_pct']}%, max swap {m['max_swap_gb']:.1f} GB, "
                     f"{m['warn_min']} min warn / {m['critical_min']} min critical pressure")
    if r["sessions"]:
        lines += ["", "| session | tasks | waited |", "|---|---|---|"]
        for s, v in list(r["sessions"].items())[:10]:
            lines.append(f"| {s[:40]} | {v['tasks']} | {_fmt_s(v['waited_s'])} |")
    tokens = r.get("tokens") or {}
    per = tokens.get("by_harness") if isinstance(tokens, dict) else None
    if per:
        lines += ["", "Tokens: " + ", ".join(f"{h} {v.get('total', 0):,}" if isinstance(v, dict) else f"{h} {v}"
                                             for h, v in per.items())]
    lim = r.get("limits") or []
    if lim:
        lines.append("Limits now: " + ", ".join(
            f"{x['harness']} {x['name']} {x['used_pct']:.0f}%" for x in lim if x.get("used_pct") is not None))
    return "\n".join(lines) + "\n"


def save(cfg: dict, r: dict, home: Path | None = None) -> Path:
    d = (home or cfgmod.home()) / "reports"
    d.mkdir(parents=True, exist_ok=True)
    p = d / (datetime.fromtimestamp(r["until"]).strftime("%Y-%m-%d") + ".md")
    p.write_text(render(r), encoding="utf-8")
    return p


def _cmd(args, cfg) -> int:
    r = summary(cfg, parse_since(args.since, cfg))
    if args.json:
        print(json.dumps(r, indent=1, default=str))
    else:
        print(render(r), end="")
    if args.save:
        print(f"saved {save(cfg, r)}")
    return 0


def register(sub) -> None:
    p = sub.add_parser("report", help="morning report: tasks, waits, pauses, kills, tokens since the night began")
    p.add_argument("--since", help="12h | 90m | 2d | ISO time (default: start of the last night window)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--save", action="store_true", help="also write <state>/reports/<date>.md")
    p.set_defaults(func=_cmd)
