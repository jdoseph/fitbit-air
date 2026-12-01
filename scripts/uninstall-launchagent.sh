#!/usr/bin/env bash
# Stop and remove the Fitbit Air LaunchAgent. Leaves the env file (token), database
# and backups intact.
set -euo pipefail

LABEL="com.jdoseph.fitbitair.server"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [[ "$(uname -s)" == "Darwin" ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
  echo "Unloaded LaunchAgent $LABEL (if it was loaded)."
fi

if [[ -e "$PLIST" ]]; then
  rm -f "$PLIST"
  echo "Removed $PLIST"
else
  echo "No plist at $PLIST (already removed)."
fi

cat <<KEPT

Preserved (delete manually if you no longer need them):
  Config + API token: $HOME/.config/fitbit-air/env
  Database:           $HOME/.local/share/fitbit-air/fitbit_air.db
  Backups:            $HOME/.local/share/fitbit-air/backups/
  Logs:               $HOME/Library/Logs/fitbit-air/

To stop exposing the server on your tailnet as well, run:
  tailscale serve reset
KEPT
