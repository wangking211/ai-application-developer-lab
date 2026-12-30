#!/usr/bin/env bash
set -Eeuo pipefail
SOURCE=""; CONFIG=""; INSTANCE=""; SERVICE_USER=""; START=0
PREFIX="/opt/mindos-agent"
APP_SUPPORT="/Library/Application Support/MindOSAgent"
PLIST=""
usage(){ echo "Usage: sudo $0 --source DIR --config FILE --instance NAME --service-user USER [--start]"; }
while [[ $# -gt 0 ]]; do
 case "$1" in
  --source) SOURCE="$2"; shift 2;;
  --config) CONFIG="$2"; shift 2;;
  --instance) INSTANCE="$2"; shift 2;;
  --service-user) SERVICE_USER="$2"; shift 2;;
  --start) START=1; shift;;
  -h|--help) usage; exit 0;;
  *) echo "Unknown argument $1" >&2; usage >&2; exit 2;;
 esac
done
[[ $EUID -eq 0 ]] || { echo "Run with sudo/root." >&2; exit 2; }
[[ "$(uname -s)" == Darwin ]] || { echo "macOS required." >&2; exit 2; }
[[ -d "$SOURCE" && -f "$CONFIG" ]] || { echo "Source and config must exist." >&2; exit 2; }
[[ "$INSTANCE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]] || { echo "Invalid instance." >&2; exit 2; }
id "$SERVICE_USER" >/dev/null 2>&1 || { echo "Pre-create dedicated service account: $SERVICE_USER" >&2; exit 2; }
LOCK="/var/run/mindos-agent-node-lifecycle.lock"
mkdir "$LOCK" 2>/dev/null || { echo "Another lifecycle operation is running (or stale lock requires inspection)." >&2; exit 2; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT
[[ "$(id -u "$SERVICE_USER")" != 0 ]] || { echo "A non-root service user is required." >&2; exit 2; }
[[ ! -e "/Library/LaunchDaemons/com.mizhike.mindos-agent-node.$INSTANCE.plist" ]] || { echo "Instance already installed; use upgrade.sh." >&2; exit 2; }
[[ ! -e "$PREFIX/instances/$INSTANCE/upgrade.pending.json" && ! -L "$PREFIX/instances/$INSTANCE/upgrade.pending.json" ]] || { echo "Pending upgrade journal; inspect before install." >&2; exit 2; }
for suffix in rollback next failed; do
  artifact="$PREFIX/instances/$INSTANCE/current.$suffix"
  [[ ! -e "$artifact" && ! -L "$artifact" ]] || { echo "Pending recovery artifact: $artifact" >&2; exit 2; }
done
command -v python3 >/dev/null && command -v git >/dev/null || { echo "Python 3.11+ and Git required." >&2; exit 2; }
python3 -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
python3 - "$CONFIG" <<'PY'
import json,sys
d=json.load(open(sys.argv[1],encoding="utf-8"))
required=("server_url","tenant_id","runtime_id","runtime_version","capabilities","workspace_root","state_db","repositories","coding_agent")
missing=[k for k in required if k not in d]
if missing: raise SystemExit("Missing config fields: "+", ".join(missing))
if "node_secret" in d or "password" in d: raise SystemExit("Do not store credentials in JSON")
PY
INSTANCE_ROOT="$PREFIX/instances/$INSTANCE"
mkdir -p "$PREFIX/releases" "$INSTANCE_ROOT" "$APP_SUPPORT"
PLIST="/Library/LaunchDaemons/com.mizhike.mindos-agent-node.$INSTANCE.plist"
CFG="$APP_SUPPORT/$INSTANCE.json"
if [[ ! -f "$CFG" ]]; then install -o "$SERVICE_USER" -g staff -m 0600 "$CONFIG" "$CFG"; else echo "Preserving existing config: $CFG"; chown "$SERVICE_USER":staff "$CFG"; chmod 0600 "$CFG"; fi
chown root:wheel "$APP_SUPPORT"; chmod 0755 "$APP_SUPPORT"
SHA="$(git -C "$SOURCE" rev-parse --short=12 HEAD 2>/dev/null || date -u +%Y%m%d%H%M%S)"
REL="$PREFIX/releases/$SHA"
if [[ ! -f "$REL/.install-complete" ]]; then
 [[ ! -e "$REL" && ! -L "$REL" ]] || { echo "Incomplete existing release; inspect before retrying." >&2; exit 2; }; mkdir -p "$REL"
 tar -C "$SOURCE" --exclude=.git --exclude=.venv --exclude=venv --exclude=__pycache__ -cf - . | tar -C "$REL" -xf -
 python3 -m venv "$REL/venv"
 "$REL/venv/bin/pip" install -r "$REL/requirements.txt"
 "$REL/venv/bin/python" -m compileall -q "$REL/lab_app"
 touch "$REL/.install-complete"
fi
chown -R root:wheel "$REL"; chmod -R go-w "$REL"
ln -sfn "../../releases/$SHA" "$INSTANCE_ROOT/current"
INSTANCE_LOG_DIR="$APP_SUPPORT/logs/$INSTANCE"
mkdir -p "$INSTANCE_LOG_DIR"; chown "$SERVICE_USER":staff "$INSTANCE_LOG_DIR"; chmod 0750 "$INSTANCE_LOG_DIR"
PYTHON="$INSTANCE_ROOT/current/venv/bin/python"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.mizhike.mindos-agent-node.$INSTANCE</string>
<key>UserName</key><string>$SERVICE_USER</string>
<key>ProgramArguments</key><array>
<string>$PYTHON</string><string>-m</string><string>lab_app.agent.node_cli</string>
<string>run</string><string>--config</string><string>$CFG</string>
</array>
<key>WorkingDirectory</key><string>$INSTANCE_ROOT/current</string>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>StandardOutPath</key><string>$APP_SUPPORT/logs/$INSTANCE/$INSTANCE.log</string>
<key>StandardErrorPath</key><string>$APP_SUPPORT/logs/$INSTANCE/$INSTANCE.error.log</string>
</dict></plist>
EOF
chown root:wheel "$PLIST"; chmod 0644 "$PLIST"; plutil -lint "$PLIST"
if [[ "$START" == "1" ]]; then
 echo "Starting service. Ensure the service user's Keychain is unlocked and keyring is available non-interactively."
 launchctl bootout system "$PLIST" >/dev/null 2>&1 || true
 launchctl bootstrap system "$PLIST"
 launchctl enable "system/com.mizhike.mindos-agent-node.$INSTANCE"
else
 echo "Installed but not started. Validate Keychain access as $SERVICE_USER, enroll and run node_cli check first."
fi
echo "Release: $SHA"; echo "Config: $CFG"


