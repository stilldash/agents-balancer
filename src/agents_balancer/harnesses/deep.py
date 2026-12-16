"""Explicit disk scan for session stores in non-default places (CLAUDE_CONFIG_DIR copies, other
CODEX_HOMEs, ...). Never runs automatically: `agents-balancer harnesses --deep`.
Found roots can be made permanent with `[harnesses] extra_roots = [...]` in the config.
"""
from __future__ import annotations

import os
from collections import deque
from pathlib import Path

SKIP_NAMES = {"node_modules", ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "site-packages",
              ".Trash", ".npm", ".cargo", ".rustup", ".gradle", ".m2", "Pods", "DerivedData", ".tox",
              ".mypy_cache", ".pytest_cache", "dist-packages", ".pnpm-store", ".yarn", "bower_components"}
SKIP_REL = {"Library/Caches", "Library/Containers", "Library/Group Containers", "Library/Developer",
            "Library/Metadata", "Library/Mail", "Library/Photos", ".cache", "go/pkg"}
# A child with one of these names is what makes a directory worth checking with is_root().
MARKERS = {"projects", "sessions", "storage", "tmp", "chats", "archived_sessions", "memories", "skills"}


def deep_scan(roots: list[str | Path] | None = None, max_dirs: int = 50_000, adapters=None,
              stats: dict | None = None) -> list[dict]:
    """Breadth-first walk of `roots` (default: the home dir) for at most `max_dirs` directories."""
    from .adapter import Adapter
    from .registry import ADAPTERS
    adapters = [a for a in (adapters or ADAPTERS) if type(a).is_root is not Adapter.is_root]
    roots = [Path(os.path.expanduser(str(r))) for r in (roots or [Path.home()])]
    defaults: dict[str, set[str]] = {}
    for a in adapters:
        defaults[a.name] = {os.path.realpath(r) for r in a.default_roots()}
    found: list[dict] = []
    visited = 0
    for root in roots:
        queue = deque([root])
        while queue and visited < max_dirs:
            d = queue.popleft()
            visited += 1
            try:
                with os.scandir(d) as it:
                    children = [e for e in it if e.is_dir(follow_symlinks=False)]
            except OSError:
                continue
            names = {e.name for e in children}
            hits = []
            if names & MARKERS:
                for a in adapters:
                    try:
                        if a.is_root(d):
                            hits.append(a)
                    except OSError:
                        continue
            for a in hits:
                real = os.path.realpath(d)
                found.append({"harness": a.name, "root": str(d), "default": real in defaults.get(a.name, set())})
            if hits:
                continue  # do not descend into a session store
            if names & {"bin", "lib", "Scripts"} and os.path.exists(os.path.join(d, "pyvenv.cfg")):
                continue  # a virtualenv
            for e in children:
                if e.name in SKIP_NAMES or e.name.endswith((".photoslibrary", ".app", ".bundle", ".framework")):
                    continue
                rel = os.path.relpath(e.path, root)
                if rel in SKIP_REL:
                    continue
                queue.append(Path(e.path))
    if stats is not None:
        stats.update(dirs=visited, truncated=visited >= max_dirs)
    return found
