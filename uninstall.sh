#!/bin/sh
# Reverse ./install.sh. Removed files go to the Trash, never rm.
# Same env overrides as install.sh.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd -P)"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
CLAUDE_SETTINGS="${CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
PI_EXT_DIR="${PI_EXT_DIR:-$HOME/.pi/agent/extensions}"
LABEL="${NIGHTSHIFT_LABEL:-dev.nightshift.watchdog}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

to_trash() {
  [ -e "$1" ] || [ -L "$1" ] || return 0
  if command -v trash >/dev/null 2>&1; then trash "$1"; else
    mkdir -p "$HOME/.Trash"; mv "$1" "$HOME/.Trash/$(basename "$1").$(date +%s)"; fi
  echo "  trashed $1"
}

echo "nightshift uninstall"
# stopping the watchdog resumes anything it had paused (it does that on SIGTERM)
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "  watchdog: unloaded $LABEL" || true
to_trash "$PLIST"
[ -f "$CLAUDE_SETTINGS" ] && python3 "$HERE/integrations/claude/settings_merge.py" uninstall "$CLAUDE_SETTINGS"
[ -L "$PI_EXT_DIR/nightshift.ts" ] && to_trash "$PI_EXT_DIR/nightshift.ts"
[ -L "$BIN_DIR/nightshift" ] && to_trash "$BIN_DIR/nightshift"
echo "done (config and state in ~/.config/nightshift and ~/.local/state/nightshift are kept)"
