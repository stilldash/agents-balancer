"""Presentation logic for the menu-bar icon (/api/tray) and readable task names. Pure, unit-testable.

Every function takes the dict produced by api.snapshot() and tolerates missing or empty parts.
"""
from __future__ import annotations

import re

OK, WARN, CRITICAL = "ok", "warn", "critical"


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
