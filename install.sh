#!/bin/sh
# agents-balancer installer for a source checkout (macOS, Linux). Idempotent; ./uninstall.sh reverses it.
# The work is done by `agents-balancer install` (also works on Windows: `python -m agents_balancer install`);
# this wrapper only adds the checkout's CLI symlink and the example config.
#
#   ./install.sh                 CLI + Claude Code hooks + pi extension + watchdog service (dry-run)
#   ./install.sh --enforce       same, watchdog really pauses/kills
#   ./install.sh --only claude,pi,service   (cli is always installed; "watchdog" = "service")
#   ./install.sh --with-tray     also start the tray icon at login
#   ./install.sh --print         show what would change, change nothing
#
# Env overrides (used by the tests): AGENTS_BALANCER_LABEL, CLAUDE_SETTINGS, PI_EXT_DIR, BIN_DIR.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd -P)"
PRINT=0
for a in "$@"; do
  case "$a" in
    --print) PRINT=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
  esac
done
say() { printf '  %s\n' "$*"; }
run() { if [ "$PRINT" = 1 ]; then say "would: $*"; else "$@"; fi; }

BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
BIN="$BIN_DIR/agents-balancer"
CONF_DIR="$HOME/.config/agents-balancer"
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "python3 (3.11+) is required" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "python 3.11+ is required" >&2; exit 1; }

run mkdir -p "$BIN_DIR" "$CONF_DIR"
run ln -sf "$HERE/bin/agents-balancer" "$BIN"
say "cli: $BIN -> $HERE/bin/agents-balancer"
if [ ! -f "$CONF_DIR/config.toml" ]; then
  run cp "$HERE/config.example.toml" "$CONF_DIR/config.toml"
  say "config: $CONF_DIR/config.toml (from config.example.toml)"
fi
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) say "note: add $BIN_DIR to PATH to use 'agents-balancer' by name" ;; esac

# BIN_DIR first on PATH so hooks and the service use the checkout's launcher
PATH="$BIN_DIR:$PATH" PYTHONPATH="$HERE/src${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m agents_balancer install "$@"
