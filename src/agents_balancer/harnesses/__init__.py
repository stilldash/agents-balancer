"""Agent harness discovery: sessions on disk, live processes, usage and limits.

Public API (docs/architecture.md): detect(), sessions(cfg, since_s, live_only), limits(cfg), usage(cfg, since_s).
"""
from __future__ import annotations

from .base import LimitInfo, SessionInfo


def detect() -> list[dict]:
    return []


def sessions(cfg: dict, since_s: float = 7 * 86400, live_only: bool = False) -> list[SessionInfo]:
    return []


def limits(cfg: dict) -> list[LimitInfo]:
    return []


def usage(cfg: dict, since_s: float = 86400) -> dict:
    return {}


__all__ = ["SessionInfo", "LimitInfo", "detect", "sessions", "limits", "usage"]
