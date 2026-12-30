#!/usr/bin/env bash
# Transactional per-instance macOS Agent Node upgrade with service recovery.
set -Eeuo pipefail
SOURCE=""; INSTANCE=""; SERVICE_USER=""; HEALTH_TIMEOUT=30; MAINTENANCE_ID=""
PREFIX="/opt/mindos-agent"
APP_SUPPORT="/Library/Application Support/MindOSAgent"
usage(){ echo "Usage: sudo $0 --source DIR --instance NAME --service-user USER [--health-timeout SECONDS] [--maintenance-id ID]"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --source) SOURCE="${2:?missing source}"; shift 2;;
    --instance) INSTANCE="${2:?missing instance}"; shift 2;;
    --service-user) SERVICE_USER="${2:?missing service user}"; shift 2;;
    --health-timeout) HEALTH_TIMEOUT="${2:?missing timeout}"; shift 2;;
    --maintenance-id) MAINTENANCE_ID="${2:?missing maintenance ID}"; shift 2;;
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
[[ -z "$MAINTENANCE_ID" || "$MAINTENANCE_ID" =~ ^[a-f0-9]{32}$ ]] || { echo "Invalid maintenance ID." >&2; exit 2; }
command -v python3 >/dev/null && command -v git >/dev/null || { echo "Python 3.11+ and Git required." >&2; exit 2; }

LABEL="system/com.mizhike.mindos-agent-node.$INSTANCE"
PLIST="/Library/LaunchDaemons/com.mizhike.mindos-agent-node.$INSTANCE.plist"
INSTANCE_ROOT="$PREFIX/instances/$INSTANCE"
CURRENT="$INSTANCE_ROOT/current"
CFG="$APP_SUPPORT/$INSTANCE.json"
LOCK="/var/run/mindos-agent-node-lifecycle.lock"
[[ -f "$PLIST" && -L "$CURRENT" && -f "$CFG" ]] || { echo "Installed instance artifacts are incomplete; refusing upgrade." >&2; exit 2; }
mkdir "$LOCK" 2>/dev/null || { echo "Another lifecycle operation is running (or stale lock requires inspection)." >&2; exit 2; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT
# Never tee root output into the service-user-owned logs directory.
[[ "$(id -u "$SERVICE_USER")" != 0 ]] || { echo "A non-root service user is required." >&2; exit 2; }
python3 - "$PLIST" "$SERVICE_USER" "$CURRENT" "$LABEL" <<'PY_CHECK'
import plistlib, sys
with open(sys.argv[1], "rb") as f:
    d = plistlib.load(f)
if (d.get("UserName") != sys.argv[2] or d.get("WorkingDirectory") != sys.argv[3]
        or d.get("Label") != sys.argv[4].split("/", 1)[1]
        or (d.get("ProgramArguments") or [None])[0] != sys.argv[3] + "/venv/bin/python"):
    raise SystemExit("Installed LaunchDaemon identity or binding does not match.")
PY_CHECK
# Refuse stale recovery evidence before creating a release.
[[ ! -e "$INSTANCE_ROOT/upgrade.pending.json" && ! -L "$INSTANCE_ROOT/upgrade.pending.json" ]] || { echo "Pending upgrade journal; run read-only repair planner." >&2; exit 2; }
for suffix in rollback next failed; do
  [[ ! -e "$CURRENT.$suffix" && ! -L "$CURRENT.$suffix" ]] || {
    echo "Pending recovery artifact: $CURRENT.$suffix; inspect before retrying." >&2; exit 2;
  }
done
SOURCE="$(cd "$SOURCE" && pwd -P)"
[[ "$(git -C "$SOURCE" rev-parse --show-toplevel)" == "$SOURCE" ]] || { echo "Source must be the Git checkout root." >&2; exit 2; }
DIRTY="$(git -C "$SOURCE" status --porcelain)"
[[ -z "$DIRTY" ]] || { echo "Source checkout has uncommitted changes; commit or clean it before upgrading." >&2; exit 2; }
SHA="$(git -C "$SOURCE" rev-parse HEAD)"
[[ "$SHA" =~ ^[a-f0-9]{40,64}$ ]] || { echo "Invalid source commit." >&2; exit 2; }
# Each attempt builds a new directory in its final location (venvs are not relocatable).
# Git archive excludes ignored files and pins the bytes to the resolved commit.
REL="$(mktemp -d "$PREFIX/releases/$SHA-upgrade.XXXXXXXX")"
chmod 0755 "$REL"
git -C "$SOURCE" archive "$SHA" | tar -C "$REL" -xf -
python3 -m venv "$REL/venv"
"$REL/venv/bin/python" -m pip install -r "$REL/requirements.txt"
"$REL/venv/bin/python" -m compileall -q "$REL/lab_app"
chown -R root:wheel "$REL"
chmod -R go-w "$REL"
touch "$REL/.install-complete"

# Read-only configuration/import preflight, from the candidate directory.
# node_cli check also opens the live state DB; do not run it beside the old worker.
# sudo -u is not proof of the LaunchDaemon's non-interactive Keychain context.
sudo -u "$SERVICE_USER" /bin/sh -c 'cd "$1" && exec "$1/venv/bin/python" -E -s -c "from lab_app.agent.node_cli import _load_config; import sys; _load_config(sys.argv[1])" "$2"' sh "$REL" "$CFG"

loaded(){ launchctl print "$LABEL" >/dev/null 2>&1; }
stop_selected(){
  if loaded; then launchctl bootout system "$PLIST" || return 1; fi
  ! loaded
}
start_selected(){
  if ! loaded; then launchctl bootstrap system "$PLIST" || return 1; fi
}
wait_running(){
  local i report
  for ((i=0;i<HEALTH_TIMEOUT;i++)); do
    report="$(launchctl print "$LABEL" 2>/dev/null)" || report=""
    if [[ "$report" == *"state = running"* ]]; then
      sleep 3
      report="$(launchctl print "$LABEL" 2>/dev/null)" || return 1
      [[ "$report" == *"state = running"* ]]
      return
    fi
    sleep 1
  done
  return 1
}
WAS_LOADED=0
if loaded; then
  WAS_LOADED=1
  # Require the same server-owned, drained generation before stopping a loaded
  # service. The candidate can query even when the old release lacks this CLI.
  [[ -n "$MAINTENANCE_ID" ]] || { echo "Loaded service requires a drained server maintenance ID." >&2; exit 2; }
  sudo -u "$SERVICE_USER" /bin/sh -c 'cd "$1" && exec "$1/venv/bin/python" -E -s -m lab_app.agent.node_cli maintenance-status --config "$2" --maintenance-id "$3"' sh "$REL" "$CFG" "$MAINTENANCE_ID" || {
    echo "Server maintenance check failed; service was not stopped." >&2; exit 2;
  }
fi
# Do not automatically resume server-side claims after restart.
# shellcheck source=upgrade-transaction.sh
source "$(dirname "${BASH_SOURCE[0]}")/upgrade-transaction.sh"
JOURNAL="$(dirname "${BASH_SOURCE[0]}")/../upgrade_journal.py"
JOURNAL_ID="$(python3 "$JOURNAL" --root "$PREFIX" --instance "$INSTANCE" begin --candidate "$(basename "$REL")" --was-running "$WAS_LOADED" --maintenance-id "$MAINTENANCE_ID")"
journal_step(){ python3 "$JOURNAL" --root "$PREFIX" --instance "$INSTANCE" stage "$JOURNAL_ID" "$1"; }
journal_archive(){ python3 "$JOURNAL" --root "$PREFIX" --instance "$INSTANCE" archive "$JOURNAL_ID"; }
switch_release "$CURRENT" "../../releases/$(basename "$REL")" "$WAS_LOADED" stop_selected start_selected wait_running journal_step journal_archive
if [[ "$WAS_LOADED" == 1 ]]; then
  echo "Service liveness passed; verify MindOS heartbeat, task claim and Keychain in the real service context."
else
  echo "Instance was not loaded before upgrade; binding updated only. Start and verify readiness separately."
fi
echo "Upgrade binding committed: instance=$INSTANCE commit=$SHA release=$(basename "$REL")"

