#!/usr/bin/env bash
# Пример выкладки с локального компьютера: тесты, копия базы, код, юниты systemd, перезапуск.
# DEPLOY_HOST=<user>@<server> deploy/deploy.sh
set -euo pipefail

: "${DEPLOY_HOST:?укажи DEPLOY_HOST=<user>@<server>}"
APP_DIR="${APP_DIR:-/opt/couples-bot}"
APP_USER="${APP_USER:-bot}"

cd "$(dirname "$0")/.."
pytest -q

ssh "$DEPLOY_HOST" "if sudo test -f '$APP_DIR/couples.db'; then
  sudo cp '$APP_DIR/couples.db' '$APP_DIR/couples.db.bak-'\$(date +%Y%m%d%H%M); fi"

# .env копируется вместе с кодом; база, копии и логи остаются на своих местах
rsync -a --rsync-path="sudo rsync" --exclude .git --exclude .venv --exclude __pycache__ --exclude '.*_cache' \
  --exclude '*.db' --exclude '*.db-*' --exclude '*.db.*' --exclude '*.log' ./ "$DEPLOY_HOST:$APP_DIR/"

ssh "$DEPLOY_HOST" "set -e
cd '$APP_DIR'
sudo test -d .venv || sudo python3 -m venv .venv
sudo .venv/bin/pip install -q -r requirements.txt
sudo chown -R '$APP_USER:$APP_USER' '$APP_DIR'
sudo chmod 600 .env
for unit in deploy/*.service deploy/*.timer; do
  sed 's#@APP_DIR@#$APP_DIR#g; s#@APP_USER@#$APP_USER#g' \"\$unit\" | sudo tee /etc/systemd/system/\$(basename \"\$unit\") >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable -q couples-bot
sudo systemctl enable -q --now couples-bot-health.timer couples-bot-cleanup.timer
sudo systemctl restart couples-bot
sleep 5
systemctl is-active couples-bot"
