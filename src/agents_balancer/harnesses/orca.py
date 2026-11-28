"""Orca: a desktop app that runs pi with the same agent dir, so its sessions are pi sessions.

detect() finds the app; live.py tags pi sessions whose process has an Orca ancestor as "orca".
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .adapter import Adapter

# Matched against the commands of a live pi process's ancestors.
ANCESTOR_RX = re.compile(r"Orca\.app/|Orca Agents\.app/|/orca/daemon-host/|(^|/)orca-provider-exec( |$)")
APP_RX = re.compile(r"Orca\.app/Contents/MacOS/Orca( |$)|(^|/)orca( |$)")


class Orca(Adapter):
    name = "orca"

    def app_paths(self) -> list[Path]:
        if sys.platform == "darwin":
            return [Path("/Applications/Orca.app"), Path.home() / "Applications" / "Orca.app"]
        return [Path("/opt/Orca"), Path("/usr/lib/orca-app"), Path.home() / ".local" / "share" / "orca-app"]

    def default_roots(self) -> list[Path]:
        if sys.platform == "darwin":
            return [Path.home() / "Library" / "Application Support" / "orca"]
        return [Path.home() / ".config" / "orca"]

    def detect(self, cfg: dict | None = None, procs: dict | None = None) -> dict:
        app = next((str(p) for p in self.app_paths() if p.exists()), None)
        running = False
        if procs is None:
            try:
                from .. import metrics
                procs = metrics.process_table()
            except Exception:
                procs = {}
        running = any(APP_RX.search(p.command or "") for p in procs.values())
        roots = [str(r) for r in self.roots(cfg)]
        return {"name": self.name, "installed": bool(app or running), "data_dirs": roots, "binary": None,
                "app": app, "running": running, "sessions_count": 0, "experimental": False,
                "note": "sessions are stored by pi; live ones with an Orca parent are tagged orca"}


ADAPTER = Orca()
