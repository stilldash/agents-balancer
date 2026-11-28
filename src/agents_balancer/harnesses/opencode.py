"""OpenCode (experimental): $XDG_DATA_HOME/opencode (default ~/.local/share/opencode) storage/.

Documented layout: storage/session/<projectID>/<sessionID>.json {id, title, directory, time:{created,
updated}} and storage/message/<sessionID>/<messageID>.json {role, modelID, tokens:{input, output,
reasoning, cache:{read, write}}, cost, time:{created}}. Not verified on a real install; unknown
shapes are skipped.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .adapter import Adapter
from .base import SessionInfo
from .common import Ctx, FileRef, add_bucket, clean_title, list_files, parse_ts, project_of


def _load(path: str):
    try:
        with open(path, "rb") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _n(v) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def message_stats(msg_dir: str) -> dict:
    st: dict = {"tin": 0, "tout": 0, "tcr": 0, "tcw": 0}
    for ref in list_files(msg_dir, ".json", max_depth=1):
        m = _load(ref.path)
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        tok = m.get("tokens") if isinstance(m.get("tokens"), dict) else {}
        cache = tok.get("cache") if isinstance(tok.get("cache"), dict) else {}
        vals = [_n(tok.get("input")), _n(tok.get("output")) + _n(tok.get("reasoning")),
                _n(cache.get("read")), _n(cache.get("write"))]
        model = m.get("modelID") if isinstance(m.get("modelID"), str) else None
        if model:
            st["model"] = model
        t = m.get("time") if isinstance(m.get("time"), dict) else {}
        ts = parse_ts(t.get("created"))
        if ts:
            st["last"] = max(st.get("last") or 0, ts)
        st["tin"] += vals[0]
        st["tout"] += vals[1]
        st["tcr"] += vals[2]
        st["tcw"] += vals[3]
        add_bucket(st, ts, model, vals)
    return st


class OpenCode(Adapter):
    name = "opencode"
    experimental = True
    binaries = ("opencode",)
    process_patterns = (r"(^|/)opencode$", r"opencode-ai/", r"(^|/)opencode-[a-z0-9-]+/bin/opencode$")

    def default_roots(self) -> list[Path]:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        return [Path(base) / "opencode"]

    def is_root(self, p: Path) -> bool:
        return (p / "storage" / "session").is_dir()

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "storage" / "session", ".json", max_depth=2)
        return out

    def scan(self, ctx: Ctx) -> list[tuple[SessionInfo, dict]]:
        out = []
        for root in self.roots(ctx.cfg):
            for ref in self.files([root]):
                msg_dir = root / "storage" / "message" / Path(ref.path).stem
                try:
                    dst = msg_dir.stat()
                    dref = FileRef(str(msg_dir), dst.st_mtime, len(os.listdir(msg_dir)))
                except OSError:
                    dref = None
                newest = max(ref.mtime, dref.mtime if dref else 0)
                if newest < ctx.since_ts and Path(ref.path).stem not in ctx.force_ids:
                    continue
                meta = ctx.index.computed(ref, "opencode-session/1", lambda p=ref.path: _load(p) or {})
                if not isinstance(meta, dict):
                    continue
                st = ctx.index.computed(dref, "opencode-messages/1", lambda d=str(msg_dir): message_stats(d)) if dref else {}
                t = meta.get("time") if isinstance(meta.get("time"), dict) else {}
                cwd = meta.get("directory") if isinstance(meta.get("directory"), str) else None
                s = SessionInfo(harness=self.name, id=str(meta.get("id") or Path(ref.path).stem), cwd=cwd,
                                project=project_of(cwd), title=clean_title(meta.get("title")),
                                started=parse_ts(t.get("created")),
                                last_active=max(parse_ts(t.get("updated")) or 0, st.get("last") or 0, newest) or None,
                                model=st.get("model"), tokens_in=st.get("tin", 0), tokens_out=st.get("tout", 0),
                                tokens_cache=st.get("tcr", 0) + st.get("tcw", 0), path=ref.path)
                out.append((s, st.get("h", {})))
        return out


ADAPTER = OpenCode()
