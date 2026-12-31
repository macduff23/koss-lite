#!/usr/bin/env bash
# Install koss-git-sync and koss-worktree for the current user.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="$HOME/.local/share/koss-git-sync"
BIN="$HOME/.local/bin"
UNIT_DIR="$HOME/.config/systemd/user"

mkdir -p "$APP" "$BIN" "$UNIT_DIR"

install -m 755 "$SRC/koss_git_sync.py" "$APP/koss_git_sync.py"
install -m 644 "$SRC/../connector/filters.py" "$APP/filters.py"
install -m 644 "$SRC/koss-git-sync.service" "$UNIT_DIR/koss-git-sync.service"
install -m 644 "$SRC/koss-git-sync.timer" "$UNIT_DIR/koss-git-sync.timer"

if [ ! -x "$APP/venv/bin/python" ]; then
    python3 -m venv "$APP/venv"
fi

install -m 755 "$SRC/koss-worktree" "$BIN/koss-worktree"

systemctl --user daemon-reload
systemctl --user enable --now koss-git-sync.timer

cat <<EOF
Installed.
  Git sync script : $APP/koss_git_sync.py
  Timer           : koss-git-sync.timer (every 2 minutes)
  Worktree plugin : $BIN/koss-worktree
Run one sync now:
  $APP/venv/bin/python $APP/koss_git_sync.py
EOF
