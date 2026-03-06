#!/usr/bin/env bash
# ==============================================================================
# SecondBrain Remote — Master Deploy Script
# Деплоит все сервисы на VPS после setup-server.sh
# Запуск: bash deploy.sh (от root или с sudo)
# ==============================================================================

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log()  { echo -e "${GREEN}[+]${NC} $1"; }
warn() { echo -e "${YELLOW}[!]${NC} $1"; }
err()  { echo -e "${RED}[✗]${NC} $1"; exit 1; }

SB_USER="secondbrain"
SB_HOME="/home/$SB_USER"
REMOTE_DIR="$SB_HOME/secondbrain-remote"

# --- Проверки ---
[[ $EUID -ne 0 ]] && err "Запусти от root: sudo bash $0"
id "$SB_USER" &>/dev/null || err "Пользователь $SB_USER не найден. Сначала запусти setup-server.sh"
[[ -f "$SB_HOME/.env" ]] || err "Файл $SB_HOME/.env не найден. Заполни секреты."

# Загружаем .env
set -a
source "$SB_HOME/.env"
set +a

# ==============================================================================
# 1. Git Clone (если ещё не клонирован)
# ==============================================================================
log "Проверяю репозиторий..."

SB_REPO="$SB_HOME/secondbrain"
if [[ ! -d "$SB_REPO/.git" ]]; then
    log "Клонирую SecondBrain репозиторий..."
    su - "$SB_USER" -c "git clone git@github.com:YOUR_USERNAME/YOUR_REPO.git $SB_REPO"
    log "Репозиторий клонирован"
else
    warn "Репозиторий уже существует, обновляю..."
    su - "$SB_USER" -c "cd $SB_REPO && git pull --rebase origin main"
fi

# Git config
su - "$SB_USER" -c "
    git config --global user.name 'SecondBrain Bot'
    git config --global user.email 'bot@secondbrain.local'
"

# ==============================================================================
# 2. Telegram Bot Setup
# ==============================================================================
log "Настраиваю Telegram-бота..."

BOT_DIR="$SB_HOME/secondbrain-bot"

# Копируем файлы бота
mkdir -p "$BOT_DIR"
cp "$REMOTE_DIR/bot/"*.py "$BOT_DIR/"
cp "$REMOTE_DIR/bot/requirements.txt" "$BOT_DIR/"
cp "$REMOTE_DIR/bot/tasks.yaml" "$BOT_DIR/"
chown -R "$SB_USER:$SB_USER" "$BOT_DIR"

# Создаём venv и ставим зависимости
su - "$SB_USER" -c "
    cd $BOT_DIR
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -q -r requirements.txt
    deactivate
"
log "Telegram-бот установлен"

# ==============================================================================
# 3. Scripts
# ==============================================================================
log "Копирую скрипты..."

SCRIPTS_DIR="$SB_HOME/scripts"
mkdir -p "$SCRIPTS_DIR"
cp "$REMOTE_DIR/scripts/sync.sh" "$SCRIPTS_DIR/"
cp "$REMOTE_DIR/scripts/setup-mcp.sh" "$SCRIPTS_DIR/"
chmod +x "$SCRIPTS_DIR/"*.sh
chown -R "$SB_USER:$SB_USER" "$SCRIPTS_DIR"

# ==============================================================================
# 4. Configs
# ==============================================================================
log "Устанавливаю конфигурации..."

# tmux
cp "$REMOTE_DIR/configs/.tmux.conf" "$SB_HOME/.tmux.conf"
chown "$SB_USER:$SB_USER" "$SB_HOME/.tmux.conf"

# bashrc additions
BASHRC="$SB_HOME/.bashrc"
MARKER="# --- SecondBrain Remote ---"
if ! grep -q "$MARKER" "$BASHRC" 2>/dev/null; then
    echo "" >> "$BASHRC"
    echo "$MARKER" >> "$BASHRC"
    echo "source $REMOTE_DIR/configs/.bashrc_additions" >> "$BASHRC"
    log "bashrc additions добавлены"
else
    warn "bashrc additions уже подключены"
fi

# Caddy
if [[ -f "$REMOTE_DIR/configs/caddy/Caddyfile" ]]; then
    cp "$REMOTE_DIR/configs/caddy/Caddyfile" /etc/caddy/Caddyfile
    log "Caddyfile установлен"
fi

# ==============================================================================
# 5. Systemd Services
# ==============================================================================
log "Устанавливаю systemd-сервисы..."

SYSTEMD_DIR="$REMOTE_DIR/configs/systemd"

# Telegram Bot
cp "$SYSTEMD_DIR/secondbrain-bot.service" /etc/systemd/system/
# ttyd Web Terminal
cp "$SYSTEMD_DIR/ttyd.service" /etc/systemd/system/
# Git Sync (timer)
cp "$SYSTEMD_DIR/secondbrain-sync.service" /etc/systemd/system/
cp "$SYSTEMD_DIR/secondbrain-sync.timer" /etc/systemd/system/

systemctl daemon-reload

# Включаем автозапуск
systemctl enable secondbrain-bot
systemctl enable ttyd
systemctl enable secondbrain-sync.timer

log "Systemd-сервисы установлены"

# ==============================================================================
# 6. MCP Setup
# ==============================================================================
log "Настраиваю MCP-серверы..."
su - "$SB_USER" -c "bash $SCRIPTS_DIR/setup-mcp.sh" || warn "MCP setup завершился с ошибками"

# ==============================================================================
# 7. Запуск сервисов
# ==============================================================================
log "Запускаю сервисы..."

systemctl start secondbrain-bot
systemctl start ttyd
systemctl start secondbrain-sync.timer

# Caddy (если настроен домен)
if grep -q "yourdomain.com" /etc/caddy/Caddyfile 2>/dev/null; then
    warn "Caddy: замени yourdomain.com в /etc/caddy/Caddyfile на свой домен"
    warn "Caddy не запущен — запусти вручную: systemctl start caddy"
else
    systemctl restart caddy
fi

# ==============================================================================
# 8. Cron для sync (fallback)
# ==============================================================================
# Systemd timer — основной способ
# Cron — запасной (если timer не сработает)
CRON_LINE="*/15 * * * * $SCRIPTS_DIR/sync.sh >> /tmp/secondbrain-sync.log 2>&1"
(crontab -u "$SB_USER" -l 2>/dev/null | grep -v "sync.sh"; echo "$CRON_LINE") | crontab -u "$SB_USER" -

log "Cron для sync настроен (fallback)"

# ==============================================================================
# Итог
# ==============================================================================
echo ""
echo "=============================================="
log "Деплой завершён!"
echo "=============================================="
echo ""
echo "Статус сервисов:"
echo "  Bot:       $(systemctl is-active secondbrain-bot 2>/dev/null)"
echo "  ttyd:      $(systemctl is-active ttyd 2>/dev/null)"
echo "  Sync:      $(systemctl is-active secondbrain-sync.timer 2>/dev/null)"
echo "  Caddy:     $(systemctl is-active caddy 2>/dev/null)"
echo ""
echo "Логи:"
echo "  Bot:  journalctl -u secondbrain-bot -f"
echo "  ttyd: journalctl -u ttyd -f"
echo "  Sync: tail -f /tmp/secondbrain-sync.log"
echo ""
echo "Проверка Claude:"
echo "  su - $SB_USER"
echo "  cd ~/secondbrain && claude -p 'Привет! Какие MCP-серверы доступны?' --output-format json"
echo ""
echo "Telegram:"
echo "  Отправь /start боту в Telegram"
