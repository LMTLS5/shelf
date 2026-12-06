#!/usr/bin/env bash
# Install or update shelf for the current user (uses sudo for packages and the service):
#   curl -fsSL https://raw.githubusercontent.com/LMTLS5/shelf/main/install.sh | bash
#   or, from a clone: ./install.sh
# Copies the harness (*.py, SYSTEM.md, built-in skills) into ~/.agent; run it again to update.
# The agent's own files there (memory, config, crontab, its own skills) are never overwritten.
#   ./install.sh --files-only   only set up ~/.agent (no sudo; for testing with another HOME)
set -euo pipefail
REPO=https://github.com/LMTLS5/shelf
A="$HOME/.agent"
FILES_ONLY=$([ "${1:-}" = "--files-only" ] && echo 1 || true)
[ "$EUID" -ne 0 ] || { echo "run as your normal user, not root; it uses sudo where needed" >&2; exit 1; }

if [ -z "$FILES_ONLY" ]; then
  echo "== packages"
  sudo apt-get update -qq
  sudo apt-get install -y -qq at cron git curl jq python3 python3-requests python3-yaml python3-venv
  sudo systemctl enable --now atd cron
fi

SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
if [ ! -f "$SRC/agent.py" ]; then  # run via curl | bash: get the code
  SRC="$HOME/.local/share/shelf"
  if [ -d "$SRC/.git" ]; then git -C "$SRC" pull -q; else git clone -q --depth 1 "$REPO" "$SRC"; fi
fi

echo "== files: $A"
mkdir -p "$A/memory" "$A/skills" "$A/sessions/archive" "$A/logs" "$HOME/workspace/jobs" "$HOME/bin"
cp "$SRC"/agent.py "$SRC"/tg.py "$SRC"/configure.py "$SRC"/seed/SYSTEM.md "$A/"
cp -r "$SRC"/seed/skills/. "$A/skills/"
printf 'config.toml\nsecrets/\nsessions/\nlogs/\nvenv/\n*.lock\n__pycache__/\n' > "$A/.gitignore"
[ -e "$A/memory.md" ] || cp "$SRC/seed/memory.md" "$A/"
[ -e "$A/config.toml" ] || install -m 600 "$SRC/seed/config.toml" "$A/"
[ -e "$A/crontab" ] || crontab -l > "$A/crontab" 2>/dev/null || : > "$A/crontab"  # start from your existing crontab
[ -d "$A/venv" ] || python3 -m venv --system-site-packages "$A/venv" \
  || { rm -rf "$A/venv"; echo "warning: no venv (install python3-venv); skills can't pip install" >&2; }
ln -sf "$A/agent.py" "$HOME/bin/agent"
ln -sf "$A/tg.py" "$HOME/bin/tg.py"
[ -d "$A/.git" ] || git -C "$A" init -q
git -C "$A" add -A
git -C "$A" -c user.name=agent -c user.email=agent@localhost commit -qm "install $(date '+%F %T')" || true
[ -z "$FILES_ONLY" ] || exit 0
crontab "$A/crontab"

echo "== telegram bridge service"
sudo tee /etc/systemd/system/agent-tg.service >/dev/null <<EOF
[Unit]
Description=Personal agent Telegram bridge
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$HOME
Environment=PATH=$HOME/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 $A/tg.py
Restart=always
RestartSec=10
# keep background jobs the agent started alive across bridge restarts
KillMode=process

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable -q agent-tg
sudo systemctl stop agent-tg  # configure.py and the bridge can't both read Telegram updates
python3 "$A/configure.py" --if-needed </dev/tty  # stdin may be the piped script
sudo systemctl start agent-tg
sleep 2
systemctl is-active --quiet agent-tg || { journalctl -u agent-tg -n 20 --no-pager; exit 1; }

cat <<EOF

Running. Message your bot on Telegram.
Logs:     journalctl -u agent-tg -f   and   $A/logs/agent.log
Settings: sudo systemctl stop agent-tg; python3 $A/configure.py; sudo systemctl start agent-tg
Update:   run the install command again
EOF
