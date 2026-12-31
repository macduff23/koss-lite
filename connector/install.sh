#!/usr/bin/env bash
# Install koss-connector as a systemd user service on the KDE Ubuntu desktop.
# The script installs files and the unit only. It does not start the service.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="$HOME/.local/share/koss-connector"
CFG_DIR="$HOME/.config/koss-connector"
UNIT_DIR="$HOME/.config/systemd/user"

command -v python3 >/dev/null || { echo "python3 is required"; exit 1; }
python3 - <<'PY' || { echo "python3 venv module is required (install python3-venv)"; exit 1; }
import venv
PY

mkdir -p "$APP" "$CFG_DIR" "$UNIT_DIR"

echo "[1/5] Copying connector files to $APP"
install -m 644 "$SRC"/agent.py "$SRC"/config.py "$SRC"/filters.py "$SRC"/queue_db.py \
              "$SRC"/scanner.py "$SRC"/sync.py "$SRC"/watcher.py "$APP"/
install -m 644 "$SRC"/requirements.txt "$APP"/

echo "[2/5] Creating virtual environment"
if [ ! -x "$APP/venv/bin/python" ]; then
    python3 -m venv "$APP/venv"
fi
"$APP/venv/bin/pip" install --quiet -r "$APP/requirements.txt"

echo "[3/5] Writing default config (if missing)"
if [ ! -f "$CFG_DIR/config.json" ]; then
    install -m 644 "$SRC"/config.example.json "$CFG_DIR/config.json"
else
    echo "      keeping existing $CFG_DIR/config.json"
fi

echo "[4/5] Writing token environment file (if missing)"
if [ ! -f "$CFG_DIR/env" ]; then
    echo "KOSS_CONNECTOR_TOKEN=change-me" > "$CFG_DIR/env"
    chmod 600 "$CFG_DIR/env"
else
    echo "      keeping existing $CFG_DIR/env"
fi

echo "[5/5] Installing systemd user unit"
install -m 644 "$SRC"/koss-connector.service "$UNIT_DIR/koss-connector.service"
systemctl --user daemon-reload

cat <<EOF

Installed. Next steps:
  1. Edit $CFG_DIR/config.json (roots, api_url).
  2. Put the real token in $CFG_DIR/env (KOSS_CONNECTOR_TOKEN=...).
  3. Test one sync:
       $APP/venv/bin/python $APP/agent.py once --config $CFG_DIR/config.json
  4. Enable and start:
       systemctl --user enable --now koss-connector
  5. Follow logs:
       journalctl --user -u koss-connector -f
EOF
