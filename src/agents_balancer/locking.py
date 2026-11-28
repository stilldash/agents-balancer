"""Exclusive inter-process file lock: `fcntl.flock` on POSIX, `msvcrt.locking` on Windows.

    with locked(path):
        ...  # only one process at a time gets here

The lock file is created if needed and never removed (removing it would race with other lockers).
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":  # pragma: no cover - exercised on Windows only
    import msvcrt

    def _lock(f) -> None:
        # msvcrt.locking locks bytes from the current position; LK_NBLCK fails at once when the byte is
        # held elsewhere (LK_LOCK only retries for ~10 s, then raises), so poll until we get it.
        while True:
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                time.sleep(0.02)

    def _unlock(f) -> None:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _lock(f) -> None:
        fcntl.flock(f, fcntl.LOCK_EX)

    def _unlock(f) -> None:
        fcntl.flock(f, fcntl.LOCK_UN)


@contextmanager
def locked(path: str | os.PathLike):
    """Hold an exclusive lock on `path` for the duration of the block. Yields the open lock file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        _lock(f)
        try:
            yield f
        finally:
            _unlock(f)
