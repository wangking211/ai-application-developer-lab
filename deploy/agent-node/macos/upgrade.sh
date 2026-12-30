#!/usr/bin/env bash
# Transactional per-instance macOS Agent Node upgrade with service recovery.
set -Eeuo pipefail
SOURCE=""; INSTANCE=""; SERVICE_USER=""; HEALTH_TIMEOUT=30
PREFIX="/opt/mindos-agent"
APP_SUPPORT="/Library/Application Support/MindOSAgent"
usage(){ echo "Usage: sudo $0 --source DIR --instance NAME --service-user USER [--health-timeout SECONDS]"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --source) SOURCE="${2:?missing source}"; shift 2;;
    --instance) INSTANCE="${2:?missing instance}"; shift 2;;
    --service-user) SERVICE_USER="${2:?missing service user}"; shift 2;;
    --health-timeout) HEALTH_TIMEOUT="${2:?missing timeout}"; shift 2;;
    -h|--help) usage; exit 0;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "Run with sudo/root." >&2; exit 2; }
[[ "$(uname -s)" == Darwin ]] || { echo "macOS required." >&2; exit 2; }
[[ -d "$SOURCE" && -f "$SOURCE/requirements.txt" && -f "$SOURCE/lab_app/agent/node_cli.py" ]] || { echo "Invalid Agent Node source." >&2; exit 2; }
[[ "$INSTANCE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]] || { echo "Invalid instance." >&2; exit 2; }
id "$SERVICE_USER" >/dev/null 2>&1 || { echo "Unknown service user: $SERVICE_USER" >&2; exit 2; }
[[ "$HEALTH_TIMEOUT" =~ ^[1-9][0-9]{0,2}$ ]] && (( HEALTH_TIMEOUT >= 5 && HEALTH_TIMEOUT <= 300 )) || { echo "Health timeout must be 5-300 seconds." >&2; exit 2; }
command -v python3 >/dev/null && command -v git >/dev/null || { echo "Python 3.11+ and Git required." >&2; exit 2; }

LABEL="system/com.mizhike.mindos-agent-node.$INSTANCE"
PLIST="/Library/LaunchDaemons/com.mizhike.mindos-agent-node.$INSTANCE.plist"
INSTANCE_ROOT="$PREFIX/instances/$INSTANCE"
CURRENT="$INSTANCE_ROOT/current"
CFG="$APP_SUPPORT/$INSTANCE.json"
LOG="$APP_SUPPORT/logs/$INSTANCE/upgrade.log"
LOCK="/var/run/mindos-agent-node-upgrade-$INSTANCE.lock"
[[ -f "$PLIST" && -L "$CURRENT" && -f "$CFG" ]] || { echo "Installed instance artifacts are incomplete; refusing upgrade." >&2; exit 2; }
mkdir "$LOCK" 2>/dev/null || { echo "Another upgrade is running for $INSTANCE." >&2; exit 2; }
mkdir -p "$(dirname "$LOG")"
exec 8>>"$LOG"
exec > >(tee -a "$LOG") 2>&1
TMP_LINK="$INSTANCE_ROOT/current.next"
BACKUP_LINK="$INSTANCE_ROOT/current.rollback"
FAILED_LINK="$INSTANCE_ROOT/current.failed"
OLD_TARGET="$(readlink "$CURRENT")"
WAS_RUNNING=0
if launchctl print "$LABEL" >/dev/null 2>&1; then WAS_RUNNING=1; fi
ROLLBACK_ARMED=0
cleanup(){
  local rc=$?
  if [[ "$ROLLBACK_ARMED" == "1" && -L "$BACKUP_LINK" ]]; then
    echo "Interrupted upgrade detected; restoring previous release binding."
    launchctl bootout system "$PLIST" >/dev/null 2>&1 || true
    rm -f "$CURRENT"
    mv "$BACKUP_LINK" "$CURRENT"
    ROLLBACK_ARMED=0
    if [[ "$WAS_RUNNING" == "1" ]]; then
      launchctl bootstrap system "$PLIST" || echo "WARNING: previous binding restored but LaunchDaemon bootstrap failed."
    fi
  fi
  rm -f "$TMP_LINK"
  rmdir "$LOCK" 2>/dev/null || true
  return "$rc"
}
trap cleanup EXIT

if [[ -e "$BACKUP_LINK" || -e "$FAILED_LINK" ]]; then
  echo "A previous upgrade recovery artifact exists; inspect it before retrying." >&2
  exit 2
fi
git -C "$SOURCE" rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo "Source must be a Git checkout." >&2; exit 2; }
if [[ -n "$(git -C "$SOURCE" status --porcelain)" ]]; then
  echo "Source checkout has uncommitted changes; commit or clean it before upgrading." >&2
  exit 2
fi
SHA="$(git -C "$SOURCE" rev-parse --short=12 HEAD)"
REL="$PREFIX/releases/$SHA"
if [[ ! -f "$REL/.install-complete" ]]; then
  rm -rf "$REL"
  mkdir -p "$REL"
  tar -C "$SOURCE" --exclude=.git --exclude=.venv --exclude=venv --exclude=__pycache__ -cf - . | tar -C "$REL" -xf -
  python3 -m venv "$REL/venv"
  "$REL/venv/bin/python" -m pip install -r "$REL/requirements.txt"
  "$REL/venv/bin/python" -m compileall -q "$REL/lab_app"
  touch "$REL/.install-complete"
  chown -R root:wheel "$REL"
  chmod -R go-w "$REL"
fi

# This preflight deliberately runs as the configured service identity. If its
# OS Keychain is unavailable in this non-interactive context, fail closed.
if ! sudo -u "$SERVICE_USER" "$REL/venv/bin/python" -m lab_app.agent.node_cli check --config "$CFG"; then
  echo "Candidate preflight failed as $SERVICE_USER; current service was not changed." >&2
  exit 2
fi

if [[ "$WAS_RUNNING" == "1" ]]; then
  launchctl bootout system "$PLIST"
fi
if launchctl print "$LABEL" >/dev/null 2>&1; then
  echo "LaunchDaemon did not stop cleanly." >&2
  exit 2
fi

ln -s "../../releases/$SHA" "$TMP_LINK"
mv "$CURRENT" "$BACKUP_LINK"
ROLLBACK_ARMED=1
mv "$TMP_LINK" "$CURRENT"
recover(){
  local reason="$1"
  echo "Upgrade failed: $reason; restoring previous release binding."
  launchctl bootout system "$PLIST" >/dev/null 2>&1 || true
  rm -f "$CURRENT"
  if [[ -L "$BACKUP_LINK" ]]; then mv "$BACKUP_LINK" "$CURRENT"; fi
  ROLLBACK_ARMED=0
  if [[ "$WAS_RUNNING" == "1" ]]; then
    launchctl bootstrap system "$PLIST"
    local i
    for ((i=0;i<HEALTH_TIMEOUT;i++)); do
      if launchctl print "$LABEL" 2>/dev/null | grep -q 'state = running'; then
        echo "Rollback service is running with previous target: $OLD_TARGET"
        return 0
      fi
      sleep 1
    done
    echo "Rollback binding restored, but previous service did not become healthy." >&2
    return 1
  fi
}
if [[ "$WAS_RUNNING" == "1" ]]; then
  if ! launchctl bootstrap system "$PLIST"; then
    recover "launchctl bootstrap failed" || true
    exit 2
  fi
  HEALTHY=0
  for ((i=0;i<HEALTH_TIMEOUT;i++)); do
    if launchctl print "$LABEL" 2>/dev/null | grep -q 'state = running'; then HEALTHY=1; break; fi
    sleep 1
  done
  if [[ "$HEALTHY" != "1" ]]; then
    recover "service failed to reach running state" || true
    exit 2
  fi
  sleep 3
  if ! launchctl print "$LABEL" 2>/dev/null | grep -q 'state = running'; then
    recover "service exited during stability window" || true
    exit 2
  fi
fi
rm -f "$BACKUP_LINK"
ROLLBACK_ARMED=0
if [[ "$WAS_RUNNING" != "1" ]]; then
  echo "Instance was not loaded before upgrade; only the release binding was updated. Start it and verify Node heartbeat separately."
fi
echo "Upgrade succeeded: instance=$INSTANCE release=$SHA previous=$OLD_TARGET"
