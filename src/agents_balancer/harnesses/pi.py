"""pi coding agent: $PI_CODING_AGENT_DIR (default ~/.pi/agent) sessions/<escaped-cwd>/<iso>_<id>.jsonl.

First line: {"type":"session","version","id","timestamp","cwd"}. Assistant messages:
{"type":"message","message":{"role":"assistant","provider","model","usage":{"input","output",
"cacheRead","cacheWrite","totalTokens","cost":{"total"}}}}. "session_info" lines carry a name.
Older or future headers are read defensively: any field may be missing.
"""
from __future__ import annotations

import os
from pathlib import Path

from .adapter import Adapter
from .base import SessionInfo
from .common import (Ctx, FileRef, Parser, add_bucket, clean_title, iter_wanted, json_line, list_files,
                     looks_synthetic, parse_ts, project_of, text_of, UUID_RX)


def _num(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


class PiParser(Parser):
    name = "pi"
    version = 1

    def new_state(self) -> dict:
        return {"tin": 0, "tout": 0, "tcr": 0, "tcw": 0, "cost": 0.0}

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
        usage = None
        model = None
        if t == "message" and isinstance(o.get("message"), dict):
            msg = o["message"]
            role = msg.get("role")
            if role == "assistant":
                usage = msg.get("usage")
                model = msg.get("model") if isinstance(msg.get("model"), str) else None
                if model:
                    st["model"] = model
            elif role == "user" and "title" not in st:
                txt = text_of(msg.get("content"))
                if txt and not looks_synthetic(txt):
                    st["title"] = clean_title(txt)
        elif t == "compaction":
            usage = o.get("usage")
        if isinstance(usage, dict):
            vals = [int(_num(usage.get("input"))), int(_num(usage.get("output"))),
                    int(_num(usage.get("cacheRead"))), int(_num(usage.get("cacheWrite")))]
            cost = usage.get("cost")
            c = _num(cost.get("total")) if isinstance(cost, dict) else _num(cost)
            st["tin"] += vals[0]
            st["tout"] += vals[1]
            st["tcr"] += vals[2]
            st["tcw"] += vals[3]
            st["cost"] = round(st.get("cost", 0.0) + c, 6)
            add_bucket(st, ts, model or st.get("model"), vals + [c])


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

    def scan(self, ctx: Ctx) -> list[tuple[SessionInfo, dict]]:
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
                            tokens_in=st.get("tin", 0), tokens_out=st.get("tout", 0),
                            tokens_cache=st.get("tcr", 0) + st.get("tcw", 0), path=ref.path)
            out.append((s, st.get("h", {})))
        ctx.index.forget_missing([str(r / "sessions") for r in roots], files)
        return out


ADAPTER = Pi()
