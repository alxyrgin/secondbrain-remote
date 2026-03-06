#!/usr/bin/env bash
# ==============================================================================
# SecondBrain Remote — Git Auto-Sync
# Запуск: cron каждые 15 мин
# Лог: /tmp/secondbrain-sync.log
# ==============================================================================

set -uo pipefail

SB_DIR="${HOME}/secondbrain"
LOG="/tmp/secondbrain-sync.log"
LOCK="/tmp/secondbrain-sync.lock"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> "$LOG"; }

# --- Lock (предотвращает параллельный запуск) ---
if [[ -f "$LOCK" ]]; then
    LOCK_PID=$(cat "$LOCK" 2>/dev/null)
    if kill -0 "$LOCK_PID" 2>/dev/null; then
        log "SKIP: sync already running (PID $LOCK_PID)"
        exit 0
    else
        log "WARN: stale lock removed (PID $LOCK_PID)"
        rm -f "$LOCK"
    fi
fi

echo $$ > "$LOCK"
trap 'rm -f "$LOCK"' EXIT

# --- Проверки ---
if [[ ! -d "$SB_DIR/.git" ]]; then
    log "ERROR: $SB_DIR is not a git repository"
    exit 1
fi

cd "$SB_DIR" || exit 1

# --- Загрузка переменных для git ---
if [[ -f "$HOME/.env" ]]; then
    set -a; source "$HOME/.env"; set +a
fi

# ==============================================================================
# 1. Pull (получаем изменения с GitHub)
# ==============================================================================
log "Starting sync..."

# Проверяем, нет ли незакоммиченных изменений в отслеживаемых файлах
if ! git diff --quiet HEAD 2>/dev/null; then
    # Есть изменения — сначала stash, потом pull, потом unstash
    log "Stashing local changes..."
    git stash push -m "auto-sync-stash-$(date +%s)" --include-untracked
    STASHED=true
else
    STASHED=false
fi

# Pull с rebase
if git pull --rebase origin main 2>> "$LOG"; then
    log "Pull: OK"
else
    log "Pull: FAILED (possible conflict)"
    # При конфликте — abort rebase и восстанавливаем
    git rebase --abort 2>/dev/null || true
    if [[ "$STASHED" == "true" ]]; then
        git stash pop 2>/dev/null || true
    fi
    log "Pull aborted, local state restored"
    exit 1
fi

# Unstash
if [[ "$STASHED" == "true" ]]; then
    if git stash pop 2>> "$LOG"; then
        log "Unstash: OK"
    else
        log "Unstash: CONFLICT — stash preserved"
        # Стэш остаётся для ручного разрешения
    fi
fi

# ==============================================================================
# 2. Commit автогенерированных файлов
# ==============================================================================

# Проверяем, есть ли новые/изменённые файлы
CHANGES=$(git status --porcelain 2>/dev/null)

if [[ -z "$CHANGES" ]]; then
    log "No changes to commit"
    log "Sync complete"
    exit 0
fi

# Автоматически коммитим только определённые директории
AUTO_DIRS=(
    "Meetings/"
    "Notes/"
    "Reviews/"
    "Data/"
    "Goals/"
    "Context/"
)

FILES_TO_ADD=()
for dir in "${AUTO_DIRS[@]}"; do
    if echo "$CHANGES" | grep -q "$dir"; then
        FILES_TO_ADD+=("$dir")
    fi
done

# Также добавляем .md файлы в корне (если изменились)
while IFS= read -r line; do
    file=$(echo "$line" | sed 's/^...//')
    if [[ "$file" == *.md ]] && [[ ! "$file" == */* ]]; then
        FILES_TO_ADD+=("$file")
    fi
done <<< "$CHANGES"

if [[ ${#FILES_TO_ADD[@]} -eq 0 ]]; then
    log "No auto-sync files changed"
    log "Sync complete"
    exit 0
fi

# Добавляем файлы
for f in "${FILES_TO_ADD[@]}"; do
    git add "$f" 2>/dev/null
done

# Проверяем, есть ли что коммитить
if git diff --cached --quiet 2>/dev/null; then
    log "Nothing staged to commit"
    log "Sync complete"
    exit 0
fi

# Формируем сообщение коммита
CHANGED_DIRS=$(git diff --cached --name-only | sed 's|/.*||' | sort -u | tr '\n' ', ' | sed 's/,$//')
COMMIT_MSG="auto: sync from VPS (${CHANGED_DIRS})"

git commit -m "$COMMIT_MSG" 2>> "$LOG"
log "Committed: $COMMIT_MSG"

# ==============================================================================
# 3. Push
# ==============================================================================
if git push origin main 2>> "$LOG"; then
    log "Push: OK"
else
    log "Push: FAILED"
fi

log "Sync complete"

# ==============================================================================
# 4. Ротация логов (хранить последние 1000 строк)
# ==============================================================================
if [[ -f "$LOG" ]] && [[ $(wc -l < "$LOG") -gt 1000 ]]; then
    tail -500 "$LOG" > "${LOG}.tmp" && mv "${LOG}.tmp" "$LOG"
fi
