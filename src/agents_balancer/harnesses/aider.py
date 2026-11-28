"""Aider (experimental): `.aider.chat.history.md` inside each project.

There is no central store, so only known project dirs are checked (cwds of other sessions, live
aider processes, extra roots); nothing is crawled. Each history file becomes one session: the last
"# aider chat started at ..." block gives the start time, its first "#### " line the title and its
"> Tokens: X sent, Y received" lines the token counts.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from .adapter import Adapter
from .base import SessionInfo
from .common import Ctx, FileRef, clean_title, project_of

HISTORY = ".aider.chat.history.md"
TAIL_BYTES = 256 * 1024
START_RX = re.compile(r"^# aider chat started at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", re.M)
TOKENS_RX = re.compile(r"^> Tokens: ([\d.]+)(k?) sent(?:, ([\d.]+)(k?) cache write)?(?:, ([\d.]+)(k?) cache hit)?, "
                       r"([\d.]+)(k?) received", re.M)


def _k(n: str, k: str) -> int:
    return int(float(n) * (1000 if k else 1)) if n else 0


def history_stats(path: str) -> dict:
    import time
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size > TAIL_BYTES:
            f.seek(size - TAIL_BYTES)
        text = f.read().decode("utf-8", "replace")
    starts = list(START_RX.finditer(text))
    block = text[starts[-1].start():] if starts else text
    st: dict = {}
    if starts:
        try:
            st["started"] = time.mktime(time.strptime(starts[-1].group(1), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            pass
    for line in block.splitlines():
        if line.startswith("#### ") and line[5:].strip():
            st["title"] = clean_title(line[5:])
            break
    tin = tout = tc = 0
    for m in TOKENS_RX.finditer(block):
        tin += _k(m.group(1), m.group(2))
        tc += _k(m.group(3), m.group(4)) + _k(m.group(5), m.group(6))
        tout += _k(m.group(7), m.group(8))
    st.update(tin=tin, tout=tout, tcache=tc)
    return st


class Aider(Adapter):
    name = "aider"
    experimental = True
    binaries = ("aider",)
    process_patterns = (r"(^|/)aider$",)

    def default_roots(self) -> list[Path]:
        return [Path.home()]

    def roots(self, cfg: dict | None = None) -> list[Path]:
        return []  # no central store

    def detect(self, cfg: dict | None = None) -> dict:
        d = super().detect(cfg)
        d["note"] = "history files live in each project; only known project dirs are checked"
        d["sessions_count"] = None
        return d

    def scan(self, ctx: Ctx) -> list[tuple[SessionInfo, dict]]:
        out = []
        dirs = set(ctx.hint_dirs) | {str(r) for r in ctx.extra_roots()}
        for d in sorted(dirs):
            p = os.path.join(d, HISTORY)
            try:
                st_ = os.stat(p)
            except OSError:
                continue
            ref = FileRef(p, st_.st_mtime, st_.st_size)
            if not ctx.wanted(ref):
                continue
            st = ctx.index.computed(ref, "aider-history/1", lambda p=p: history_stats(p))
            out.append((SessionInfo(harness=self.name, id="aider-" + hashlib.md5(p.encode()).hexdigest()[:12], cwd=d,
                                    project=project_of(d), title=st.get("title"), started=st.get("started"),
                                    last_active=ref.mtime, tokens_in=st.get("tin", 0), tokens_out=st.get("tout", 0),
                                    tokens_cache=st.get("tcache", 0), path=p), {}))
        return out


ADAPTER = Aider()
