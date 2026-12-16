"""All known harness adapters, in display order."""
from __future__ import annotations

from .adapter import Adapter
from . import aider, antigravity, claude_code, codex, cursor, gemini, hermes, kimi, opencode, orca, pi, qwen, zai

ADAPTERS: list[Adapter] = [claude_code.ADAPTER, codex.ADAPTER, antigravity.ADAPTER, pi.ADAPTER,
                           orca.ADAPTER, opencode.ADAPTER, gemini.ADAPTER, cursor.ADAPTER,
                           hermes.ADAPTER, kimi.ADAPTER, qwen.ADAPTER, zai.ADAPTER, aider.ADAPTER]


def get(name: str) -> Adapter | None:
    return next((a for a in ADAPTERS if a.name == name), None)
