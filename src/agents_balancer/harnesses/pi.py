"""pi coding agent: $PI_CODING_AGENT_DIR (default ~/.pi/agent) sessions/<escaped-cwd>/<iso>_<id>.jsonl.

First line: {"type":"session","version","id","timestamp","cwd"}. Assistant messages:
{"type":"message","message":{"role":"assistant","provider","model",...}}. "session_info" lines
carry a name.
Older or future headers are read defensively: any field may be missing.
"""
from __future__ import annotations

import os
from pathlib import Path

from .adapter import Adapter
from .base import SessionInfo
from .common import (Ctx, FileRef, Parser, clean_title, iter_wanted, json_line, list_files,
                     looks_synthetic, parse_ts, project_of, text_of, UUID_RX)


class PiParser(Parser):
    name = "pi"
    version = 1

    def feed(self, st: dict, line: bytes) -> None:
        o = json_line(line)
        if not isinstance(o, dict):
            return
        t = o.get("type")
        ts = parse_ts(o.get("timestamp"))
        if ts:
            st["last"] = max(st.get("last") or 0, ts)
            st["started"] = st.get("started") or ts
        if t == "session":
            st["id"] = o.get("id") or st.get("id")
            st["cwd"] = o.get("cwd") or st.get("cwd")
            if ts:
                st["started"] = min(st["started"], ts)
            return
        if t == "model_change":
            m = o.get("modelId") or o.get("model")
            if isinstance(m, str):
                st["model"] = m
            return
        if t == "session_info" and isinstance(o.get("name"), str):
            st["name"] = clean_title(o["name"])
            return
        if t == "message" and isinstance(o.get("message"), dict):
            msg = o["message"]
            role = msg.get("role")
            if role == "assistant":
                if isinstance(msg.get("model"), str) and msg["model"]:
                    st["model"] = msg["model"]
            elif role == "user" and "title" not in st:
                txt = text_of(msg.get("content"))
                if txt and not looks_synthetic(txt):
                    st["title"] = clean_title(txt)


PARSER = PiParser()


class Pi(Adapter):
    name = "pi"
    binaries = ("pi",)
    process_patterns = (r"(^|/)pi$", r"pi-coding-agent")

    def default_roots(self) -> list[Path]:
        env = os.environ.get("PI_CODING_AGENT_DIR")
        return [Path(os.path.expanduser(env))] if env else [Path.home() / ".pi" / "agent"]

    def is_root(self, p: Path) -> bool:
        s = p / "sessions"
        try:
            return s.is_dir() and any(d.name.startswith("--") for d in s.iterdir() if d.is_dir())
        except OSError:
            return False

    def roots(self, cfg: dict | None = None) -> list[Path]:
        return [r for r in super().roots(cfg) if (r / "sessions").is_dir()]

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "sessions", ".jsonl", max_depth=2)
        return out

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        out = []
        roots = self.roots(ctx.cfg)
        files = self.files(roots)
        for ref in iter_wanted(ctx, files):
            st = ctx.index.state(ref, PARSER)
            m = UUID_RX.search(os.path.basename(ref.path))
            sid = st.get("id") or (m.group(0) if m else os.path.basename(ref.path)[:-6])
            s = SessionInfo(harness=self.name, id=sid, cwd=st.get("cwd"), project=project_of(st.get("cwd")),
                            title=st.get("name") or st.get("title"), started=st.get("started"),
                            last_active=max(st.get("last") or 0, ref.mtime) or None, model=st.get("model"),
                            path=ref.path)
            out.append(s)
        ctx.index.forget_missing([str(r / "sessions") for r in roots], files)
        return out


ADAPTER = Pi()
