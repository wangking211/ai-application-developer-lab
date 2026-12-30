#!/usr/bin/env bash
set -Eeuo pipefail
INSTANCE=""
while [[ $# -gt 0 ]]; do
 case "$1" in
  --instance) INSTANCE="$2"; shift 2;;
  -h|--help) echo "Usage: sudo $0 --instance NAME"; exit 0;;
  *) echo "Unknown argument $1" >&2; exit 2;;
 esac
done
[[ $EUID -eq 0 ]] || { echo "Run with sudo/root." >&2; exit 2; }
[[ "$(uname -s)" == Darwin ]] || { echo "macOS required." >&2; exit 2; }
[[ "$INSTANCE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]] || { echo "Valid --instance required." >&2; exit 2; }
LABEL="system/com.mizhike.mindos-agent-node.$INSTANCE"
PLIST="/Library/LaunchDaemons/com.mizhike.mindos-agent-node.plist"
launchctl bootout "$LABEL" >/dev/null 2>&1 || true
rm -f "$PLIST"
rm -f "/opt/mindos-agent/current"
rm -rf "/opt/mindos-agent/releases"
rmdir /opt/mindos-agent 2>/dev/null || true
echo "Removed launchd registration and application releases."
echo "Preserved: /Library/Application Support/MindOSAgent/$INSTANCE.json, Keychain credentials,"
echo "           Node state, Worktrees and registered Git checkouts."
echo "Review and remove preserved data/credentials separately only after revoking the server-side Node."
