"""Desktop notifications. While the desktop app runs, it shows them as itself (one permission, under
the app's name); otherwise macOS gets them through osascript.

The app's backend writes <home>/app.json with its pid; any process (hooks included) that wants to
notify appends a line to <home>/notify.jsonl, and the app takes them from /api/tray.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from . import config as cfgmod


def _marker():
    return cfgmod.home() / "app.json"


def _spool():
    return cfgmod.home() / "notify.jsonl"


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import psutil  # type: ignore
            return psutil.pid_exists(pid)
        except ImportError:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def app_running() -> bool:
    try:
        return _alive(int(json.loads(_marker().read_text(encoding="utf-8")).get("pid") or 0))
    except (OSError, ValueError, AttributeError):
        return False


def mark_app(on: bool) -> None:
    """Called by `app-server`: from now on notifications go through the app."""
    p = _marker()
    try:
        if on:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"pid": os.getpid(), "since": time.time()}), encoding="utf-8")
        elif p.exists() and json.loads(p.read_text(encoding="utf-8")).get("pid") == os.getpid():
            p.unlink()
    except (OSError, ValueError):
        pass


def notify(title: str, text: str) -> None:
    """Best effort; never blocks or raises."""
    if os.environ.get("AGENTS_BALANCER_NO_NOTIFY"):
        return
    if app_running():
        try:
            with open(_spool(), "a", encoding="utf-8") as f:
                f.write(json.dumps({"title": title, "text": text, "t": time.time()}) + "\n")
            return
        except OSError:
            pass
    if sys.platform != "darwin":
        return
    script = f"display notification {json.dumps(text)} with title {json.dumps(title)}"
    try:
        subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def take() -> list[dict]:
    """The waiting notifications, oldest first; each is returned once. Stale ones (over 10 min) are dropped."""
    p = _spool()
    tmp = p.with_suffix(f".{os.getpid()}.taking")
    try:
        os.replace(p, tmp)
    except OSError:
        return []
    out = []
    try:
        for line in tmp.read_text(encoding="utf-8").splitlines():
            try:
                n = json.loads(line)
            except ValueError:
                continue
            if time.time() - float(n.get("t") or 0) < 600:
                out.append({"title": str(n.get("title") or "Agents Balancer"), "text": str(n.get("text") or "")})
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return out[-5:]
