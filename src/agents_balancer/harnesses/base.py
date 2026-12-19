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
    live: bool = False
    pids: list[int] = field(default_factory=list)
    cpu_pct: float = 0.0
    mem_mb: float = 0.0
    heavy: list[str] = field(default_factory=list)
    heavy_procs: list[dict] = field(default_factory=list)
    shared_mem: bool = False
    path: str | None = None
    priority: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)
