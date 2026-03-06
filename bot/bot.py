"""
SecondBrain Remote — Telegram Bot
Основной бот: обработка текста, голосовых, команд.
Интеграция с Claude Code CLI через ClaudeRunner.
"""

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta

import aiosqlite
from dotenv import load_dotenv
from telegram import Update, Message
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from claude_runner import ClaudeRunner, ClaudeResult, ProgressEvent, SB_DIR
from formatters import create_file_message, format_for_telegram
from scheduler import TaskScheduler
from voice_handler import transcribe_voice

# --- Конфигурация ---
load_dotenv(os.path.expanduser("~/.env"))

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
ALLOWED_USERS = set(
    int(uid.strip())
    for uid in os.environ.get("TELEGRAM_ALLOWED_USERS", "").split(",")
    if uid.strip()
)
SESSION_TIMEOUT_HOURS = int(os.environ.get("SESSION_TIMEOUT_HOURS", "2"))
DB_PATH = os.environ.get("BOT_DB_PATH", os.path.expanduser("~/secondbrain-bot/sessions.db"))

# --- Логирование ---
logging.basicConfig(
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("secondbrain-bot")

# --- Глобальные объекты ---
claude_runner = ClaudeRunner()
scheduler: TaskScheduler | None = None
bot_start_time = time.time()

# Расширения файлов для автоотправки в Telegram
_FILE_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".csv", ".pptx", ".zip", ".png", ".jpg"}


def _extract_file_paths(text: str) -> list[str]:
    """Ищет пути к файлам в ответе Claude и возвращает те, что существуют на диске."""
    paths = []
    # Паттерн: любой путь с расширением файла (абсолютный или относительный)
    pattern = re.compile(
        r"(?:^|[\s:])([A-Za-z/][^\s\n<>\"')\]]*\.(?:" +
        "|".join(ext.lstrip(".") for ext in _FILE_EXTENSIONS) +
        r"))\b",
        re.MULTILINE,
    )
    for match in pattern.finditer(text):
        raw_path = match.group(1).rstrip(".,;:)")
        # Резолвим относительные пути через SB_DIR
        if not os.path.isabs(raw_path):
            full_path = os.path.join(SB_DIR, raw_path)
        else:
            full_path = raw_path
        if os.path.isfile(full_path) and full_path not in paths:
            paths.append(full_path)
    return paths


async def _send_files(chat, paths: list[str]):
    """Отправляет найденные файлы как документы в Telegram."""
    for path in paths:
        try:
            with open(path, "rb") as f:
                await chat.send_document(
                    document=f,
                    caption=os.path.basename(path),
                )
            logger.info(f"Sent file: {path}")
        except Exception as e:
            logger.warning(f"Failed to send file {path}: {e}")


# ==============================================================================
# Прогресс-сообщение (real-time обновление в Telegram)
# ==============================================================================

class ProgressMessage:
    """
    Управляет одним Telegram-сообщением с прогрессом.
    Редактирует его в реальном времени по мере работы Claude.
    """

    MIN_EDIT_INTERVAL = 1.5  # Минимум между edit-ами (Telegram rate limit)

    def __init__(self, message: Message):
        self._message = message
        self._tools_called: list[str] = []
        self._last_edit_time: float = 0
        self._pending_text: str | None = None
        self._edit_lock = asyncio.Lock()

    async def on_progress(self, event: ProgressEvent):
        """Колбек для ClaudeRunner — обновляет прогресс-сообщение."""
        if event.event_type == "thinking":
            await self._safe_edit("🧠 <i>Думаю...</i>")

        elif event.event_type == "tool_call":
            if event.detail not in self._tools_called:
                self._tools_called.append(event.detail)
            text = self._build_progress_text()
            await self._throttled_edit(text)

        elif event.event_type == "text":
            # Claude пишет текст — показываем превью
            text = self._build_progress_text(status=f"✍️ {event.detail}")
            await self._throttled_edit(text)

        elif event.event_type == "done":
            pass  # Финальный результат отправляется отдельно

        elif event.event_type == "error":
            await self._safe_edit(f"❌ {event.detail}")

    def _build_progress_text(self, status: str | None = None) -> str:
        """Собирает текст прогресса."""
        lines = ["🧠 <i>Обрабатываю запрос...</i>\n"]
        for tool in self._tools_called:
            lines.append(f"  ✓ {tool}")
        if status:
            lines.append(f"\n{status}")
        return "\n".join(lines)

    async def _throttled_edit(self, text: str):
        """Редактирует с throttle — не чаще MIN_EDIT_INTERVAL."""
        now = time.time()
        if now - self._last_edit_time < self.MIN_EDIT_INTERVAL:
            self._pending_text = text
            return
        await self._safe_edit(text)

    async def _safe_edit(self, text: str):
        """Безопасное редактирование сообщения."""
        async with self._edit_lock:
            self._pending_text = None
            try:
                await self._message.edit_text(text, parse_mode=ParseMode.HTML)
                self._last_edit_time = time.time()
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after)
                try:
                    await self._message.edit_text(text, parse_mode=ParseMode.HTML)
                    self._last_edit_time = time.time()
                except Exception:
                    pass
            except BadRequest as e:
                # "Message is not modified" — игнорируем
                if "not modified" not in str(e).lower():
                    logger.warning(f"Edit failed: {e}")
            except Exception as e:
                logger.warning(f"Edit failed: {e}")

    async def flush_pending(self):
        """Отправляет отложенное обновление, если есть."""
        if self._pending_text:
            await self._safe_edit(self._pending_text)

    async def show_result(self, result: ClaudeResult):
        """
        Показывает финальный результат.
        Если помещается — редактирует прогресс-сообщение.
        Если нет — удаляет прогресс и отправляет новые сообщения.
        """
        await self.flush_pending()

        messages = format_for_telegram(result.text)

        # Добавляем стоимость и время к последнему сообщению
        footer = f"\n\n<i>⏱ {result.duration_sec:.0f}с"
        if result.cost_usd > 0:
            footer += f" · ${result.cost_usd:.2f}"
        footer += "</i>"

        # Если один короткий ответ — редактируем прогресс-сообщение
        if len(messages) == 1 and len(messages[0]) + len(footer) <= 4096:
            final_text = messages[0] + footer
            await self._safe_edit(final_text)
            return

        # Если слишком много частей — файл
        if len(messages) > 5:
            # Удаляем прогресс
            await self._try_delete()
            doc = create_file_message(result.text)
            await self._message.chat.send_message(
                text=messages[0][:4000] + footer,
                parse_mode=ParseMode.HTML,
            )
            await self._message.chat.send_document(
                document=doc,
                caption=f"Полный ответ ({len(result.text)} символов)",
            )
            return

        # Несколько частей — первую в прогресс, остальные новыми
        await self._safe_edit(messages[0])
        for msg in messages[1:]:
            try:
                await self._message.chat.send_message(
                    text=msg, parse_mode=ParseMode.HTML,
                )
            except BadRequest:
                clean = re.sub(r"<[^>]+>", "", msg)
                await self._message.chat.send_message(text=clean)
            except Exception as e:
                logger.error(f"Failed to send part: {e}")

        # Футер — в последнее сообщение
        try:
            await self._message.chat.send_message(
                text=footer.strip(), parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

    async def show_error(self, error_text: str):
        """Показывает ошибку."""
        await self.flush_pending()
        await self._safe_edit(f"❌ {error_text}")

    async def _try_delete(self):
        """Пытается удалить прогресс-сообщение."""
        try:
            await self._message.delete()
        except Exception:
            pass


# ==============================================================================
# База данных сессий (SQLite)
# ==============================================================================

async def init_db():
    """Создаёт таблицу сессий, если не существует."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                user_id INTEGER PRIMARY KEY,
                session_id TEXT,
                last_activity TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.commit()


async def get_session(user_id: int) -> str | None:
    """Получает session_id для пользователя. None если сессия устарела."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT session_id, last_activity FROM sessions WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()

    if not row:
        return None

    session_id, last_activity_str = row
    try:
        last_activity = datetime.fromisoformat(last_activity_str)
    except (ValueError, TypeError):
        return None

    # Проверяем таймаут
    if datetime.now() - last_activity > timedelta(hours=SESSION_TIMEOUT_HOURS):
        return None

    return session_id


async def save_session(user_id: int, session_id: str):
    """Сохраняет session_id для пользователя."""
    if not session_id:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO sessions (user_id, session_id, last_activity)
               VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                   session_id = excluded.session_id,
                   last_activity = excluded.last_activity""",
            (user_id, session_id, datetime.now().isoformat()),
        )
        await db.commit()


async def clear_session(user_id: int):
    """Удаляет сессию пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        await db.commit()


# ==============================================================================
# Авторизация
# ==============================================================================

def is_authorized(user_id: int) -> bool:
    """Проверяет, есть ли пользователь в whitelist."""
    if not ALLOWED_USERS:
        logger.warning("TELEGRAM_ALLOWED_USERS is empty — all users blocked!")
        return False
    return user_id in ALLOWED_USERS


# ==============================================================================
# Обработчики команд
# ==============================================================================

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /start."""
    if not is_authorized(update.effective_user.id):
        await update.message.reply_text("Доступ запрещён.")
        return

    await update.message.reply_text(
        "<b>SecondBrain Bot</b>\n\n"
        "Я — интерфейс к твоей системе SecondBrain.\n\n"
        "<b>Команды:</b>\n"
        "/day — спланировать день\n"
        "/health — метрики WHOOP\n"
        "/meeting &lt;имя&gt; — найти встречу\n"
        "/inbox — разбор inbox\n"
        "/review — просроченные задачи\n"
        "/recall &lt;запрос&gt; — поиск по памяти\n"
        "/week — план недели\n"
        "/new — новая сессия\n"
        "/status — статус системы\n"
        "/schedule — расписание задач\n\n"
        "Или просто напиши сообщение — передам в Claude.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сброс сессии — новый контекст."""
    if not is_authorized(update.effective_user.id):
        return

    await clear_session(update.effective_user.id)
    await update.message.reply_text("Сессия сброшена. Начинаем с чистого листа.")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Статус системы."""
    if not is_authorized(update.effective_user.id):
        return

    uptime_sec = time.time() - bot_start_time
    hours = int(uptime_sec // 3600)
    minutes = int((uptime_sec % 3600) // 60)

    queue_size = claude_runner._queue.qsize()
    schedule_status = scheduler.get_status() if scheduler else "Scheduler не запущен"

    status_text = (
        f"<b>SecondBrain Status</b>\n\n"
        f"Uptime: {hours}ч {minutes}мин\n"
        f"Очередь: {queue_size} запрос(ов)\n\n"
        f"{schedule_status}"
    )
    await update.message.reply_text(status_text, parse_mode=ParseMode.HTML)


async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Расписание автоматических задач."""
    if not is_authorized(update.effective_user.id):
        return

    if scheduler:
        await update.message.reply_text(
            scheduler.get_status(), parse_mode=ParseMode.HTML
        )
    else:
        await update.message.reply_text("Scheduler не запущен.")


# --- Шорткаты для SecondBrain команд ---

async def _run_claude(update: Update, prompt: str):
    """
    Общий обработчик: отправляет запрос в Claude с прогрессом.
    Создаёт прогресс-сообщение и обновляет его в реальном времени.
    """
    if not is_authorized(update.effective_user.id):
        return

    # Отправляем начальное прогресс-сообщение
    progress_msg = await update.message.reply_text(
        "🧠 <i>Думаю...</i>", parse_mode=ParseMode.HTML,
    )
    progress = ProgressMessage(progress_msg)

    try:
        session_id = await get_session(update.effective_user.id)

        result = await claude_runner.run(
            prompt=prompt,
            session_id=session_id,
            continue_session=session_id is not None,
            on_progress=progress.on_progress,
        )

        if result.session_id:
            await save_session(update.effective_user.id, result.session_id)

        if result.is_error:
            await progress.show_error(result.text)
        else:
            await progress.show_result(result)
            # Автоотправка файлов, упомянутых в ответе
            file_paths = _extract_file_paths(result.text)
            if file_paths:
                await _send_files(update.message.chat, file_paths)

    except Exception as e:
        logger.exception(f"Run failed: {e}")
        await progress.show_error(f"Ошибка: {str(e)[:200]}")


async def cmd_day(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_claude(update, "/day")


async def cmd_health(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_claude(update, "/health")


async def cmd_inbox(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_claude(update, "/inbox")


async def cmd_review(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_claude(update, "/review")


async def cmd_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_claude(update, "/week")


async def cmd_meeting(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Поиск встречи: /meeting <имя или тема>."""
    if not is_authorized(update.effective_user.id):
        return

    args = " ".join(context.args) if context.args else ""
    if not args:
        await update.message.reply_text("Укажи имя или тему: /meeting Дмитрий")
        return

    await _run_claude(update, f"/meeting {args}")


async def cmd_recall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Поиск по памяти: /recall <запрос>."""
    if not is_authorized(update.effective_user.id):
        return

    args = " ".join(context.args) if context.args else ""
    if not args:
        await update.message.reply_text("Укажи что искать: /recall обсуждение бюджета")
        return

    await _run_claude(update, f"/recall {args}")


# ==============================================================================
# Обработчики сообщений
# ==============================================================================

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка текстовых сообщений — передаёт в Claude."""
    user_id = update.effective_user.id
    if not is_authorized(user_id):
        await update.message.reply_text("Доступ запрещён.")
        return

    text = update.message.text
    if not text:
        return

    logger.info(f"User {user_id}: {text[:100]}...")
    await _run_claude(update, text)


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка голосовых сообщений — транскрипция + Claude."""
    user_id = update.effective_user.id
    if not is_authorized(user_id):
        return

    logger.info(f"User {user_id}: voice message ({update.message.voice.duration}s)")

    # Скачиваем голосовое
    await update.message.chat.send_action(ChatAction.TYPING)
    voice_file = await update.message.voice.get_file()
    voice_data = await voice_file.download_as_bytearray()

    # Транскрибируем
    try:
        text = await transcribe_voice(bytes(voice_data))
    except Exception as e:
        logger.exception(f"Transcription failed: {e}")
        await update.message.reply_text(f"Не удалось распознать: {str(e)[:200]}")
        return

    if not text:
        await update.message.reply_text("Не удалось распознать речь.")
        return

    # Подтверждаем распознанный текст
    await update.message.reply_text(f"🎤 <i>{text}</i>", parse_mode=ParseMode.HTML)

    # Передаём в Claude с прогрессом
    await _run_claude(update, text)


# ==============================================================================
# Функция уведомлений для Scheduler
# ==============================================================================

_application: Application | None = None


async def send_notification(text: str):
    """Отправляет уведомление всем авторизованным пользователям."""
    if not _application:
        logger.warning("Application not ready, can't send notification")
        return

    messages = format_for_telegram(text)
    for user_id in ALLOWED_USERS:
        for msg in messages:
            try:
                await _application.bot.send_message(
                    chat_id=user_id,
                    text=msg,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as e:
                logger.error(f"Failed to notify user {user_id}: {e}")
                try:
                    await _application.bot.send_message(
                        chat_id=user_id, text=msg
                    )
                except Exception:
                    pass


# ==============================================================================
# Main
# ==============================================================================

async def post_init(application: Application):
    """Инициализация после запуска бота."""
    global _application, scheduler

    _application = application

    # Инициализация БД
    await init_db()

    # Запуск ClaudeRunner
    await claude_runner.start()

    # Запуск Scheduler
    scheduler = TaskScheduler(claude_runner, send_notification)
    await scheduler.start()

    logger.info("Bot fully initialized")


async def post_shutdown(application: Application):
    """Очистка при остановке."""
    if scheduler:
        await scheduler.stop()
    await claude_runner.stop()
    logger.info("Bot shutdown complete")


def main():
    """Точка входа."""
    if not TELEGRAM_BOT_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN not set")

    if not ALLOWED_USERS:
        logger.warning("TELEGRAM_ALLOWED_USERS is empty — no users will be authorized!")

    # Создаём приложение
    app = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    # Команды
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CommandHandler("day", cmd_day))
    app.add_handler(CommandHandler("health", cmd_health))
    app.add_handler(CommandHandler("inbox", cmd_inbox))
    app.add_handler(CommandHandler("review", cmd_review))
    app.add_handler(CommandHandler("week", cmd_week))
    app.add_handler(CommandHandler("meeting", cmd_meeting))
    app.add_handler(CommandHandler("recall", cmd_recall))

    # Сообщения
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))

    # Запуск
    logger.info("Starting SecondBrain Bot...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
