"""Read session metadata from the active Hermes profile, never message bodies."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .adapter import Adapter, env_path
from .base import SessionInfo
from .common import Ctx, project_of


def hermes_home() -> Path:
    return env_path("HERMES_HOME") or Path.home() / ".hermes"


def active_entries(root: Path | None = None) -> list[dict]:
    """Live session claims from <HERMES_HOME>/runtime/active_sessions.json."""
    path = (root or hermes_home()) / "runtime" / "active_sessions.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = raw.get("entries") if isinstance(raw, dict) else None
    return [e for e in (entries or []) if isinstance(e, dict)]


def active_session_ids(root: Path | None = None, pid: int | None = None) -> set[str]:
    """Session IDs (and chat_ids) currently claimed in active_sessions.json (optionally for `pid`)."""
    out: set[str] = set()
    for e in active_entries(root):
        if pid is not None and e.get("pid") != pid:
            continue
        raw_meta = e.get("metadata")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        for v in (meta.get("chat_id"), e.get("session_id"), meta.get("live_session_id")):
            if isinstance(v, str) and v:
                out.add(v)
                if ":" in v:
                    out.add(v.rsplit(":", 1)[-1])
    return out


HERMES_ADMIN_RX = re.compile(
    r"(?:sys\.exit\(main\(\)\)|-m\s+hermes_cli\.main|(?:^|[/\\\s])hermes(?:\.exe)?)"
    r"[\"'\\012\s]+"
    r"(?:(?:--profile|-p)(?:=|\s+)\S+\s+)*"
    r"(?:update|uninstall|plugins|skills|mcp|auth|login|logout|config|status|pause|cron|webhook|"
    r"hooks|doctor|verify|security|approvals|dump|debug|backup|checkpoints|import|cloud|skin|"
    r"pairing|bundles|curator|pets|clipboard|journey|memory|tools|connectors|sessions|insights|"
    r"usage|monitoring|vault|profile|completion|logs|prompt-size|portal|project|kanban|setup|"
    r"migrate|egress|secrets|browser|worktree|fallback|moa|model|version|--version|-V|--help|-h)\b"
)


class Hermes(Adapter):
    name = "hermes"
    binaries = ("hermes",)
    process_patterns = (
        r"(^|/)hermes$",
        r"^hermes_cli\.main$",
        r"Hermes\.app/Contents/MacOS/Hermes$",
    )
    command_patterns = (
        r"from hermes_cli\.main import main",
        r"(^|\s)-m\s+hermes_cli\.main(\s|$)",
        r"import hermes_bootstrap\b",
    )

    def default_roots(self):
        return [hermes_home()]

    def is_root(self, p: Path) -> bool:
        return (p / "state.db").is_file() and ((p / "memories").is_dir() or (p / "skills").is_dir())

    def detect(self, cfg=None):
        result = super().detect(cfg)
        result["sessions_count"] = sum(1 for _ in self.iter_sessions(0, cfg))
        return result

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        out: list[SessionInfo] = []
        for root in self.roots(ctx.cfg):
            path = root / "state.db"
            if not path.is_file():
                continue
            active_ids = active_session_ids(root)
            try:
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                    fields = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
                    cols = [key if key in fields else "NULL" for key in
                            ("cwd", "title", "model", "last_activity_at", "ended_at",
                             "source", "parent_session_id", "hidden", "session_key", "chat_id")]
                    for (sid, start, cwd, title, model, active, end,
                         source, parent_sid, hidden, skey, cid) in db.execute(
                            "SELECT id, started_at, " + ", ".join(cols) + " FROM sessions"):
                        if not isinstance(sid, str) or not sid:
                            continue
                        if hidden or parent_sid or source in ("subagent", "cron"):
                            continue
                        keys = {sid} | ({skey} if isinstance(skey, str) and skey else set()) | (
                            {cid} if isinstance(cid, str) and cid else set())
                        is_open = bool(keys & active_ids)
                        last = max(start or 0, active or 0) if active or start else (end or 0)
                        if last >= ctx.since_ts or (keys & ctx.force_ids) or is_open:
                            out.append(SessionInfo(self.name, sid, cwd=cwd, project=project_of(cwd),
                                                   title=title, started=start, last_active=last or None, model=model))
            except (sqlite3.Error, ValueError, TypeError):
                pass
        return out


ADAPTER = Hermes()
