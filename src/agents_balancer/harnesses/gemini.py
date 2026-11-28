"""Gemini CLI (experimental): ~/.gemini/tmp/<project>/chats/session-*.json and logs.json.

Documented layout: <project> is the sha256 of the project root (newer versions: a short name with
a .project_root file). A chat file is {sessionId, startTime, lastUpdated, messages:[{type: "user" |
"gemini", content, model, tokens:{input, output, cached, thoughts}, timestamp}]}. logs.json is a
list of {sessionId, type: "user", message, timestamp}. Not verified on a real install.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .adapter import Adapter
from .base import SessionInfo
from .common import (Ctx, FileRef, add_bucket, clean_title, list_files, looks_synthetic, parse_ts,
                     project_of, text_of)


def _load(path: str):
    try:
        with open(path, "rb") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _n(v) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def chat_stats(path: str) -> dict:
    d = _load(path)
    if not isinstance(d, dict):
        return {}
    st: dict = {"id": d.get("sessionId"), "started": parse_ts(d.get("startTime")),
                "last": parse_ts(d.get("lastUpdated")), "tin": 0, "tout": 0, "tcr": 0, "tcw": 0}
    for m in d.get("messages") or []:
        if not isinstance(m, dict):
            continue
        ts = parse_ts(m.get("timestamp"))
        if m.get("type") == "user" and "title" not in st:
            t = m.get("content") if isinstance(m.get("content"), str) else text_of(m.get("content"))
            if t and not looks_synthetic(t):
                st["title"] = clean_title(t)
        tok = m.get("tokens")
        if isinstance(tok, dict):
            cached = _n(tok.get("cached"))
            vals = [max(_n(tok.get("input")) - cached, 0), _n(tok.get("output")) + _n(tok.get("thoughts")), cached, 0]
            model = m.get("model") if isinstance(m.get("model"), str) else None
            if model:
                st["model"] = model
            st["tin"] += vals[0]
            st["tout"] += vals[1]
            st["tcr"] += vals[2]
            add_bucket(st, ts, model, vals)
    return st


class Gemini(Adapter):
    name = "gemini"
    experimental = True
    binaries = ("gemini",)
    process_patterns = (r"(^|/)gemini$", r"@google/gemini-cli")

    def default_roots(self) -> list[Path]:
        return [Path.home() / ".gemini"]

    def is_root(self, p: Path) -> bool:
        return (p / "tmp").is_dir() and ((p / "settings.json").exists() or any((p / "tmp").glob("*/chats")))

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "tmp", ".json", max_depth=3,
                              name_filter=lambda n: n.startswith("session-") or n == "logs.json")
        return out

    @staticmethod
    def project_dir(tmp_dir: Path, hint_dirs: set[str]) -> str | None:
        try:
            return (tmp_dir / ".project_root").read_text(encoding="utf-8", errors="replace").strip() or None
        except OSError:
            pass
        for d in hint_dirs:
            if hashlib.sha256(d.encode()).hexdigest() == tmp_dir.name:
                return d
        return None

    def scan(self, ctx: Ctx) -> list[tuple[SessionInfo, dict]]:
        out = []
        hints = set(ctx.hint_dirs) | {os.getcwd()}
        seen_ids: set[str] = set()
        logs: list[FileRef] = []
        for ref in self.files(self.roots(ctx.cfg)):
            if os.path.basename(ref.path) == "logs.json":
                logs.append(ref)
                continue
            if not ctx.wanted(ref):
                continue
            st = ctx.index.computed(ref, "gemini-chat/1", lambda p=ref.path: chat_stats(p))
            if not st:
                continue
            proj_dir = Path(ref.path).parent.parent
            cwd = self.project_dir(proj_dir, hints)
            sid = str(st.get("id") or Path(ref.path).stem)
            seen_ids.add(sid)
            s = SessionInfo(harness=self.name, id=sid, cwd=cwd, project=project_of(cwd) or proj_dir.name[:12],
                            title=st.get("title"), started=st.get("started"),
                            last_active=max(st.get("last") or 0, ref.mtime) or None, model=st.get("model"),
                            tokens_in=st.get("tin", 0), tokens_out=st.get("tout", 0),
                            tokens_cache=st.get("tcr", 0), path=ref.path)
            out.append((s, st.get("h", {})))
        for ref in logs:  # sessions that only have prompts logged (no chat file)
            if not ctx.wanted(ref):
                continue
            d = _load(ref.path)
            if not isinstance(d, list):
                continue
            proj_dir = Path(ref.path).parent
            cwd = self.project_dir(proj_dir, hints)
            by_id: dict[str, SessionInfo] = {}
            for e in d:
                if not isinstance(e, dict) or not e.get("sessionId") or str(e["sessionId"]) in seen_ids:
                    continue
                ts = parse_ts(e.get("timestamp"))
                s = by_id.setdefault(str(e["sessionId"]), SessionInfo(
                    harness=self.name, id=str(e["sessionId"]), cwd=cwd,
                    project=project_of(cwd) or proj_dir.name[:12], started=ts, path=ref.path))
                if ts:
                    s.last_active = max(s.last_active or 0, ts)
                if s.title is None and isinstance(e.get("message"), str) and not looks_synthetic(e["message"]):
                    s.title = clean_title(e["message"])
            out += [(s, {}) for s in by_id.values() if (s.last_active or 0) >= ctx.since_ts]
        return out


ADAPTER = Gemini()
