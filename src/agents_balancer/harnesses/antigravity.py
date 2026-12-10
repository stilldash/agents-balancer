"""Antigravity: ~/.gemini/antigravity/brain/<conversation_id>/.system_generated/logs/transcript.jsonl."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import unquote, urlparse

from .adapter import Adapter, env_path
from .base import SessionInfo
from .common import Ctx, FileRef, Parser, clean_title, json_line, list_files, looks_synthetic, parse_ts, project_of

USER_REQ_RX = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_WIN_URI_PATH_RX = re.compile(r"^/[A-Za-z]:")


class AntigravityParser(Parser):
    name = "antigravity"
    version = 2

    def feed(self, st: dict, line: bytes) -> None:
        o = json_line(line)
        if not isinstance(o, dict):
            return
        if "started" not in st:
            ts = parse_ts(o.get("created_at"))
            if ts is not None:
                st["started"] = ts
        etype = o.get("type")
        if etype == "USER_INPUT" and "title" not in st:
            content = o.get("content")
            if isinstance(content, str):
                m = USER_REQ_RX.search(content)
                text = m.group(1) if m else content
                if text.strip() and not looks_synthetic(text):
                    st["title"] = clean_title(text)
        elif etype == "PLANNER_RESPONSE" and isinstance(o.get("model"), str) and o["model"]:
            st["model"] = o["model"]


PARSER = AntigravityParser()


def _uri_to_path(uri: str) -> str | None:
    if not isinstance(uri, str) or not uri.startswith("file://"):
        return None
    p = unquote(urlparse(uri).path)
    if _WIN_URI_PATH_RX.match(p):
        p = p[1:]
    return p or None


def _first_cwd(raw_uris) -> str | None:
    if not isinstance(raw_uris, str) or not raw_uris.strip():
        return None
    try:
        uris = json.loads(raw_uris)
    except ValueError:
        return None
    if not isinstance(uris, list):
        return None
    for u in uris:
        p = _uri_to_path(u)
        if p:
            return p
    return None


def _summaries(db_path: Path) -> dict[str, dict]:
    if not db_path.is_file():
        return {}
    rows = []
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        con = None
        try:
            con = sqlite3.connect(f"{db_path.resolve().as_uri()}{suffix}", uri=True, timeout=0.2)
            rows = con.execute(
                "SELECT conversation_id, title, workspace_uris, status, not_fully_idle, last_modified_time "
                "FROM conversation_summaries"
            ).fetchall()
            break
        except sqlite3.OperationalError:
            if suffix.endswith("immutable=1"):
                return {}
        except (sqlite3.Error, OSError):
            return {}
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
    out: dict[str, dict] = {}
    for cid, title, workspace_uris, status, not_fully_idle, last_modified in rows:
        if not isinstance(cid, str) or not cid:
            continue
        ts = None
        if isinstance(last_modified, str) and not last_modified.startswith("0001-01-01"):
            ts = parse_ts(last_modified)
        out[cid] = {
            "title": title if isinstance(title, str) and title.strip() else None,
            "cwd": _first_cwd(workspace_uris),
            "running": (status == "CASCADE_RUN_STATUS_RUNNING") or bool(not_fully_idle),
            "last_modified": ts,
        }
    return out


def _open_ids(root: Path) -> set[str]:
    try:
        return {p.stem for p in (root / "presence").glob("*.lock")}
    except OSError:
        return set()


class Antigravity(Adapter):
    name = "antigravity"
    binaries = ("agy",)
    process_patterns = (
        r"(^|/)agy$",
        r"Antigravity\.app/Contents/MacOS/Antigravity",
        r"Antigravity\.app/Contents/Resources/bin/language_server$",
    )

    def default_roots(self) -> list[Path]:
        env = env_path("ANTIGRAVITY_HOME")
        return [env] if env else [Path.home() / ".gemini" / "antigravity"]

    def is_root(self, p: Path) -> bool:
        return (p / "brain").is_dir()

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "brain", ".jsonl", max_depth=4, name_filter=lambda n: n == "transcript.jsonl")
        return out

    @staticmethod
    def conversation_id(path: str) -> str:
        parts = Path(path).parts
        if "brain" in parts:
            idx = len(parts) - 1 - parts[::-1].index("brain")
            if idx + 1 < len(parts):
                return parts[idx + 1]
        return Path(path).parent.name

    def session_keys(self, files: list[FileRef]) -> set[str]:
        return {self.conversation_id(f.path) for f in files}

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        roots = self.roots(ctx.cfg)
        all_files: list[FileRef] = []
        out: list[SessionInfo] = []
        for r in roots:
            summaries = _summaries(r / "conversation_summaries.db")
            open_ids = _open_ids(r)
            files = self.files([r])
            all_files += files
            for ref in files:
                cid = self.conversation_id(ref.path)
                meta = summaries.get(cid) or {}
                if not ctx.wanted(ref) and cid not in open_ids and not meta.get("running"):
                    continue
                st = ctx.index.state(ref, PARSER)
                cwd = meta.get("cwd")
                title = clean_title(meta.get("title")) or st.get("title")
                last_active = max(ref.mtime or 0.0, meta.get("last_modified") or 0.0) or None
                out.append(SessionInfo(
                    harness=self.name,
                    id=cid,
                    cwd=cwd,
                    project=project_of(cwd),
                    title=title,
                    started=st.get("started"),
                    last_active=last_active,
                    model=st.get("model"),
                    path=ref.path,
                ))
        ctx.index.forget_missing([str(r / "brain") for r in roots], all_files)
        return out


ADAPTER = Antigravity()
