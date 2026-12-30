#!/usr/bin/env bash
# LAB-005I-04: remove Linux Agent Node service and application releases.
# Node config, OS Keyring credentials, SQLite state and Worktrees are retained.
set -Eeuo pipefail
INSTANCE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --instance) INSTANCE="${2:?missing service instance}"; shift 2 ;;
    -h|--help) echo "Usage: sudo $0 --instance NAME"; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "Run with sudo/root." >&2; exit 2; }
[[ "$INSTANCE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]] || {
  echo "A valid --instance is required." >&2; exit 2;
}
systemctl disable --now "mindos-agent-node@$INSTANCE" >/dev/null 2>&1 || true
OTHER_INSTANCES="$(systemctl list-unit-files 'mindos-agent-node@*.service' --no-legend 2>/dev/null | awk '{print $1}' | grep -v "^mindos-agent-node@$INSTANCE.service$" || true)"
if [[ -n "$OTHER_INSTANCES" ]]; then
  echo "Other Agent Node instances still have installed unit files:"
  echo "$OTHER_INSTANCES"
  echo "Removed only this instance. Shared unit template and application releases were preserved."
else
  rm -f "/etc/systemd/system/mindos-agent-node@.service"
  systemctl daemon-reload
  rm -f "/opt/mindos-agent/current"
  rm -rf "/opt/mindos-agent/releases"
  rmdir /opt/mindos-agent 2>/dev/null || true
  echo "Agent Node service template and application releases removed."
fi
echo "Preserved: /etc/mindos-agent/$INSTANCE.json, OS Keyring credentials,"
echo "           /var/lib/mindos-agent (SQLite state and Worktrees), and Git checkouts."
echo "Review and remove these separately only after confirming no task or artifact is needed."
