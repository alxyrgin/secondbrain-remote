#!/usr/bin/env bash
# ==============================================================================
# SecondBrain Remote — Phase 0: VPS Setup
# Настройка сервера Ubuntu 24.04 LTS
# Запуск: sudo bash setup-server.sh
# ==============================================================================

set -euo pipefail

# --- Цвета ---
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log()  { echo -e "${GREEN}[+]${NC} $1"; }
warn() { echo -e "${YELLOW}[!]${NC} $1"; }
err()  { echo -e "${RED}[✗]${NC} $1"; exit 1; }

# --- Проверки ---
[[ $EUID -ne 0 ]] && err "Запусти от root: sudo bash $0"
[[ ! -f /etc/os-release ]] && err "Не найден /etc/os-release"

source /etc/os-release
[[ "$ID" != "ubuntu" ]] && err "Скрипт только для Ubuntu (текущая ОС: $ID)"

SB_USER="secondbrain"
SB_HOME="/home/$SB_USER"

# ==============================================================================
# 1. Создание пользователя
# ==============================================================================
log "Создаю пользователя $SB_USER..."

if id "$SB_USER" &>/dev/null; then
    warn "Пользователь $SB_USER уже существует"
else
    adduser --disabled-password --gecos "SecondBrain" "$SB_USER"
    usermod -aG sudo "$SB_USER"
    log "Пользователь $SB_USER создан"
fi

# ==============================================================================
# 2. Обновление системы
# ==============================================================================
log "Обновляю систему..."
apt-get update -qq
apt-get upgrade -y -qq

# ==============================================================================
# 3. Базовые пакеты
# ==============================================================================
log "Устанавливаю базовые пакеты..."
apt-get install -y -qq \
    curl wget git unzip \
    build-essential \
    tmux htop \
    ufw fail2ban \
    sqlite3 \
    pandoc wkhtmltopdf \
    ffmpeg \
    jq \
    python3 python3-venv python3-pip \
    ca-certificates gnupg

# ==============================================================================
# 4. Node.js 20 (через NodeSource)
# ==============================================================================
log "Устанавливаю Node.js 20..."
if ! command -v node &>/dev/null || [[ "$(node -v | cut -d. -f1 | tr -d v)" -lt 20 ]]; then
    curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
    apt-get install -y -qq nodejs
    log "Node.js $(node -v) установлен"
else
    warn "Node.js $(node -v) уже установлен"
fi

# ==============================================================================
# 5. uv (Python package manager)
# ==============================================================================
log "Устанавливаю uv..."
if ! command -v uv &>/dev/null; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    # Добавляем в PATH для текущей сессии
    export PATH="$HOME/.local/bin:$PATH"
    log "uv установлен"
else
    warn "uv уже установлен"
fi

# Также ставим для SB_USER
su - "$SB_USER" -c 'curl -LsSf https://astral.sh/uv/install.sh | sh' || true

# ==============================================================================
# 6. Bun (для WHOOP MCP)
# ==============================================================================
log "Устанавливаю Bun..."
if ! su - "$SB_USER" -c 'command -v bun' &>/dev/null; then
    su - "$SB_USER" -c 'curl -fsSL https://bun.sh/install | bash'
    log "Bun установлен"
else
    warn "Bun уже установлен"
fi

# ==============================================================================
# 7. Claude Code CLI
# ==============================================================================
log "Устанавливаю Claude Code CLI..."
if ! command -v claude &>/dev/null; then
    npm install -g @anthropic-ai/claude-code
    log "Claude Code CLI установлен"
else
    warn "Claude Code CLI уже установлен: $(claude --version 2>/dev/null || echo 'unknown')"
fi

# ==============================================================================
# 8. faster-whisper (для транскрипции голосовых)
# ==============================================================================
log "Настраиваю faster-whisper..."
su - "$SB_USER" -c "
    python3 -m venv ~/whisper-env
    source ~/whisper-env/bin/activate
    pip install -q faster-whisper
    deactivate
"
log "faster-whisper готов"

# ==============================================================================
# 9. Безопасность — UFW
# ==============================================================================
log "Настраиваю файрвол (UFW)..."
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp comment "SSH"
ufw allow 443/tcp comment "HTTPS (web-terminal)"
ufw --force enable
log "UFW активирован: SSH (22) + HTTPS (443)"

# ==============================================================================
# 10. Безопасность — fail2ban
# ==============================================================================
log "Настраиваю fail2ban..."
cat > /etc/fail2ban/jail.local << 'JAIL'
[DEFAULT]
bantime  = 1h
findtime = 10m
maxretry = 5
backend  = systemd

[sshd]
enabled = true
port    = 22
filter  = sshd
maxretry = 3
bantime  = 24h
JAIL

systemctl enable fail2ban
systemctl restart fail2ban
log "fail2ban активирован"

# ==============================================================================
# 11. Безопасность — SSH hardening
# ==============================================================================
log "Усиливаю SSH..."
SSHD_CONFIG="/etc/ssh/sshd_config"

# Бэкап
cp "$SSHD_CONFIG" "${SSHD_CONFIG}.bak.$(date +%s)"

# Применяем настройки
declare -A SSH_SETTINGS=(
    ["PasswordAuthentication"]="no"
    ["PubkeyAuthentication"]="yes"
    ["PermitRootLogin"]="prohibit-password"
    ["MaxAuthTries"]="3"
    ["X11Forwarding"]="no"
    ["AllowTcpForwarding"]="yes"
    ["ClientAliveInterval"]="300"
    ["ClientAliveCountMax"]="2"
)

for key in "${!SSH_SETTINGS[@]}"; do
    value="${SSH_SETTINGS[$key]}"
    if grep -q "^#*${key}" "$SSHD_CONFIG"; then
        sed -i "s|^#*${key}.*|${key} ${value}|" "$SSHD_CONFIG"
    else
        echo "${key} ${value}" >> "$SSHD_CONFIG"
    fi
done

# Проверяем конфиг перед рестартом
sshd -t && systemctl restart sshd
log "SSH усилен (ключи only, root ограничен)"

# ==============================================================================
# 12. Caddy (reverse proxy)
# ==============================================================================
log "Устанавливаю Caddy..."
if ! command -v caddy &>/dev/null; then
    apt-get install -y -qq debian-keyring debian-archive-keyring apt-transport-https
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | tee /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq
    apt-get install -y -qq caddy
    log "Caddy установлен"
else
    warn "Caddy уже установлен"
fi

# ==============================================================================
# 13. ttyd (web terminal)
# ==============================================================================
log "Устанавливаю ttyd..."
if ! command -v ttyd &>/dev/null; then
    TTYD_VERSION="1.7.7"
    wget -q "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.x86_64" -O /usr/local/bin/ttyd
    chmod +x /usr/local/bin/ttyd
    log "ttyd ${TTYD_VERSION} установлен"
else
    warn "ttyd уже установлен"
fi

# ==============================================================================
# 14. Создание директорий
# ==============================================================================
log "Создаю структуру директорий..."

su - "$SB_USER" -c "
    mkdir -p ~/credentials
    mkdir -p ~/secondbrain-bot
    chmod 700 ~/credentials
"

# ==============================================================================
# 15. SSH-ключи для пользователя secondbrain
# ==============================================================================
log "Настраиваю SSH-ключи..."

SB_SSH_DIR="$SB_HOME/.ssh"
if [[ ! -d "$SB_SSH_DIR" ]]; then
    mkdir -p "$SB_SSH_DIR"
    chmod 700 "$SB_SSH_DIR"
    touch "$SB_SSH_DIR/authorized_keys"
    chmod 600 "$SB_SSH_DIR/authorized_keys"
    chown -R "$SB_USER:$SB_USER" "$SB_SSH_DIR"
    warn "Добавь свой публичный ключ в $SB_SSH_DIR/authorized_keys"
else
    warn "SSH-директория уже существует"
fi

# ==============================================================================
# Итог
# ==============================================================================
echo ""
echo "=============================================="
log "Сервер настроен!"
echo "=============================================="
echo ""
echo "Следующие шаги:"
echo "  1. Добавь SSH-ключ: echo 'ssh-ed25519 ...' >> $SB_SSH_DIR/authorized_keys"
echo "  2. Создай .env файл: cp .env.example $SB_HOME/.env && nano $SB_HOME/.env"
echo "  3. Запусти setup-mcp.sh для настройки MCP-серверов"
echo "  4. Запусти deploy.sh для деплоя сервисов"
echo ""
echo "Установлено:"
echo "  Node.js: $(node -v 2>/dev/null || echo 'n/a')"
echo "  npm:     $(npm -v 2>/dev/null || echo 'n/a')"
echo "  Python:  $(python3 --version 2>/dev/null || echo 'n/a')"
echo "  Caddy:   $(caddy version 2>/dev/null || echo 'n/a')"
echo "  tmux:    $(tmux -V 2>/dev/null || echo 'n/a')"
echo "  Claude:  $(claude --version 2>/dev/null || echo 'n/a')"
