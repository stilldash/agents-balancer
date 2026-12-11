"""Qwen Code CLI (experimental): ~/.qwen/tmp/<project>/chats/session-*.json and ~/.qwen/sessions/**/*.jsonl."""
from __future__ import annotations

import os
from pathlib import Path

from .adapter import Adapter, env_path
from .base import SessionInfo
from .common import Ctx, FileRef, Parser, clean_title, iter_wanted, json_line, list_files, looks_synthetic, parse_ts, project_of, text_of
from .gemini import Gemini, chat_stats


class QwenParser(Parser):
    name = "qwen"
    version = 1

    def feed(self, st: dict, line: bytes) -> None:
        o = json_line(line)
        if not isinstance(o, dict):
            return
        ts = parse_ts(o.get("timestamp") or o.get("created_at"))
        if ts is not None:
            st["started"] = min(st["started"], ts) if "started" in st else ts
            st["last"] = max(st.get("last") or 0.0, ts)
        if "id" not in st and isinstance(o.get("sessionId") or o.get("session_id"), str):
            st["id"] = o.get("sessionId") or o.get("session_id")
        if "cwd" not in st and isinstance(o.get("cwd"), str) and o["cwd"]:
            st["cwd"] = o["cwd"]
        msg = o.get("message") if isinstance(o.get("message"), dict) else {}
        model = o.get("model") or msg.get("model")
        if isinstance(model, str) and model:
            st["model"] = model
        role = o.get("role") or msg.get("role") or o.get("type")
        if role in ("user", "USER_INPUT") and "title" not in st:
            txt = text_of(o.get("content") if "content" in o else msg.get("content"))
            if txt and not looks_synthetic(txt):
                st["title"] = clean_title(txt)


PARSER = QwenParser()


class Qwen(Adapter):
    name = "qwen"
    experimental = True
    binaries = ("qwen", "qwen-code")
    process_patterns = (r"(^|/)qwen$", r"(^|/)qwen-code$", r"@qwen-code/qwen-code")

    def default_roots(self) -> list[Path]:
        env = env_path("QWEN_HOME")
        return [env] if env else [Path.home() / ".qwen"]

    def is_root(self, p: Path) -> bool:
        if not ((p / "tmp").is_dir() or (p / "sessions").is_dir()):
            return False
        return (p / "settings.json").exists() or any((p / "tmp").glob("*/chats")) or p.name == ".qwen"

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "tmp", ".json", max_depth=3, name_filter=lambda n: n.startswith("session-"))
            out += list_files(r / "sessions", ".jsonl", max_depth=3)
        return out

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        roots = self.roots(ctx.cfg)
        hints = set(ctx.hint_dirs) | {os.getcwd()}
        out: list[SessionInfo] = []
        jsonl_files: list[FileRef] = []
        for r in roots:
            for ref in list_files(r / "tmp", ".json", max_depth=3, name_filter=lambda n: n.startswith("session-")):
                if not ctx.wanted(ref):
                    continue
                st = ctx.index.computed(ref, "qwen-chat/1", lambda p=ref.path: chat_stats(p))
                if not st:
                    continue
                proj_dir = Path(ref.path).parent.parent
                cwd = Gemini.project_dir(proj_dir, hints)
                sid = str(st.get("id") or Path(ref.path).stem)
                out.append(SessionInfo(
                    harness=self.name,
                    id=sid,
                    cwd=cwd,
                    project=project_of(cwd) or proj_dir.name[:12],
                    title=st.get("title"),
                    started=st.get("started"),
                    last_active=max(st.get("last") or 0.0, ref.mtime or 0.0) or None,
                    model=st.get("model"),
                    path=ref.path,
                ))
            jfiles = list_files(r / "sessions", ".jsonl", max_depth=3)
            jsonl_files += jfiles
            for ref in iter_wanted(ctx, jfiles):
                st = ctx.index.state(ref, PARSER)
                sid = str(st.get("id") or Path(ref.path).stem)
                cwd = st.get("cwd")
                out.append(SessionInfo(
                    harness=self.name,
                    id=sid,
                    cwd=cwd,
                    project=project_of(cwd),
                    title=st.get("title"),
                    started=st.get("started"),
                    last_active=max(st.get("last") or 0.0, ref.mtime or 0.0) or None,
                    model=st.get("model"),
                    path=ref.path,
                ))
        ctx.index.forget_missing([str(r / "sessions") for r in roots], jsonl_files)
        return out


ADAPTER = Qwen()
