"""Adapter base class: one subclass per harness (agent tool)."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Iterator

from .base import LimitInfo, SessionInfo
from .common import Ctx, FileRef, Index


class Adapter:
    name = "base"
    experimental = False
    binaries: tuple[str, ...] = ()
    # Regexes matched against a process's program path (argv0, or the script for node/bun/python).
    process_patterns: tuple[str, ...] = ()

    # ---- locations ----
    def default_roots(self) -> list[Path]:
        return []

    def is_root(self, p: Path) -> bool:
        """Does this directory look like a session store of this harness? (for extra/deep roots)"""
        return False

    def roots(self, cfg: dict | None = None) -> list[Path]:
        out: list[Path] = []
        seen: set[str] = set()
        cands = list(self.default_roots())
        if cfg is not None:
            cands += [r for r in Ctx(cfg, Index(None), 0).extra_roots() if self.is_root(r)]
        for r in cands:
            try:
                key = str(r.resolve())
            except OSError:
                key = str(r)
            if key not in seen and r.is_dir():
                seen.add(key)
                out.append(r)
        return out

    def files(self, roots: list[Path]) -> list[FileRef]:
        return []

    def binary(self) -> str | None:
        for b in self.binaries:
            p = shutil.which(b)
            if p:
                return p
        return None

    # ---- API ----
    def detect(self, cfg: dict | None = None) -> dict:
        roots = self.roots(cfg)
        binary = self.binary()
        try:
            count = len(self.session_keys(self.files(roots)))
        except Exception:
            count = 0
        return {"name": self.name, "installed": bool(roots or binary), "data_dirs": [str(r) for r in roots],
                "binary": binary, "sessions_count": count, "experimental": self.experimental}

    def session_keys(self, files: list[FileRef]) -> set[str]:
        return {f.path for f in files}

    def scan(self, ctx: Ctx) -> list[tuple[SessionInfo, dict]]:
        """(session, hourly buckets {hour_epoch: {model: [in, out, cache_read, cache_write]}})."""
        return []

    def iter_sessions(self, since_ts: float, cfg: dict | None = None, index: Index | None = None) -> Iterator[SessionInfo]:
        ctx = Ctx(cfg or {}, index or Index(None), since_ts)
        for s, _ in self.scan(ctx):
            yield s

    def limits(self, cfg: dict | None = None) -> list[LimitInfo]:
        return []


def env_path(var: str) -> Path | None:
    v = os.environ.get(var)
    return Path(os.path.expanduser(v)) if v else None


def now() -> float:
    return time.time()
