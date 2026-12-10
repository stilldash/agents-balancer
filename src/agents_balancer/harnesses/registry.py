"""All known harness adapters, in display order."""
from __future__ import annotations

from .adapter import Adapter
from . import aider, antigravity, claude_code, codex, cursor, gemini, opencode, orca, pi

ADAPTERS: list[Adapter] = [claude_code.ADAPTER, codex.ADAPTER, antigravity.ADAPTER, pi.ADAPTER,
                           orca.ADAPTER, opencode.ADAPTER, gemini.ADAPTER, cursor.ADAPTER, aider.ADAPTER]


def get(name: str) -> Adapter | None:
    return next((a for a in ADAPTERS if a.name == name), None)
