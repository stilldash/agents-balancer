"""Read session metadata from the active Hermes profile, never message bodies."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from .adapter import Adapter, env_path
from .base import SessionInfo
from .common import Ctx, project_of


def hermes_home() -> Path:
    return env_path("HERMES_HOME") or Path.home() / ".hermes"


class Hermes(Adapter):
    name = "hermes"
    binaries = ("hermes",)
    process_patterns = (r"(^|/)hermes$", r"^hermes_cli\.main$")

    def default_roots(self):
        return [hermes_home()]

    def detect(self, cfg=None):
        result = super().detect(cfg)
        result["sessions_count"] = sum(1 for _ in self.iter_sessions(0, cfg))
        return result

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        path = hermes_home() / "state.db"
        out = []
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                fields = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
                cols = [key if key in fields else "NULL" for key in
                        ("cwd", "title", "model", "last_activity_at", "ended_at")]
                for sid, start, cwd, title, model, active, end in db.execute(
                        "SELECT id, started_at, " + ", ".join(cols) + " FROM sessions"):
                    last = max(start or 0, active or 0, end or 0)
                    if last >= ctx.since_ts or sid in ctx.force_ids:
                        out.append(SessionInfo(self.name, sid, cwd=cwd, project=project_of(cwd),
                                               title=title, started=start, last_active=last, model=model))
        except (sqlite3.Error, ValueError, TypeError):
            pass
        return out


ADAPTER = Hermes()
