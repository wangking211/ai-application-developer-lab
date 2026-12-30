#!/usr/bin/env bash
set -Eeuo pipefail
INSTANCE=""
while [[ $# -gt 0 ]]; do
 case "$1" in
  --instance) [[ $# -ge 2 ]] || { echo "Missing value for --instance" >&2; exit 2; }; INSTANCE="$2"; shift 2;;
  -h|--help) echo "Usage: sudo $0 --instance NAME"; exit 0;;
  *) echo "Unknown argument $1" >&2; exit 2;;
 esac
done
[[ $EUID -eq 0 ]] || { echo "Run with sudo/root." >&2; exit 2; }
[[ "$(uname -s)" == Darwin ]] || { echo "macOS required." >&2; exit 2; }
[[ "$INSTANCE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]] || { echo "Valid --instance required." >&2; exit 2; }

LABEL="system/com.mizhike.mindos-agent-node.$INSTANCE"
PLIST="/Library/LaunchDaemons/com.mizhike.mindos-agent-node.$INSTANCE.plist"
INSTANCE_ROOT="/opt/mindos-agent/instances/$INSTANCE"

LOCK="/var/run/mindos-agent-node-lifecycle.lock"
mkdir "$LOCK" 2>/dev/null || { echo "Another lifecycle operation is running (or stale lock requires inspection)." >&2; exit 2; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT
[[ ! -e "$INSTANCE_ROOT/upgrade.pending.json" && ! -L "$INSTANCE_ROOT/upgrade.pending.json" ]] || { echo "Pending upgrade journal; inspect before uninstall." >&2; exit 2; }
for suffix in rollback next failed; do
  artifact="$INSTANCE_ROOT/current.$suffix"
  [[ ! -e "$artifact" && ! -L "$artifact" ]] || { echo "Pending recovery artifact: $artifact" >&2; exit 2; }
done
# Confirm unload before removing the registration or binding.
if launchctl print "$LABEL" >/dev/null 2>&1; then
  if [[ -f "$PLIST" ]]; then
    launchctl bootout system "$PLIST"
  else
    launchctl bootout "$LABEL"
  fi
fi
if launchctl print "$LABEL" >/dev/null 2>&1; then
  echo "Service remains loaded; refusing to remove its binding." >&2
  exit 2
fi
rm -f "$PLIST"
[[ ! -e "$INSTANCE_ROOT/current" || -L "$INSTANCE_ROOT/current" ]] || { echo "Current binding is not a symlink." >&2; exit 2; }
rm -f "$INSTANCE_ROOT/current"
rmdir "$INSTANCE_ROOT" 2>/dev/null || true
echo "Other Agent Node launchd instances remain unaffected; all application releases were preserved for explicit cleanup."

echo "Removed selected launchd registration: $PLIST"
echo "Preserved: /Library/Application Support/MindOSAgent/$INSTANCE.json, Keychain credentials,"
echo "           Node state, Worktrees and registered Git checkouts."
echo "Review and remove preserved data/credentials separately only after revoking the server-side Node."


