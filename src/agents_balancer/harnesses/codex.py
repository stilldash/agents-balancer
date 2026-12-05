"""Codex CLI: $CODEX_HOME (default ~/.codex) sessions/YYYY/MM/DD/rollout-*.jsonl and archived_sessions/.

First line: {"type":"session_meta","payload":{"id","timestamp","cwd",...}}. turn_context lines
carry the model; event_msg/token_count lines only mark activity.
Thread names come from session_index.jsonl when present.
"""
from __future__ import annotations

import os
from pathlib import Path

from .adapter import Adapter
from .base import SessionInfo
from .common import (Ctx, FileRef, Parser, clean_title, iter_wanted, json_line,
                     list_files, looks_synthetic, parse_ts, project_of, text_of, UUID_RX)


class CodexParser(Parser):
    name = "codex"
    version = 1

    def feed(self, st: dict, line: bytes) -> None:
        if b'"token_count"' in line:
            o = json_line(line)
            if not isinstance(o, dict):
                return
            p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
            if p.get("type") == "token_count":
                self._touch(st, parse_ts(o.get("timestamp")))
        elif b'"session_meta"' in line:
            o = json_line(line)
            if isinstance(o, dict) and o.get("type") == "session_meta" and isinstance(o.get("payload"), dict):
                p = o["payload"]
                st["id"] = p.get("id") or p.get("session_id") or st.get("id")
                st["cwd"] = p.get("cwd") or st.get("cwd")
                ts = parse_ts(p.get("timestamp")) or parse_ts(o.get("timestamp"))
                if ts:
                    st["started"] = min(st.get("started") or ts, ts)
                self._touch(st, ts)
        elif b'"turn_context"' in line:
            o = json_line(line)
            if isinstance(o, dict) and o.get("type") == "turn_context" and isinstance(o.get("payload"), dict):
                p = o["payload"]
                if isinstance(p.get("model"), str):
                    st["model"] = p["model"]
                st["cwd"] = st.get("cwd") or p.get("cwd")
                self._touch(st, parse_ts(o.get("timestamp")))
        elif "title" not in st and (b'"user_message"' in line or b'"role":"user"' in line):
            o = json_line(line)
            if not isinstance(o, dict) or not isinstance(o.get("payload"), dict):
                return
            p = o["payload"]
            t = None
            if o.get("type") == "event_msg" and p.get("type") == "user_message":
                t = p.get("message") if isinstance(p.get("message"), str) else None
            elif o.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "user":
                t = text_of(p.get("content"))
            if t and not looks_synthetic(t):
                st["title"] = clean_title(t)

    @staticmethod
    def _touch(st: dict, ts: float | None) -> None:
        if ts:
            st["last"] = max(st.get("last") or 0, ts)
            if not st.get("started"):
                st["started"] = ts


PARSER = CodexParser()


class Codex(Adapter):
    name = "codex"
    binaries = ("codex",)
    process_patterns = (r"(^|/)codex$", r"(^|/)codex\.js$", r"@openai/codex")

    def __init__(self):
        self._names: dict[str, tuple[float, dict]] = {}

    def default_roots(self) -> list[Path]:
        env = os.environ.get("CODEX_HOME")
        return [Path(os.path.expanduser(env))] if env else [Path.home() / ".codex"]

    def is_root(self, p: Path) -> bool:
        """A CODEX_HOME: sessions/ (or archived_sessions/) holding rollout-*.jsonl files."""
        rollout = lambda n: n.startswith("rollout-")  # noqa: E731
        return bool(list_files(p / "sessions", ".jsonl", 4, rollout) or list_files(p / "archived_sessions", ".jsonl", 1, rollout))

    def roots(self, cfg: dict | None = None) -> list[Path]:
        return [r for r in super().roots(cfg) if (r / "sessions").is_dir() or (r / "archived_sessions").is_dir()]

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        rollout = lambda n: n.startswith("rollout-")  # noqa: E731
        for r in roots:
            out += list_files(r / "sessions", ".jsonl", max_depth=4, name_filter=rollout)
            out += list_files(r / "archived_sessions", ".jsonl", max_depth=1, name_filter=rollout)
        return out

    def thread_names(self, root: Path) -> dict:
        p = root / "session_index.jsonl"
        try:
            m = p.stat().st_mtime
        except OSError:
            return {}
        cached = self._names.get(str(p))
        if cached and cached[0] == m:
            return cached[1]
        names: dict = {}
        try:
            with open(p, "rb") as f:
                for line in f:
                    o = json_line(line)
                    if isinstance(o, dict) and o.get("id") and isinstance(o.get("thread_name"), str):
                        names[o["id"]] = o["thread_name"]
        except OSError:
            pass
        self._names[str(p)] = (m, names)
        return names

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        out = []
        roots = self.roots(ctx.cfg)
        listed: list[FileRef] = []
        for root in roots:
            names = None
            files = self.files([root])
            listed += files
            for ref in iter_wanted(ctx, files):
                st = ctx.index.state(ref, PARSER)
                if names is None:
                    names = self.thread_names(root)
                m = UUID_RX.search(os.path.basename(ref.path))
                sid = st.get("id") or (m.group(0) if m else os.path.basename(ref.path))
                s = SessionInfo(harness=self.name, id=sid, cwd=st.get("cwd"), project=project_of(st.get("cwd")),
                                title=clean_title(names.get(sid)) or st.get("title"), started=st.get("started"),
                                last_active=max(st.get("last") or 0, ref.mtime) or None, model=st.get("model"),
                                path=ref.path)
                out.append(s)
        ctx.index.forget_missing([str(r / d) for r in roots for d in ("sessions", "archived_sessions")], listed)
        return out


ADAPTER = Codex()
