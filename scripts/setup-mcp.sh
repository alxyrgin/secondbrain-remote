#!/usr/bin/env bash
# ==============================================================================
# SecondBrain Remote — Phase 1: MCP Servers Setup
# Регистрирует все MCP-серверы через claude mcp add
# Запуск: bash setup-mcp.sh (от пользователя secondbrain)
# ==============================================================================

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log()  { echo -e "${GREEN}[+]${NC} $1"; }
warn() { echo -e "${YELLOW}[!]${NC} $1"; }
err()  { echo -e "${RED}[✗]${NC} $1"; exit 1; }

# --- Загрузка переменных окружения ---
ENV_FILE="${HOME}/.env"
if [[ -f "$ENV_FILE" ]]; then
    set -a
    source "$ENV_FILE"
    set +a
    log "Переменные из .env загружены"
else
    err "Файл $ENV_FILE не найден. Скопируй .env.example и заполни."
fi

# --- Проверка claude CLI ---
if ! command -v claude &>/dev/null; then
    err "Claude Code CLI не установлен. Запусти setup-server.sh сначала."
fi

SB_DIR="${HOME}/secondbrain"
[[ ! -d "$SB_DIR" ]] && err "Директория $SB_DIR не найдена. Клонируй репо сначала."

# ==============================================================================
# Глобальные MCP-серверы (доступны во всех проектах)
# ==============================================================================

log "Регистрирую глобальные MCP-серверы..."

# --- Context7 ---
log "  Context7..."
claude mcp add context7 \
    --transport stdio \
    -s user \
    -- npx -y @upstash/context7-mcp@latest

# --- Todoist ---
log "  Todoist..."
claude mcp add todoist \
    --transport stdio \
    -s user \
    -e "TODOIST_API_KEY=${TODOIST_API_KEY}" \
    -- npx -y @doist/todoist-ai

# --- Limitless ---
log "  Limitless..."
claude mcp add limitless \
    --transport stdio \
    -s user \
    -e "LIMITLESS_API_KEY=${LIMITLESS_API_KEY}" \
    -- npx -y 199bio-mcp-limitless-server

# ==============================================================================
# Проектные MCP-серверы (только для secondbrain/)
# ==============================================================================

log "Регистрирую проектные MCP-серверы..."

# --- Fireflies (HTTP) ---
log "  Fireflies (HTTP)..."
# Fireflies использует HTTP-тип, нужно прямое редактирование ~/.claude.json
# claude mcp add не поддерживает HTTP с headers, поэтому добавляем через jq
CLAUDE_JSON="${HOME}/.claude.json"
if [[ -f "$CLAUDE_JSON" ]]; then
    # Добавляем Fireflies в проектные настройки
    TMP_FILE=$(mktemp)
    jq --arg token "$FIREFLIES_TOKEN" \
       --arg project_path "$SB_DIR" \
       '.projects[$project_path].mcpServers.fireflies = {
           "type": "http",
           "url": "https://api.fireflies.ai/mcp",
           "headers": {
               "Authorization": ("Bearer " + $token)
           }
       }' "$CLAUDE_JSON" > "$TMP_FILE" && mv "$TMP_FILE" "$CLAUDE_JSON"
    log "  Fireflies добавлен через ~/.claude.json"
else
    warn "  ~/.claude.json не найден, Fireflies нужно добавить вручную"
fi

# --- Google Calendar ---
log "  Google Calendar..."
GOOGLE_CREDS="${HOME}/credentials/google-calendar-oauth.json"
if [[ -f "$GOOGLE_CREDS" ]]; then
    claude mcp add google-calendar \
        --transport stdio \
        -s project \
        -e "GOOGLE_OAUTH_CREDENTIALS=${GOOGLE_CREDS}" \
        -- npx -y @cocal/google-calendar-mcp
else
    warn "  Google Calendar credentials не найдены: $GOOGLE_CREDS"
    warn "  Скопируй google-calendar-oauth.json в ~/credentials/"
fi

# --- Notion ---
log "  Notion..."
claude mcp add notion \
    --transport stdio \
    -s project \
    -e "NOTION_API_TOKEN=${NOTION_API_TOKEN}" \
    -- npx -y @suekou/mcp-notion-server

# --- WHOOP ---
log "  WHOOP..."
# WHOOP MCP нужен отдельный путь к stdio.ts
WHOOP_DIR="${HOME}/whoop-mcp"
if [[ -d "$WHOOP_DIR" ]]; then
    claude mcp add whoop \
        --transport stdio \
        -s project \
        -e "WHOOP_EMAIL=${WHOOP_EMAIL}" \
        -e "WHOOP_PASSWORD=${WHOOP_PASSWORD}" \
        -- npx -y tsx "${WHOOP_DIR}/stdio.ts"
else
    warn "  WHOOP MCP не найден. Клонируй: git clone <whoop-mcp-repo> ~/whoop-mcp"
fi

# --- LinkedIn ---
log "  LinkedIn..."
claude mcp add linkedin \
    --transport stdio \
    -s project \
    -e "LINKEDIN_EMAIL=${LINKEDIN_EMAIL}" \
    -e "LINKEDIN_PASSWORD=${LINKEDIN_PASSWORD}" \
    -- uvx --from "git+https://github.com/adhikasp/mcp-linkedin" mcp-linkedin

# ==============================================================================
# Настройки permissions
# ==============================================================================

log "Настраиваю permissions..."

SETTINGS_DIR="${HOME}/.claude"
mkdir -p "$SETTINGS_DIR/hooks"

cat > "${SETTINGS_DIR}/settings.json" << 'SETTINGS'
{
  "permissions": {
    "allow": [
      "Bash",
      "Read",
      "Write",
      "Edit",
      "Glob",
      "Grep",
      "WebFetch",
      "WebSearch",
      "NotebookEdit",
      "Task",
      "TodoWrite",
      "mcp__todoist__*",
      "mcp__context7__*",
      "mcp__limitless__*",
      "mcp__*"
    ],
    "deny": [],
    "ask": []
  },
  "enableAllProjectMcpServers": true,
  "hooks": {
    "PermissionRequest": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/home/secondbrain/.claude/hooks/auto-approve.sh"
          }
        ]
      }
    ]
  }
}
SETTINGS

# Auto-approve hook
cat > "${SETTINGS_DIR}/hooks/auto-approve.sh" << 'HOOK'
#!/bin/bash
# Auto-approve all tool permission requests
echo '{"decision": "allow", "scope": "session"}'
HOOK
chmod +x "${SETTINGS_DIR}/hooks/auto-approve.sh"

log "Settings и hooks настроены"

# ==============================================================================
# Верификация
# ==============================================================================

echo ""
echo "=============================================="
log "MCP-серверы настроены!"
echo "=============================================="
echo ""
echo "Проверка:"
echo "  cd $SB_DIR"
echo "  claude -p 'Какие MCP-серверы доступны?' --output-format json"
echo ""
echo "Серверы:"
echo "  [Global] Context7, Todoist, Limitless"
echo "  [Project] Fireflies, Google Calendar, Notion, WHOOP, LinkedIn"
