# SecondBrain Remote

> Telegram-бот для удалённого доступа к Claude Code через VPS.
> Пиши Claude с телефона, получай проактивные уведомления, управляй задачами голосом.

## Возможности

- **Полный доступ к Claude Code** через Telegram — текстом и голосом
- **Голосовые сообщения** — транскрипция через faster-whisper (локально, бесплатно)
- **Проактивная автоматизация** — утренний дайджест, мониторинг встреч, вечерние итоги
- **Сессии с контекстом** — Claude помнит диалог в рамках сессии (таймаут настраивается)
- **Web-терминал** — доступ к полному CLI через браузер (ttyd + Caddy)
- **Git auto-sync** — двусторонняя синхронизация между VPS и GitHub каждые 15 минут
- **MCP-серверы** — Todoist, Google Calendar, Notion, Fireflies, Limitless, WHOOP, LinkedIn
- **Real-time прогресс** — видишь, какие инструменты Claude использует прямо в чате

## Архитектура

```mermaid
flowchart TB
    subgraph devices["Устройства"]
        phone["Телефон"]
        pc["ПК / Планшет"]
    end

    subgraph vps["VPS (Ubuntu)"]
        bot["Telegram Bot<br/>bot.py"]
        ttyd["Web Terminal<br/>ttyd"]
        claude["Claude Code CLI"]
        scheduler["Scheduler<br/>APScheduler"]
        sync["Git Sync<br/>cron / systemd"]
        repo["secondbrain/<br/>(git repo)"]
        mcp["MCP Servers<br/>Todoist, Calendar, Notion..."]
    end

    subgraph external["Внешние сервисы"]
        tg["Telegram API"]
        gh["GitHub"]
        services["Todoist / Calendar / Notion / ..."]
    end

    phone -->|"сообщение"| tg
    pc -->|"HTTPS"| ttyd
    tg -->|"webhook"| bot
    bot -->|"claude -p"| claude
    ttyd -->|"tmux"| claude
    scheduler -->|"по расписанию"| claude
    claude -->|"работает в"| repo
    claude -->|"вызывает"| mcp
    mcp -->|"API"| services
    sync -->|"push/pull"| gh
    bot -->|"уведомления"| tg
```

```
Текстовая схема (если Mermaid не рендерится):

Телефон ──→ Telegram API ──→ Bot (bot.py) ──→ claude -p ──→ Claude Code CLI
ПК      ──→ HTTPS        ──→ ttyd         ──→ tmux      ──→ Claude Code CLI
                                                               │
                              Scheduler (APScheduler) ─────────┘
                                                               │
                                                          secondbrain/ (git repo)
                                                          MCP серверы (Todoist, Calendar, ...)
                                                               │
                              Git Sync ──→ GitHub              │
                                                          Внешние API
```

## Требования

| Компонент | Минимум |
|-----------|---------|
| **VPS** | Ubuntu 22.04/24.04, 2 CPU, 4 GB RAM |
| **Claude** | Подписка Pro / Team / Enterprise |
| **Telegram** | Бот от @BotFather + ваш user ID |
| **GitHub** | Приватный репозиторий для SecondBrain |

## Быстрый старт

### Шаг 1. Подготовка VPS

Купите VPS у любого провайдера (Hetzner, Beget, DigitalOcean и т.д.). Рекомендуемая конфигурация — 2 CPU, 4 GB RAM, Ubuntu 24.04.

Скопируйте этот репозиторий на сервер и запустите скрипт настройки:

```bash
# На локальном компьютере — копируем файлы на VPS
scp -r secondbrain-remote/ root@YOUR_VPS_IP:/root/

# На VPS (от root)
ssh root@YOUR_VPS_IP
bash /root/secondbrain-remote/scripts/setup-server.sh
```

Скрипт `setup-server.sh` установит:
- Node.js 20, Python 3, uv, Bun
- Claude Code CLI
- faster-whisper (для голосовых)
- tmux, Caddy, ttyd
- UFW (файрвол), fail2ban, SSH hardening

### Шаг 2. Настройка секретов (.env)

```bash
cp /root/secondbrain-remote/.env.example /home/secondbrain/.env
chmod 600 /home/secondbrain/.env
nano /home/secondbrain/.env
```

Заполните все значения в `.env`:

| Переменная | Где взять |
|------------|-----------|
| `CLAUDE_CODE_OAUTH_TOKEN` | `claude setup-token` на локальном Mac/PC |
| `TELEGRAM_BOT_TOKEN` | @BotFather в Telegram |
| `TELEGRAM_ALLOWED_USERS` | Ваш Telegram user ID (узнать: @userinfobot) |
| `TODOIST_API_KEY` | Todoist Settings → Integrations → API Token |
| `NOTION_API_TOKEN` | Notion → Integrations → Create integration |
| `LIMITLESS_API_KEY` | Limitless Developer Settings |
| `FIREFLIES_TOKEN` | Fireflies → Settings → API |
| `WHOOP_EMAIL` / `WHOOP_PASSWORD` | Ваши учётные данные WHOOP |
| `TTYD_PASSWORD` | Любой надёжный пароль для web-терминала |

> **Важно:** Заполните только те MCP-серверы, которые вам нужны. Обязательные — только `CLAUDE_CODE_OAUTH_TOKEN`, `TELEGRAM_BOT_TOKEN` и `TELEGRAM_ALLOWED_USERS`.

### Шаг 3. SSH-ключ

Добавьте ваш публичный SSH-ключ для пользователя `secondbrain`:

```bash
# На локальном компьютере
cat ~/.ssh/id_ed25519.pub | ssh root@YOUR_VPS_IP \
    "cat >> /home/secondbrain/.ssh/authorized_keys"
```

### Шаг 4. Репозиторий SecondBrain

Создайте приватный репозиторий на GitHub и клонируйте его на VPS:

```bash
# На локальном компьютере — создаём репозиторий
cd ~/your-secondbrain-project
git init && git add . && git commit -m "Initial commit"
gh repo create YOUR_USERNAME/YOUR_REPO --private --source=. --push

# На VPS — от пользователя secondbrain
su - secondbrain
ssh-keygen -t ed25519
# Добавьте публичный ключ в GitHub → Settings → SSH Keys
cat ~/.ssh/id_ed25519.pub

git clone git@github.com:YOUR_USERNAME/YOUR_REPO.git ~/secondbrain
```

### Шаг 5. OAuth-токен Claude

На локальном компьютере (где у вас есть подписка Claude):

```bash
claude setup-token
```

Скопируйте полученный токен в `.env` на VPS (`CLAUDE_CODE_OAUTH_TOKEN`).

### Шаг 6. Деплой

```bash
# На VPS (от root)
cp -r /root/secondbrain-remote /home/secondbrain/
chown -R secondbrain:secondbrain /home/secondbrain/secondbrain-remote
bash /home/secondbrain/secondbrain-remote/scripts/deploy.sh
```

Скрипт `deploy.sh`:
1. Клонирует ваш SecondBrain-репозиторий (если ещё не клонирован)
2. Устанавливает Telegram-бота (venv + зависимости)
3. Копирует скрипты и конфиги
4. Регистрирует MCP-серверы
5. Создаёт и запускает systemd-сервисы
6. Настраивает cron для git sync

### Шаг 7. Проверка

```bash
# Статус сервисов
systemctl status secondbrain-bot
systemctl status ttyd
systemctl status secondbrain-sync.timer

# Проверка Claude
su - secondbrain
cd ~/secondbrain && claude -p 'Привет! Какие MCP-серверы доступны?' --output-format json

# Telegram
# Отправьте /start вашему боту
```

## Telegram-команды

| Команда | Описание |
|---------|----------|
| `/start` | Приветствие и список команд |
| `/day` | Планирование дня (календарь + задачи + WHOOP) |
| `/health` | Метрики здоровья из WHOOP |
| `/meeting <имя>` | Поиск встречи в Fireflies |
| `/inbox` | Разбор inbox из Todoist |
| `/review` | Просроченные задачи |
| `/recall <запрос>` | Поиск по памяти (Limitless) |
| `/week` | План на неделю |
| `/new` | Сброс сессии (новый контекст) |
| `/status` | Статус системы (uptime, очередь) |
| `/schedule` | Расписание автоматических задач |
| Текстовое сообщение | Передаётся в Claude как есть |
| Голосовое сообщение | Транскрипция → Claude |

## Автоматизация (tasks.yaml)

Бот автоматически выполняет задачи по расписанию:

| Задача | Расписание | Описание |
|--------|-----------|----------|
| `morning_digest` | 08:00 ежедневно | Расписание + задачи + WHOOP |
| `meeting_watcher` | Каждые 30 мин (9-20, пн-пт) | Мониторинг новых транскриптов Fireflies |
| `weekly_review` | Воскресенье, 14:00 | Итоги недели |
| `evening_recap` | 22:00 ежедневно | Итоги дня |

Расписание настраивается в `bot/tasks.yaml`. Формат — стандартный cron. Таймзона по умолчанию — `Europe/Moscow` (меняется в `bot/scheduler.py`).

## MCP-серверы

### Обязательные

Эти серверы нужны для базовой работы:

| Сервер | Назначение | Пакет |
|--------|------------|-------|
| **Context7** | Документация по библиотекам | `@upstash/context7-mcp` |

### Опциональные

Подключайте по необходимости — каждый требует свой API-ключ в `.env`:

| Сервер | Назначение | Пакет |
|--------|------------|-------|
| **Todoist** | Управление задачами | `@doist/todoist-ai` |
| **Google Calendar** | Расписание и события | `@cocal/google-calendar-mcp` |
| **Notion** | Заметки и базы данных | `@suekou/mcp-notion-server` |
| **Fireflies** | Транскрипты встреч | HTTP API |
| **Limitless** | Поиск по памяти (Pendant) | `199bio-mcp-limitless-server` |
| **WHOOP** | Метрики здоровья | `whoop-mcp` (кастомный) |
| **LinkedIn** | Лента LinkedIn | `mcp-linkedin` |

Скрипт `scripts/setup-mcp.sh` автоматически регистрирует все серверы через `claude mcp add`.

## Структура проекта

```
secondbrain-remote/
├── bot/                          # Telegram-бот
│   ├── bot.py                    # Основной бот: команды, обработчики
│   ├── claude_runner.py          # Обёртка над claude -p (stream-json)
│   ├── formatters.py             # Markdown → Telegram HTML
│   ├── voice_handler.py          # Транскрипция голосовых (faster-whisper)
│   ├── scheduler.py              # APScheduler для проактивных задач
│   ├── tasks.yaml                # Расписание автоматических задач
│   └── requirements.txt          # Python-зависимости
├── scripts/
│   ├── setup-server.sh           # Фаза 0: настройка VPS (пакеты, безопасность)
│   ├── setup-mcp.sh              # Фаза 1: регистрация MCP-серверов
│   ├── deploy.sh                 # Мастер-деплой (бот + сервисы + конфиги)
│   └── sync.sh                   # Git auto-sync (pull → commit → push)
├── configs/
│   ├── .tmux.conf                # tmux: Ctrl+A, мышь, статус-бар
│   ├── .bashrc_additions         # Алиасы (sb, sbc, sbp) + auto-tmux
│   ├── caddy/
│   │   └── Caddyfile             # Reverse proxy для web-терминала
│   └── systemd/
│       ├── secondbrain-bot.service   # Telegram-бот (auto-restart)
│       ├── ttyd.service              # Web-терминал
│       ├── secondbrain-sync.service  # Git sync (oneshot)
│       └── secondbrain-sync.timer    # Git sync (каждые 15 мин)
├── .env.example                  # Шаблон секретов
├── .gitignore
├── LICENSE                       # MIT
└── README.md
```

## Управление сервисами

```bash
# Telegram-бот
sudo systemctl start secondbrain-bot
sudo systemctl stop secondbrain-bot
sudo systemctl restart secondbrain-bot
sudo systemctl status secondbrain-bot

# Web-терминал
sudo systemctl start ttyd
sudo systemctl stop ttyd

# Git Sync
sudo systemctl start secondbrain-sync.timer
sudo systemctl stop secondbrain-sync.timer

# Перезапуск бота (быстрый способ)
# Найти PID и убить — systemd перезапустит автоматически
pgrep -f "bot.py" | xargs kill
```

## Логи и отладка

```bash
# Telegram-бот (основной лог)
journalctl -u secondbrain-bot -f

# Web-терминал
journalctl -u ttyd -f

# Git Sync
tail -f /tmp/secondbrain-sync.log

# Caddy (reverse proxy)
journalctl -u caddy -f

# Проверка Claude CLI
su - secondbrain
cd ~/secondbrain
claude -p 'Тест' --output-format json
```

## Стоимость

| Статья | Стоимость |
|--------|-----------|
| VPS (2 CPU, 4 GB RAM) | ~5-10 EUR/мес |
| Домен (опционально) | ~1 EUR/мес |
| Claude подписка | Уже оплачена (Pro/Team) |
| MCP-серверы | Бесплатно (или входят в подписки сервисов) |
| **Итого** | **~5-11 EUR/мес** |

## FAQ

**Q: Как обновить бота после изменений?**

```bash
# На VPS от root
cd /home/secondbrain/secondbrain-remote
git pull
bash scripts/deploy.sh
```

**Q: fail2ban заблокировал мой IP (Connection refused)**

Перезагрузите VPS через панель управления хостинга, затем:

```bash
ssh root@YOUR_VPS_IP
fail2ban-client set sshd unbanip YOUR_IP
```

**Q: Claude не видит MCP-серверы**

```bash
su - secondbrain
claude mcp list          # Проверить зарегистрированные серверы
bash ~/scripts/setup-mcp.sh   # Перерегистрировать
```

**Q: Бот не отвечает в Telegram**

```bash
sudo systemctl status secondbrain-bot   # Проверить статус
journalctl -u secondbrain-bot -n 50     # Последние логи
sudo systemctl restart secondbrain-bot  # Перезапустить
```

**Q: Как добавить нового пользователя?**

Добавьте его Telegram user ID в `TELEGRAM_ALLOWED_USERS` в `.env` (через запятую) и перезапустите бота.

**Q: Как изменить расписание задач?**

Отредактируйте `bot/tasks.yaml` на VPS и перезапустите бота. Формат расписания — стандартный cron (минуты, часы, день, месяц, день недели).

**Q: Web-терминал не открывается**

1. Проверьте, что ttyd запущен: `systemctl status ttyd`
2. Проверьте Caddy: `systemctl status caddy`
3. Замените `terminal.yourdomain.com` в `/etc/caddy/Caddyfile` на ваш домен
4. Если без домена — используйте SSH-туннель: `ssh -L 7681:localhost:7681 secondbrain@YOUR_VPS_IP`

## Лицензия

[MIT](LICENSE)
