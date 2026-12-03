"""CLI commands: harnesses, sessions, usage, limits, statusline.

Kept import-light: `statusline` runs on every Claude Code status refresh.
"""
from __future__ import annotations

import json
import re
import sys
import time


def parse_duration(s: str) -> float:
    """'2d', '12h', '30m', '1w', '90s' or plain seconds -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*", str(s))
    if not m:
        raise ValueError(f"bad duration: {s!r} (use e.g. 30m, 12h, 2d, 1w)")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[m.group(2)]


def _duration(s: str) -> float:
    import argparse
    try:
        return parse_duration(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "-"
    d = max(0, (now or time.time()) - ts)
    if d < 90:
        return f"{int(d)}s ago"
    if d < 5400:
        return f"{int(d // 60)}m ago"
    if d < 2 * 86400:
        return f"{d / 3600:.0f}h ago"
    return f"{d / 86400:.0f}d ago"


def until(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "-"
    d = max(0, ts - (now or time.time()))
    if d < 5400:
        return f"in {int(d // 60)}m"
    if d < 2 * 86400:
        return f"in {d / 3600:.1f}h"
    return f"in {d / 86400:.1f}d"


def human(n: float) -> str:
    n = float(n or 0)
    for unit, div in (("G", 1e9), ("M", 1e6), ("k", 1e3)):
        if abs(n) >= div:
            return f"{n / div:.1f}{unit}"
    return f"{n:.0f}"


def table(rows: list[list[str]], header: list[str]) -> str:
    cols = list(zip(*([header] + rows))) if rows else [[h] for h in header]
    widths = [max(len(str(c)) for c in col) for col in cols]
    fmt = lambda r: "  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip()  # noqa: E731
    return "\n".join([fmt(header)] + [fmt(r) for r in rows])


# ---------------- commands ----------------
def cmd_harnesses(args, cfg) -> int:
    from . import deep_scan, detect
    info: dict = {"harnesses": detect(cfg)}
    if args.deep:
        stats: dict = {}
        t = time.time()
        info["deep"] = deep_scan(args.root or None, max_dirs=args.max_dirs, stats=stats)
        info["deep_stats"] = {**stats, "seconds": round(time.time() - t, 2)}
    if args.json:
        print(json.dumps(info, indent=1))
        return 0
    rows = []
    for h in info["harnesses"]:
        state = "yes" if h.get("installed") else "no"
        if h.get("experimental"):
            state += " (experimental)"
        extra = h.get("binary") or h.get("app") or ""
        if h.get("running"):
            extra += " (running)"
        cnt = h.get("sessions_count")
        rows.append([h["name"], state, "-" if cnt is None else str(cnt), ", ".join(h.get("data_dirs") or []) or "-", extra])
    print(table(rows, ["harness", "installed", "sessions", "data dirs", "binary/app"]))
    if args.deep:
        print()
        extra = [d for d in info["deep"] if not d["default"]]
        st = info["deep_stats"]
        print(f"deep scan: {st.get('dirs')} dirs in {st['seconds']}s"
              + (" (stopped at the limit)" if st.get("truncated") else ""))
        for d in info["deep"]:
            print(f"  {d['harness']:12} {d['root']}" + ("  (default)" if d["default"] else ""))
        if extra:
            print("add non-default roots permanently with  [harnesses] extra_roots = [...]  in the config")
    return 0


def cmd_sessions(args, cfg) -> int:
    from . import sessions
    now = time.time()
    ss = sessions(cfg, since_s=args.since, live_only=args.live)
    if args.harness:
        ss = [s for s in ss if s.harness == args.harness]
    if args.json:
        print(json.dumps([s.to_dict() for s in ss], indent=1))
        return 0
    rows = []
    for s in ss:
        tokens = s.tokens_in + s.tokens_out + s.tokens_cache
        rows.append([s.harness, (s.project or "-")[:24], (s.title or "-")[:48],
                     f"pid {s.pids[0]}" if s.live and s.pids else ("yes" if s.live else ""),
                     f"{s.cpu_pct:.0f}%" if s.live else "", f"{s.mem_mb:.0f}M" if s.live else "",
                     human(tokens) if tokens else "", ago(s.last_active, now)])
    print(table(rows, ["harness", "project", "title", "live", "cpu", "mem", "tokens", "last active"]))
    heavy = [(s, h) for s in ss for h in s.heavy]
    for s, h in heavy:
        print(f"  heavy under {s.harness} {s.project or s.id}: {h[:100]}")
    return 0


def cmd_usage(args, cfg) -> int:
    from . import usage
    u = usage(cfg, since_s=args.since)
    if args.json:
        print(json.dumps(u, indent=1))
        return 0
    rows = [[r["day"], r["harness"], r["model"], human(r["in"]), human(r["out"]), human(r["cache_read"]),
             human(r["cache_write"]), human(r["total"]), f"${r['cost']:.2f}" if r["cost"] else ""] for r in u["by_day"]]
    print(table(rows, ["day", "harness", "model", "in", "out", "cache read", "cache write", "total", "cost"]))
    if u["by_harness"]:
        print()
        print(table([[h, human(r["in"]), human(r["out"]), human(r["cache_read"]), human(r["cache_write"]),
                      human(r["total"])] for h, r in sorted(u["by_harness"].items())],
                    ["harness", "in", "out", "cache read", "cache write", "total"]))
    if u["claude_blocks"]:
        print("\nClaude Code 5h blocks")
        rows = [[time.strftime("%m-%d %H:%M", time.localtime(b["start"])), time.strftime("%H:%M", time.localtime(b["end"])),
                 "active" if b["active"] else "", human(b["in"]), human(b["out"]), human(b["cache_read"]),
                 human(b["cache_write"]), human(b["total"]), ", ".join(b["models"])[:40]] for b in u["claude_blocks"]]
        print(table(rows, ["start", "end", "", "in", "out", "cache read", "cache write", "total", "models"]))
    return 0


def cmd_limits(args, cfg) -> int:
    from . import limits
    now = time.time()
    lims = limits(cfg)
    if args.json:
        print(json.dumps([x.to_dict() for x in lims], indent=1))
        return 0
    if not lims:
        print("no limits observed (Codex: run a session; Claude Code: set `agents-balancer statusline` "
              "as the status line command)")
        return 0
    rows = [[x.harness, x.name, "-" if x.used_pct is None else f"{x.used_pct:.0f}%", until(x.resets_at, now),
             x.plan or "", x.source, ago(x.observed_at, now)] for x in lims]
    print(table(rows, ["harness", "window", "used", "resets", "plan", "source", "observed"]))
    return 0


def cmd_statusline(args, cfg) -> int:
    from . import statusline
    try:
        return statusline.run(cfg, chain=getattr(args, "chain", None))
    except Exception:
        return 0


def register(sub) -> None:
    h = sub.add_parser("harnesses", help="agent tools found on this machine")
    h.add_argument("--deep", action="store_true", help="also walk the disk for session stores in other places")
    h.add_argument("--root", action="append", help="where --deep starts (default: home dir)")
    h.add_argument("--max-dirs", type=int, default=50_000)
    h.add_argument("--json", action="store_true")
    h.set_defaults(func=cmd_harnesses)

    s = sub.add_parser("sessions", help="agent sessions: recent and live, with their load")
    s.add_argument("--live", action="store_true", help="only sessions with a running process")
    s.add_argument("--since", type=_duration, default=2 * 86400, help="e.g. 2d (default), 12h, 1w")
    s.add_argument("--harness")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_sessions)

    u = sub.add_parser("usage", help="tokens per day/harness/model and Claude Code 5h blocks")
    u.add_argument("--since", type=_duration, default=86400, help="e.g. 1d (default), 7d")
    u.add_argument("--json", action="store_true")
    u.set_defaults(func=cmd_usage)

    lm = sub.add_parser("limits", help="subscription windows (Codex logs, Claude Code statusline tap)")
    lm.add_argument("--json", action="store_true")
    lm.set_defaults(func=cmd_limits)

    st = sub.add_parser("statusline", help="Claude Code status line tap (reads its JSON on stdin)")
    st.add_argument("--chain", help="status line command to run after the tap (gets the same stdin)")
    st.set_defaults(func=cmd_statusline)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(0)
