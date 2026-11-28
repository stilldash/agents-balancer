#!/bin/sh
# agents-balancer installer (macOS). Idempotent; ./uninstall.sh reverses every step.
#
#   ./install.sh                 CLI + Claude Code hooks + pi extension + watchdog (dry-run)
#   ./install.sh --enforce       same, watchdog really pauses/kills
#   ./install.sh --only claude,pi,watchdog,cli
#   ./install.sh --print         show what would change, change nothing
#
# Env overrides (used by the tests): AGENTS_BALANCER_LABEL, CLAUDE_SETTINGS, PI_EXT_DIR, BIN_DIR.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd -P)"
ONLY="cli,claude,pi,watchdog"
ENFORCE=0
PRINT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --enforce) ENFORCE=1 ;;
    --only) shift; ONLY="cli,$1" ;;
    --print) PRINT=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
has() { case ",$ONLY," in *",$1,"*) return 0 ;; *) return 1 ;; esac; }
say() { printf '  %s\n' "$*"; }
run() { if [ "$PRINT" = 1 ]; then say "would: $*"; else "$@"; fi; }

BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
BIN="$BIN_DIR/agents-balancer"
CONF_DIR="$HOME/.config/agents-balancer"
STATE_DIR="$HOME/.local/state/agents-balancer"
CLAUDE_SETTINGS="${CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
PI_EXT_DIR="${PI_EXT_DIR:-$HOME/.pi/agent/extensions}"
LABEL="${AGENTS_BALANCER_LABEL:-dev.agents-balancer.watchdog}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "python3 (3.11+) is required" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "python 3.11+ is required" >&2; exit 1; }

echo "agents-balancer install ($ONLY)"
if has cli; then
  run mkdir -p "$BIN_DIR" "$CONF_DIR" "$STATE_DIR"
  run ln -sf "$HERE/bin/agents-balancer" "$BIN"
  say "cli: $BIN -> $HERE/bin/agents-balancer"
  if [ ! -f "$CONF_DIR/config.toml" ]; then
    run cp "$HERE/config.example.toml" "$CONF_DIR/config.toml"
    say "config: $CONF_DIR/config.toml (from config.example.toml)"
  fi
  case ":$PATH:" in *":$BIN_DIR:"*) ;; *) say "note: add $BIN_DIR to PATH to use 'agents-balancer' by name" ;; esac
fi

if has claude; then
  if [ "$PRINT" = 1 ]; then say "would: add agents-balancer hooks to $CLAUDE_SETTINGS (backup .bak-agents-balancer)"; else
    "$PY" "$HERE/integrations/claude/settings_merge.py" install "$CLAUDE_SETTINGS" "$BIN hook claude"
  fi
fi

if has pi; then
  run mkdir -p "$PI_EXT_DIR"
  run ln -sf "$HERE/integrations/pi/agents-balancer.ts" "$PI_EXT_DIR/agents-balancer.ts"
  say "pi: $PI_EXT_DIR/agents-balancer.ts (Orca's pi uses the same directory; /reload in open sessions)"
fi

if has watchdog; then
  MODE_ARG="<string>--dry-run</string>"
  [ "$ENFORCE" = 1 ] && MODE_ARG="<string>--enforce</string>"
  if [ "$PRINT" = 1 ]; then say "would: write $PLIST and load it with launchctl"; else
    mkdir -p "$(dirname "$PLIST")" "$STATE_DIR"
    sed -e "s|@LABEL@|$LABEL|" -e "s|@BIN@|$BIN|" -e "s|@MODE_ARG@|$MODE_ARG|" -e "s|@LOG@|$STATE_DIR/watchdog.log|" -e "s|@STATE@|$STATE_DIR|" -e "s|@CONF@|$CONF_DIR/config.toml|" \
      "$HERE/integrations/launchd/watchdog.plist.in" > "$PLIST"
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    say "watchdog: launchd agent $LABEL ($( [ "$ENFORCE" = 1 ] && echo enforce || echo dry-run )), log $STATE_DIR/watchdog.log"
  fi
fi
echo "done. Check with: agents-balancer status"
