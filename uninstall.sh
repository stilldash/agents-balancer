#!/bin/sh
# Reverse ./install.sh. Removed files go to the trash, never rm. Same env overrides as install.sh.
# The work is done by `agents-balancer uninstall`; this wrapper also removes the checkout's CLI symlink.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd -P)"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "python3 (3.11+) is required" >&2; exit 1; }

PYTHONPATH="$HERE/src${PYTHONPATH:+:$PYTHONPATH}" "$PY" -m agents_balancer uninstall "$@"
case " $* " in *" --print "*) exit 0 ;; esac
if [ -L "$BIN_DIR/agents-balancer" ]; then
  PYTHONPATH="$HERE/src${PYTHONPATH:+:$PYTHONPATH}" "$PY" -c \
    'import sys; from pathlib import Path; from agents_balancer.service import to_trash; to_trash(Path(sys.argv[1]))' \
    "$BIN_DIR/agents-balancer"
fi
