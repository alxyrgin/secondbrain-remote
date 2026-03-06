"""
SecondBrain Remote — Claude Code CLI Runner
Обёртка над `claude -p` с стримингом прогресса для Telegram.
"""

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import AsyncGenerator, Callable, Awaitable

logger = logging.getLogger(__name__)

SB_DIR = os.environ.get("SB_DIR", os.path.expanduser("~/secondbrain"))
MAX_BUDGET_USD = float(os.environ.get("CLAUDE_MAX_BUDGET", "1.00"))
CLAUDE_TIMEOUT = int(os.environ.get("CLAUDE_TIMEOUT", "300"))

# Префикс для всех промптов — компактный формат для Telegram
TG_PROMPT_PREFIX = (
    "[ФОРМАТ: Telegram. Ответ КОМПАКТНЫЙ — максимум 2000 символов. "
    "Без markdown-таблиц — используй списки. "
    "Без Mermaid-диаграмм. Без длинных вступлений. Сразу к делу. "
    "Типографика: кавычки-ёлочки («»), длинное тире (—), "
    "после двоеточия в пояснениях — строчная буква. "
    "СПИСКИ: только с буллетами (• пункт), НИКОГДА не используй дефисы (- пункт). "
    "ЗАГОЛОВКИ-СЕКЦИИ (типа «Горящие p1:», «Важные p2:», «На сегодня:»): "
    "после заголовка — пустая строка перед списком. "
    "ЭМОДЗИ: используй аккуратно для структурности — "
    "по одному эмодзи перед заголовками секций (📅, 🔥, ✅, 💡, ⏰, 📋, 🎯). "
    "Не перебарщивай — максимум 5-7 эмодзи на весь ответ, только у заголовков.]\n\n"
)

# Красивые имена MCP-серверов
MCP_DISPLAY_NAMES = {
    "todoist": "Todoist",
    "google-calendar": "Google Calendar",
    "google_calendar": "Google Calendar",
    "notion": "Notion",
    "fireflies": "Fireflies",
    "limitless": "Limitless",
    "whoop": "WHOOP",
    "linkedin": "LinkedIn",
    "context7": "Context7",
}


@dataclass
class ProgressEvent:
    """Событие прогресса для отображения в Telegram."""
    event_type: str  # "thinking", "tool_call", "tool_result", "text", "done", "error"
    detail: str = ""
    tool_name: str = ""


@dataclass
class ClaudeResult:
    """Результат вызова Claude CLI."""
    text: str
    session_id: str | None = None
    cost_usd: float = 0.0
    duration_sec: float = 0.0
    is_error: bool = False
    raw_output: str = ""


# Тип колбека для прогресса
ProgressCallback = Callable[[ProgressEvent], Awaitable[None]]


class ClaudeRunner:
    """
    Менеджер запуска Claude Code CLI.
    Поддерживает стриминг прогресса через stream-json.
    Использует asyncio.Queue для сериализации (STDIO MCP = 1 клиент).
    """

    def __init__(self):
        self._queue: asyncio.Queue = asyncio.Queue()
        self._running = False
        self._worker_task: asyncio.Task | None = None

    async def start(self):
        if self._running:
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._worker())
        logger.info("ClaudeRunner worker started")

    async def stop(self):
        self._running = False
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        logger.info("ClaudeRunner worker stopped")

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        continue_session: bool = False,
        max_budget: float | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ClaudeResult:
        """Ставит запрос в очередь и ждёт результат."""
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        await self._queue.put((prompt, session_id, continue_session, max_budget, on_progress, future))
        return await future

    async def _worker(self):
        while self._running:
            try:
                prompt, session_id, continue_session, max_budget, on_progress, future = \
                    await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            try:
                result = await self._execute_streaming(
                    prompt, session_id, continue_session, max_budget, on_progress
                )
                future.set_result(result)
            except Exception as e:
                logger.exception(f"ClaudeRunner error: {e}")
                future.set_result(ClaudeResult(
                    text=f"Ошибка: {str(e)}",
                    is_error=True,
                ))
            finally:
                self._queue.task_done()

    async def _execute_streaming(
        self,
        prompt: str,
        session_id: str | None,
        continue_session: bool,
        max_budget: float | None,
        on_progress: ProgressCallback | None,
    ) -> ClaudeResult:
        """Выполняет claude -p с stream-json и отдаёт прогресс."""
        budget = max_budget or MAX_BUDGET_USD
        full_prompt = TG_PROMPT_PREFIX + prompt

        cmd = [
            "claude",
            "-p", full_prompt,
            "--output-format", "stream-json",
            "--verbose",
            "--max-turns", "50",
            "--dangerously-skip-permissions",
        ]

        if budget > 0:
            cmd.extend(["--max-budget-usd", str(budget)])

        if session_id:
            cmd.extend(["--resume", session_id])
        elif continue_session:
            cmd.append("--continue")

        logger.info(f"Executing (stream): {' '.join(cmd[:6])}... (budget: ${budget})")
        start_time = time.time()

        if on_progress:
            await on_progress(ProgressEvent("thinking", "Думаю..."))

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=SB_DIR,
                limit=10 * 1024 * 1024,  # 10MB — stream-json может давать огромные строки
            )
        except Exception as e:
            return ClaudeResult(text=f"Не удалось запустить Claude: {e}", is_error=True)

        # Читаем stdout построчно (stream-json = по строке на событие)
        result_text = ""
        session_id_out = None
        cost_usd = 0.0
        tools_called = []

        try:
            while True:
                try:
                    line = await asyncio.wait_for(
                        process.stdout.readline(),
                        timeout=CLAUDE_TIMEOUT,
                    )
                except asyncio.TimeoutError:
                    process.kill()
                    return ClaudeResult(
                        text=f"Таймаут ({CLAUDE_TIMEOUT}с)",
                        is_error=True,
                        duration_sec=time.time() - start_time,
                    )

                if not line:
                    break

                line_str = line.decode("utf-8", errors="replace").strip()
                if not line_str:
                    continue

                # Парсим JSON-событие
                try:
                    event = json.loads(line_str)
                except json.JSONDecodeError:
                    continue

                # Обрабатываем событие
                await self._handle_stream_event(
                    event, on_progress, tools_called
                )

                # Собираем финальный результат
                if event.get("type") == "result":
                    result_text = event.get("result", "")
                    session_id_out = event.get("session_id")
                    cost_usd = event.get("total_cost_usd", 0.0)

        except Exception as e:
            logger.exception(f"Stream processing error: {e}")

        # Ждём завершения процесса
        await process.wait()
        duration = time.time() - start_time

        if process.returncode != 0 and not result_text:
            stderr = await process.stderr.read()
            error_text = stderr.decode("utf-8", errors="replace")
            return ClaudeResult(
                text=f"Ошибка Claude (код {process.returncode}): {error_text[:500]}",
                is_error=True,
                duration_sec=duration,
            )

        if on_progress:
            await on_progress(ProgressEvent("done"))

        return ClaudeResult(
            text=result_text or "Пустой ответ",
            session_id=session_id_out,
            cost_usd=cost_usd,
            duration_sec=duration,
        )

    async def _handle_stream_event(
        self,
        event: dict,
        on_progress: ProgressCallback | None,
        tools_called: list,
    ):
        """Обрабатывает одно событие из stream-json."""
        if not on_progress:
            return

        event_type = event.get("type", "")

        # Вызов инструмента (MCP)
        if event_type == "assistant":
            message = event.get("message", {})
            content = message.get("content", [])
            if isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_use":
                        tool_name = block.get("name", "")
                        display = _format_tool_name(tool_name)
                        if display not in tools_called:
                            tools_called.append(display)
                        await on_progress(ProgressEvent(
                            "tool_call",
                            detail=display,
                            tool_name=tool_name,
                        ))
                    elif block.get("type") == "text":
                        text = block.get("text", "")
                        if text and len(text) > 10:
                            # Короткий превью что Claude пишет
                            preview = text[:60] + "..." if len(text) > 60 else text
                            await on_progress(ProgressEvent(
                                "text",
                                detail=preview,
                            ))


def _format_tool_name(tool_name: str) -> str:
    """Форматирует имя инструмента для отображения."""
    # mcp__todoist__find-tasks → Todoist: find-tasks
    if tool_name.startswith("mcp__"):
        parts = tool_name.split("__", 2)
        if len(parts) >= 3:
            server = parts[1]
            action = parts[2]
            display_server = MCP_DISPLAY_NAMES.get(server, server)
            return f"{display_server} → {action}"
        elif len(parts) >= 2:
            server = parts[1]
            return MCP_DISPLAY_NAMES.get(server, server)

    # Встроенные инструменты
    builtin_names = {
        "Read": "Чтение файла",
        "Write": "Запись файла",
        "Edit": "Редактирование",
        "Glob": "Поиск файлов",
        "Grep": "Поиск в коде",
        "Bash": "Команда",
        "WebSearch": "Поиск в интернете",
        "WebFetch": "Загрузка страницы",
    }
    return builtin_names.get(tool_name, tool_name)
