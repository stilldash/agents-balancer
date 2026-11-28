"""Claude Code: ~/.claude/projects/<escaped-cwd>/<sessionId>.jsonl (+ <sessionId>/subagents/*.jsonl).

Assistant lines carry message.model and message.usage; one API response may be written as several
lines (one per content block) with the same message id, so usage is counted once per
(message.id, requestId) like ccusage does. Limits come from the statusline tap (statusline.py).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .adapter import Adapter
from .base import LimitInfo, SessionInfo
from .common import (Ctx, FileRef, Parser, add_bucket, clean_title, iter_wanted, json_line, list_files,
                     looks_synthetic, parse_ts, project_of, text_of)

CWD_RX = re.compile(rb'"cwd":"((?:[^"\\]|\\.)*)"')
TS_RX = re.compile(rb'"timestamp":"([^"]+)"')


class ClaudeParser(Parser):
    name = "claude-code"
    version = 1

    def new_state(self) -> dict:
        return {"tin": 0, "tout": 0, "tcr": 0, "tcw": 0, "_ids": []}

    def feed(self, st: dict, line: bytes) -> None:
        if "cwd" not in st:
            m = CWD_RX.search(line)
            if m:
                st["cwd"] = json.loads(b'"' + m.group(1) + b'"')
        if "started" not in st:
            m = TS_RX.search(line)
            if m:
                st["started"] = parse_ts(m.group(1).decode())
        if b'"assistant"' in line and b'"usage"' in line:
            o = json_line(line)
            if not isinstance(o, dict) or o.get("type") != "assistant":
                return
            msg = o.get("message") if isinstance(o.get("message"), dict) else {}
            u = msg.get("usage")
            if not isinstance(u, dict):
                return
            key = f"{msg.get('id')}:{o.get('requestId')}"
            if msg.get("id") and key in st["_ids"]:
                return
            st["_ids"] = (st["_ids"] + [key])[-16:]  # repeats are adjacent (one line per content block)
            vals = [int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                    int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)]
            model = msg.get("model") if isinstance(msg.get("model"), str) else None
            if model == "<synthetic>":
                model = None
            if model:
                st["model"] = model
            if not any(vals):
                return
            st["tin"] += vals[0]
            st["tout"] += vals[1]
            st["tcr"] += vals[2]
            st["tcw"] += vals[3]
            ts = parse_ts(o.get("timestamp"))
            if ts:
                st["last"] = max(st.get("last") or 0, ts)
            add_bucket(st, ts, model or st.get("model"), vals)
        elif b'"custom-title"' in line or b'"ai-title"' in line:
            o = json_line(line)
            if isinstance(o, dict):
                if o.get("type") == "custom-title" and isinstance(o.get("customTitle"), str):
                    st["custom_title"] = clean_title(o["customTitle"])
                elif o.get("type") == "ai-title" and isinstance(o.get("aiTitle"), str):
                    st["ai_title"] = clean_title(o["aiTitle"])
        elif "title" not in st and b'"type":"user"' in line:
            o = json_line(line)
            if not isinstance(o, dict) or o.get("type") != "user" or o.get("isMeta") or o.get("isSidechain"):
                return
            msg = o.get("message") if isinstance(o.get("message"), dict) else {}
            t = text_of(msg.get("content"))
            if t and not looks_synthetic(t):
                st["title"] = clean_title(t)


PARSER = ClaudeParser()


class ClaudeCode(Adapter):
    name = "claude-code"
    binaries = ("claude",)
    process_patterns = (r"(^|/)claude$", r"@anthropic-ai/claude-code/cli\.m?js$", r"(^|/)claude-code/cli\.m?js$")

    def default_roots(self) -> list[Path]:
        env = os.environ.get("CLAUDE_CONFIG_DIR")
        if env:
            return [Path(os.path.expanduser(p.strip())) for p in env.split(",") if p.strip()]
        home = Path.home()
        return [home / ".claude", home / ".config" / "claude"]

    def is_root(self, p: Path) -> bool:
        proj = p / "projects"
        try:
            return proj.is_dir() and any(d.is_dir() and d.name.startswith("-") for d in proj.iterdir())
        except OSError:
            return False

    def roots(self, cfg: dict | None = None) -> list[Path]:
        return [r for r in super().roots(cfg) if (r / "projects").is_dir()]

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "projects", ".jsonl", max_depth=4)
        return out

    @staticmethod
    def group_key(path: str) -> str:
        """projects/<proj>/<sid>.jsonl -> that path minus suffix; subagent files -> their parent's."""
        p = Path(path)
        parts = p.parts
        if "projects" in parts:
            i = len(parts) - 1 - parts[::-1].index("projects")
            rel = parts[i + 1:]
            if len(rel) >= 3:  # <proj>/<sid>/.../<file>
                return str(Path(*parts[: i + 3]))
        return str(p.with_suffix(""))

    def session_keys(self, files: list[FileRef]) -> set[str]:
        return {self.group_key(f.path) for f in files}

    def scan(self, ctx: Ctx) -> list[tuple[SessionInfo, dict]]:
        files = self.files(self.roots(ctx.cfg))
        groups: dict[str, list[FileRef]] = {}
        for f in files:
            groups.setdefault(self.group_key(f.path), []).append(f)
        out = []
        for key, refs in groups.items():
            if not any(True for _ in iter_wanted(ctx, refs)):
                continue
            main = key + ".jsonl"
            sid = os.path.basename(key)
            info = SessionInfo(harness=self.name, id=sid)
            buckets: dict = {}
            titles: dict = {}
            mtime = 0.0
            for ref in sorted(refs, key=lambda r: (r.path != main, r.path)):
                st = ctx.index.state(ref, PARSER)
                mtime = max(mtime, ref.mtime)
                is_main = ref.path == main
                if is_main or info.path is None:
                    info.path = ref.path
                if is_main or not info.cwd:
                    info.cwd = st.get("cwd") or info.cwd
                if st.get("started") and (info.started is None or st["started"] < info.started):
                    info.started = st["started"]
                if is_main:
                    titles = {k: st.get(k) for k in ("custom_title", "ai_title", "title")}
                    info.model = st.get("model") or info.model
                else:
                    info.model = info.model or st.get("model")
                info.tokens_in += st.get("tin", 0)
                info.tokens_out += st.get("tout", 0)
                info.tokens_cache += st.get("tcr", 0) + st.get("tcw", 0)
                for h, models in st.get("h", {}).items():
                    dst = buckets.setdefault(h, {})
                    for m, row in models.items():
                        cur = dst.setdefault(m, [0] * len(row))
                        for i, v in enumerate(row):
                            if i < len(cur):
                                cur[i] += v
            info.title = titles.get("custom_title") or titles.get("ai_title") or titles.get("title")
            info.last_active = mtime or None
            info.project = project_of(info.cwd)
            out.append((info, buckets))
        ctx.index.forget_missing([str(r / "projects") for r in self.roots(ctx.cfg)], files)
        return out

    def limits(self, cfg: dict | None = None) -> list[LimitInfo]:
        from . import statusline
        return statusline.limits()


ADAPTER = ClaudeCode()
