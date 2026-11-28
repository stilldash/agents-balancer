"""Cursor agent CLI (experimental): ~/.cursor/chats/<workspace-hash>/<chatId>/store.db.

Each chat is a SQLite store. We list chats by directory and read the chat name from the `meta`
table when that table exists (opened read-only and immutable, so nothing is written). The workspace
hash is matched against known project dirs (md5). Token usage is not stored locally.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .adapter import Adapter
from .base import SessionInfo
from .common import Ctx, FileRef, clean_title, list_files, parse_ts, project_of


def chat_meta(db: str) -> dict:
    import sqlite3
    out: dict = {}
    con = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True, timeout=0.2)
    try:
        rows = con.execute("SELECT key, value FROM meta LIMIT 8").fetchall()
    finally:
        con.close()
    for _, v in rows:
        try:
            raw = bytes.fromhex(v).decode() if isinstance(v, str) else bytes(v).decode()
            d = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(d, dict):
            out["name"] = d.get("name") or out.get("name")
            out["created"] = parse_ts(d.get("createdAt")) or out.get("created")
            out["model"] = d.get("lastUsedModel") or out.get("model")
    return out


class Cursor(Adapter):
    name = "cursor"
    experimental = True
    binaries = ("cursor-agent",)
    process_patterns = (r"(^|/)cursor-agent$", r"cursor-agent/.*index\.js$")

    def default_roots(self) -> list[Path]:
        return [Path.home() / ".cursor"]

    def is_root(self, p: Path) -> bool:
        return (p / "chats").is_dir()

    def roots(self, cfg: dict | None = None) -> list[Path]:
        return [r for r in super().roots(cfg) if (r / "chats").is_dir()]

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "chats", ".db", max_depth=3, name_filter=lambda n: n == "store.db")
        return out

    def scan(self, ctx: Ctx) -> list[tuple[SessionInfo, dict]]:
        out = []
        hashes = {hashlib.md5(d.encode()).hexdigest(): d for d in set(ctx.hint_dirs) | {os.getcwd()}}
        for ref in self.files(self.roots(ctx.cfg)):
            chat_dir = Path(ref.path).parent
            try:  # the write-ahead log is where recent activity lands
                mtime = max(ref.mtime, os.stat(ref.path + "-wal").st_mtime)
            except OSError:
                mtime = ref.mtime
            if mtime < ctx.since_ts and chat_dir.name not in ctx.force_ids:
                continue
            meta = ctx.index.computed(ref, "cursor-chat/1", lambda p=ref.path: chat_meta(p))
            cwd = hashes.get(chat_dir.parent.name)
            out.append((SessionInfo(harness=self.name, id=chat_dir.name, cwd=cwd, project=project_of(cwd),
                                    title=clean_title(meta.get("name")), started=meta.get("created"),
                                    last_active=mtime, model=meta.get("model"), path=ref.path), {}))
        return out


ADAPTER = Cursor()
