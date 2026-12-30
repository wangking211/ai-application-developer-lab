#!/usr/bin/env bash
# LAB-005I-04: idempotent Linux Agent Node installer/upgrader.
set -Eeuo pipefail

PREFIX="/opt/mindos-agent"
ETC_DIR="/etc/mindos-agent"
DATA_DIR="/var/lib/mindos-agent"
RELEASES_DIR="$PREFIX/releases"
SERVICE_TEMPLATE="deploy/agent-node/systemd/mindos-agent-node@.service"
SOURCE_DIR=""
CONFIG_FILE=""
INSTANCE=""

usage() {
  cat <<'EOF'
Usage:
  sudo ./deploy/agent-node/linux/install.sh --source DIR --config FILE --instance NAME

The installer installs a versioned release and systemd unit. It preserves the
existing config, OS Keyring credentials, SQLite state and Worktrees. It does
not perform enrollment or start an un-enrolled Node.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --source) SOURCE_DIR="${2:?missing source directory}"; shift 2 ;;
    --config) CONFIG_FILE="${2:?missing config file}"; shift 2 ;;
    --instance) INSTANCE="${2:?missing service instance}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "Run with sudo/root." >&2; exit 2; }
[[ -n "$SOURCE_DIR" && -d "$SOURCE_DIR" ]] || { echo "--source must be an existing directory." >&2; exit 2; }
[[ -n "$CONFIG_FILE" && -f "$CONFIG_FILE" ]] || { echo "--config must be an existing JSON file." >&2; exit 2; }
[[ "$INSTANCE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]] || { echo "Invalid --instance." >&2; exit 2; }
[[ -f "$SOURCE_DIR/requirements.txt" && -f "$SOURCE_DIR/lab_app/agent/node_cli.py" ]] || {
  echo "Source directory is not an Agent Node application checkout." >&2; exit 2;
}
[[ -f "$SOURCE_DIR/$SERVICE_TEMPLATE" ]] || { echo "Missing systemd service template." >&2; exit 2; }

command -v python3 >/dev/null || { echo "python3 is required." >&2; exit 2; }
command -v systemctl >/dev/null || { echo "systemd is required on this installer." >&2; exit 2; }
command -v flock >/dev/null || { echo "flock is required." >&2; exit 2; }

python3 - "$CONFIG_FILE" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
data = json.loads(p.read_text(encoding="utf-8"))
if not isinstance(data, dict):
    raise SystemExit("Node config must be a JSON object")
required = ("server_url", "tenant_id", "runtime_id", "runtime_version",
            "capabilities", "workspace_root", "state_db", "repositories", "coding_agent")
missing = [k for k in required if k not in data]
if missing:
    raise SystemExit("Node config missing: " + ", ".join(missing))
if "node_secret" in data or "password" in data:
    raise SystemExit("Do not place Node credentials or passwords in config JSON")
PY

exec 9>/run/lock/mindos-agent-node-install.lock
flock -n 9 || { echo "Another Agent Node install/upgrade is running." >&2; exit 2; }

if ! getent group mindos-agent >/dev/null; then
  groupadd --system mindos-agent
fi
if ! id mindos-agent >/dev/null 2>&1; then
  useradd --system --gid mindos-agent --home-dir "$DATA_DIR" --create-home \
    --shell /usr/sbin/nologin mindos-agent
fi

install -d -m 0755 "$PREFIX" "$RELEASES_DIR" "$DATA_DIR"
install -d -o root -g mindos-agent -m 0770 "$ETC_DIR"

if [[ -e "$ETC_DIR/$INSTANCE.json" ]]; then
  echo "Existing config found: $ETC_DIR/$INSTANCE.json"
  echo "It will not be overwritten. Use the existing config after reviewing it."
else
  install -o root -g mindos-agent -m 0640 "$CONFIG_FILE" "$ETC_DIR/$INSTANCE.json"
fi

RELEASE_ID="$(git -C "$SOURCE_DIR" rev-parse --short=12 HEAD 2>/dev/null || true)"
if [[ -z "$RELEASE_ID" ]]; then
  RELEASE_ID="$(date -u +%Y%m%d%H%M%S)"
fi
RELEASE_DIR="$RELEASES_DIR/$RELEASE_ID"
PREVIOUS_TARGET="$(readlink "$PREFIX/current" 2>/dev/null || true)"
PREVIOUS_RELEASE="${PREVIOUS_TARGET##*/}"

if [[ ! -f "$RELEASE_DIR/.install-complete" ]]; then
  rm -rf -- "$RELEASE_DIR"
  install -d -m 0755 "$RELEASE_DIR"
  tar -C "$SOURCE_DIR" \
    --exclude=.git --exclude=.venv --exclude=venv --exclude=__pycache__ \
    --exclude='*.pyc' --exclude=.pytest_cache --exclude=.mypy_cache \
    -cf - . | tar -C "$RELEASE_DIR" -xf -

  python3 -m venv "$RELEASE_DIR/venv"
  "$RELEASE_DIR/venv/bin/python" -m pip install --upgrade pip
  "$RELEASE_DIR/venv/bin/pip" install -r "$RELEASE_DIR/requirements.txt"
  "$RELEASE_DIR/venv/bin/python" -m compileall -q "$RELEASE_DIR/lab_app"
  touch "$RELEASE_DIR/.install-complete"
fi

chown -R root:mindos-agent "$RELEASE_DIR"
find "$RELEASE_DIR" -type d -exec chmod 0750 {} +
# Preserve executable bits on venv entry points and package scripts.
find "$RELEASE_DIR" -type f -exec chmod go-w,o-rwx {} +

# Keep app code immutable to the service account; data and registered Git
# checkouts remain writable only at their explicitly configured locations.
TMP_LINK="$PREFIX/.current.new"
ln -sfn "releases/$RELEASE_ID" "$TMP_LINK"
mv -Tf "$TMP_LINK" "$PREFIX/current"

UNIT_PATH="/etc/systemd/system/mindos-agent-node@.service"
install -o root -g root -m 0644 "$SOURCE_DIR/$SERVICE_TEMPLATE" "$UNIT_PATH"
systemctl daemon-reload

# Ensure the service can read its config, but never copy credentials into it.
chown root:mindos-agent "$ETC_DIR/$INSTANCE.json"
chmod 0660 "$ETC_DIR/$INSTANCE.json"

ENROLLED="$("$RELEASE_DIR/venv/bin/python" - "$ETC_DIR/$INSTANCE.json" <<'PY'
import json, sys
d=json.load(open(sys.argv[1], encoding="utf-8"))
print("yes" if d.get("node_id") and d.get("instance_id") else "no")
PY
)"

if [[ "$ENROLLED" == "yes" ]]; then
  systemctl enable "mindos-agent-node@$INSTANCE"
  if ! systemctl restart "mindos-agent-node@$INSTANCE"; then
    echo "New release failed to start; attempting rollback." >&2
    if [[ -n "$PREVIOUS_TARGET" ]]; then
      ln -sfn "$PREVIOUS_TARGET" "$TMP_LINK"
      mv -Tf "$TMP_LINK" "$PREFIX/current"
      systemctl daemon-reload
      systemctl restart "mindos-agent-node@$INSTANCE" || true
    fi
    exit 1
  fi
else
  systemctl disable --now "mindos-agent-node@$INSTANCE" >/dev/null 2>&1 || true
  echo "Installed but not started: enroll the Node first."
fi

# Retain current and previous release; never touch config, Keyring, DB or Worktrees.
mapfile -t OLD_RELEASES < <(find "$RELEASES_DIR" -mindepth 1 -maxdepth 1 -type d \
  -printf '%f\n' | sort -r)
KEEP=0
for release in "${OLD_RELEASES[@]}"; do
  if [[ "$release" == "$RELEASE_ID" || "$release" == "$PREVIOUS_RELEASE" ]]; then
    continue
  fi
  KEEP=$((KEEP + 1))
  if (( KEEP > 2 )); then
    rm -rf -- "$RELEASES_DIR/$release"
  fi
done

echo "Agent Node application installed."
echo "Release: $RELEASE_ID"
echo "Config: $ETC_DIR/$INSTANCE.json"
echo "Next: sudo $PREFIX/current/venv/bin/python -m lab_app.agent.node_cli check --config $ETC_DIR/$INSTANCE.json"
