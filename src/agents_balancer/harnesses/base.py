"""Shared data model for agent harnesses (see docs/architecture.md)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class SessionInfo:
    harness: str
    id: str
    cwd: str | None = None
    project: str | None = None
    title: str | None = None
    started: float | None = None
    last_active: float | None = None
    model: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cache: int = 0
    live: bool = False
    pids: list[int] = field(default_factory=list)
    cpu_pct: float = 0.0
    mem_mb: float = 0.0
    heavy: list[str] = field(default_factory=list)
    path: str | None = None
    priority: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class LimitInfo:
    harness: str
    name: str
    used_pct: float | None
    resets_at: float | None
    window_minutes: int | None
    plan: str | None
    source: str
    observed_at: float

    def to_dict(self) -> dict:
        return asdict(self)
