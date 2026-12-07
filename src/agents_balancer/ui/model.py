"""Pure presentation logic shared by the tray (no pystray/Pillow imports here, so it is unit-testable).

Every function takes the dict produced by api.snapshot() and tolerates missing or empty parts.
"""
from __future__ import annotations

import re

OK, WARN, CRITICAL = "ok", "warn", "critical"

COLORS = {OK: (52, 168, 83), WARN: (242, 153, 0), CRITICAL: (217, 48, 37)}

HARNESS_NAMES = {"claude-code": "Claude", "claude": "Claude", "codex": "Codex", "pi": "pi", "orca": "Orca",
                 "opencode": "OpenCode", "gemini": "Gemini", "gemini-cli": "Gemini", "cursor": "Cursor",
                 "aider": "Aider"}


def harness_name(h: str | None) -> str:
    return HARNESS_NAMES.get(h or "", h or "?")


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    m = s // 60
    if m < 60:
        return f"{m}m"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m:02d}m" if m else f"{h}h"
    d, h = divmod(h, 24)
    return f"{d}d {h}h" if h else f"{d}d"


def fmt_mem(mb: float | None) -> str:
    if not mb:
        return "0 MB"
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb:.0f} MB"


def _q(snap: dict) -> dict:
    return snap.get("queue") or {}


def _m(snap: dict) -> dict:
    return snap.get("machine") or {}


def _waiting(q: dict) -> list:
    """Queued work that wants to run now (work saved for later does not count)."""
    return [w for w in q.get("waiting") or [] if w.get("priority") not in ("later", "night")]


def away_active(snap: dict) -> bool:
    n = snap.get("away") or {}
    return bool(n.get("active"))


def icon_state(snap: dict | None) -> str:
    """green ok, amber waiting/warn, red critical/paused."""
    if not snap:
        return WARN
    m, q = _m(snap), _q(snap)
    if m.get("pressure") == "critical" or m.get("thermal") in ("serious", "critical") or q.get("paused"):
        return CRITICAL
    if _waiting(q) or q.get("gate") or m.get("pressure") == "warn" or m.get("thermal") == "fair":
        return WARN
    return OK


CALM, WAITING, AWAY, ALERT = "calm", "waiting", "away", "alert"
_RISK_GATES = ("memory pressure", "available memory", "swap", "disk")


def tray_state(snap: dict | None) -> str:
    """Menu-bar icon state, told apart by shape (see app/scripts/tray-icons.py).

    alert: memory, swap or disk at risk (or a job was paused for it); waiting: work is queued;
    away: saved-for-later work is running while you are away; calm: otherwise.
    """
    if not snap:
        return CALM
    m, q = _m(snap), _q(snap)
    if m.get("pressure") == "critical" or q.get("paused") or str(q.get("gate") or "").startswith(_RISK_GATES):
        return ALERT
    if _waiting(q):
        return WAITING
    if away_active(snap) and q.get("running"):
        return AWAY
    return CALM


def gauge_levels(snap: dict | None) -> list[float]:
    """Two bars in [0, 1]: memory in use and queue load."""
    if not snap:
        return [0.0, 0.0]
    free = _m(snap).get("free_pct")
    mem = 1 - free / 100 if isinstance(free, (int, float)) else 0.0
    q = _q(snap)
    cap, use = q.get("capacity") or {}, q.get("usage") or {}
    load = max([use.get(k, 0) / v for k, v in cap.items() if v] + [0.0])
    if _waiting(q):
        load = 1.0
    return [min(1.0, max(0.0, x)) for x in (mem, load)]


def status_line(snap: dict | None) -> str:
    if not snap:
        return "no data yet"
    m, q = _m(snap), _q(snap)
    parts = []
    free = m.get("free_pct")
    parts.append(f"mem {free:.0f}% free" if isinstance(free, (int, float)) else "mem ?")
    parts.append(f"{len(q.get('running') or [])} running")
    parts.append(f"{len(_waiting(q))} waiting")
    later = len(q.get("waiting") or []) - len(_waiting(q))
    if later:
        parts.append(f"{later} later")
    if q.get("paused"):
        parts.append(f"{len(q['paused'])} paused")
    return " · ".join(parts)


def gate_line(snap: dict | None) -> str:
    gate = _q(snap or {}).get("gate")
    return f"gate closed: {gate}" if gate else "gate open"


def load_key(s: dict) -> tuple:
    return (s.get("cpu_pct") or 0.0, s.get("mem_mb") or 0.0)


def live_sessions(snap: dict | None) -> list[dict]:
    return sorted([s for s in (snap or {}).get("sessions") or [] if s.get("live")], key=load_key, reverse=True)


def session_line(s: dict) -> str:
    who = s.get("project") or (s.get("title") or s.get("id") or "?")[:24]
    return f"{harness_name(s.get('harness'))} · {who} — {s.get('cpu_pct') or 0:.0f}% cpu · {fmt_mem(s.get('mem_mb'))}"


def top_session_lines(snap: dict | None, n: int = 3) -> list[str]:
    return [session_line(s) for s in live_sessions(snap)[:n]]


def title_text(snap: dict | None) -> str:
    """Menu-bar title next to the icon: none. The icon's shape carries the state; details are in the
    tooltip and the panel."""
    return ""


# ---------------- readable task names ----------------
_TASKS: list[tuple[str, str]] = [
    (r"\bcargo\s+(?:\+\S+\s+)?(?:test|nextest)\b", "Rust tests"),
    (r"\bcargo\s+(?:\+\S+\s+)?(?:clippy|check)\b", "Rust check"),
    (r"\bcargo\b|\brustc\b", "Rust build"),
    (r"\bxcodebuild\b.*\btest\b", "Xcode tests"),
    (r"\bxcodebuild\b|\bxcrun\s+xcodebuild\b", "Xcode build"),
    (r"\bswift\s+test\b", "Swift tests"),
    (r"\bswift\s+build\b", "Swift build"),
    (r"\b(?:pytest|py\.test|tox|nox)\b|-m\s+(?:pytest|unittest)\b", "Python tests"),
    (r"\b(?:jest|vitest|mocha|playwright\s+test)\b", "JS tests"),
    (r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test\b", "JS tests"),
    (r"\b(?:next|vite|webpack|turbo|nx)\s+build\b|\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?build\b", "JS build"),
    (r"\b(?:npm|pnpm|yarn|bun)\s+(?:ci|install|i|add)\b|\bpip\s+install\b|\buv\s+(?:sync|pip\s+install)\b", "Installing packages"),
    (r"\btsc\b", "Type check"),
    (r"\bgo\s+test\b", "Go tests"),
    (r"\bgo\s+build\b", "Go build"),
    (r"\bgradlew?\b|\bmvn\b", "JVM build"),
    (r"\bflutter\b", "Flutter build"),
    (r"\bdocker\s+(?:compose\s+)?build\b", "Docker build"),
    (r"Google Chrome|Chromium|chrome-headless|msedge|Microsoft Edge", "Browser (Chrome)"),
    (r"\bblender\b", "Blender render"),
    (r"\bffmpeg\b", "Video encode"),
    (r"\bwhisper\b", "Speech transcription"),
    (r"\b(?:ollama|llama-server|llama-cli|mlx_lm|vllm)\b", "Local model"),
    (r"\b(?:make|cmake|ninja|bazel)\b", "Native build"),
]


_INTERP = re.compile(r"^(?:python[0-9.]*|pythonw|node|bun|deno|ruby|perl|uv|npx|bunx|env)(?:\.exe)?$", re.I)


def what(command: str | None) -> str:
    """What a command runs, without the interpreter in front: "/…/Python /opt/bin/whisper a.wav" -> "whisper a.wav"."""
    cmd = re.sub(r"^(?:\s*(?:cd|export|source)\s+[^;&|]*(?:&&|;))+", "", (command or "").strip())
    ws = [w for w in re.split(r"\s+", re.split(r"\s*(?:\|\||&&|\||;|2>|>)", cmd)[0]) if w]
    base = lambda w: re.split(r"[/\\]", w)[-1]
    while len(ws) > 1 and _INTERP.match(base(ws[0])):
        ws.pop(0)
        if ws and ws[0] in ("run", "exec", "x"):
            ws.pop(0)
        while ws and ws[0].startswith("-"):
            f = ws.pop(0)
            if f == "-m" and ws:
                break
            if f == "-c":
                return "inline script"
    return " ".join(base(w) if ("/" in w or "\\" in w) else w for w in ws[:2])[:40]


def task_name(label: str | None) -> str:
    """"build: cargo build --release" -> "Rust build"; unknown commands are named by what they run ("whisper a.wav")."""
    text = (label or "").strip()
    for pat, name in _TASKS:
        if re.search(pat, text):
            return name
    cmd = text.split(":", 1)[1].strip() if re.match(r"^[\w-]+:\s", text) else text
    return what(cmd) or "Heavy task"
