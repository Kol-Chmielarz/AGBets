#!/bin/zsh
set -euo pipefail

PLIST="$HOME/Library/LaunchAgents/com.agbets.nfl-review.plist"
if [ -f "$PLIST" ]; then
  launchctl unload "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Unloaded and removed $PLIST"
else
  echo "No launchd plist found at $PLIST"
fi
