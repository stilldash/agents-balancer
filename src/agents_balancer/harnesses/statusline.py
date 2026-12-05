"""`agents-balancer statusline`: compatibility pass-through for old Claude Code status line setups.

Older versions put `agents-balancer statusline --chain '<user command>'` in Claude Code's statusLine
to read subscription limits. That is gone; installing the Claude integration again puts the user's
own command back. Until then this only runs the chained command with the same stdin and prints its
output. It must stay fast and must never fail.
"""
from __future__ import annotations

import os
import subprocess
import sys


def run(cfg: dict, stdin=None, stdout=None, chain: str | None = None) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout
    try:
        raw = stdin.read()
    except Exception:
        raw = b""
    h = cfg.get("harnesses") if isinstance(cfg.get("harnesses"), dict) else {}
    cc = h.get("claude-code") if isinstance(h.get("claude-code"), dict) else {}
    chain = chain or cc.get("statusline_chain")  # older manual setups kept the command in the config
    if not (isinstance(chain, str) and chain.strip()):
        return 0
    try:
        r = subprocess.run(chain, shell=True, input=raw, capture_output=True, timeout=10,
                           env=dict(os.environ, AGENTS_BALANCER_STATUSLINE="1"))
        stdout.write(r.stdout.decode("utf-8", "replace"))
        stdout.flush()
    except Exception:
        pass
    return 0
