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

# Boot out by plist path so the exact instance is targeted, then remove its registration.
if [[ -f "$PLIST" ]]; then
  launchctl bootout system "$PLIST" >/dev/null 2>&1 || true
  rm -f "$PLIST"
else
  # Also attempt to unload a previously registered label if its plist was already removed.
  launchctl bootout "$LABEL" >/dev/null 2>&1 || true
fi

# Inspect on-disk registrations, not only launchctl's currently loaded jobs:
# an installed but stopped instance must still protect shared releases.
rm -f "$INSTANCE_ROOT/current"
rmdir "$INSTANCE_ROOT" 2>/dev/null || true
OTHER_PLISTS="$(find /Library/LaunchDaemons -maxdepth 1 -type f \
  -name 'com.mizhike.mindos-agent-node.*.plist' \
  ! -name "com.mizhike.mindos-agent-node.$INSTANCE.plist" -print 2>/dev/null || true)"
if [[ -n "$OTHER_PLISTS" ]]; then
  echo "Other Agent Node launchd instances remain; shared application releases were preserved."
else
  rm -rf "/opt/mindos-agent/instances"
  rm -rf "/opt/mindos-agent/releases"
  rmdir /opt/mindos-agent 2>/dev/null || true
  echo "Removed shared application releases."
fi

echo "Removed selected launchd registration: $PLIST"
echo "Preserved: /Library/Application Support/MindOSAgent/$INSTANCE.json, Keychain credentials,"
echo "           Node state, Worktrees and registered Git checkouts."
echo "Review and remove preserved data/credentials separately only after revoking the server-side Node."
