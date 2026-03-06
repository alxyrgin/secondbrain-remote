"""
SecondBrain Remote — Task Scheduler
APScheduler для проактивной автоматизации: утренний дайджест, мониторинг встреч и т.д.
"""

import logging
import os

import yaml
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)

TASKS_FILE = os.environ.get(
    "TASKS_FILE",
    os.path.join(os.path.dirname(__file__), "tasks.yaml"),
)


class TaskScheduler:
    """Планировщик задач на основе APScheduler + tasks.yaml."""

    def __init__(self, claude_runner, telegram_notify_fn):
        """
        Args:
            claude_runner: ClaudeRunner instance
            telegram_notify_fn: async fn(text) для отправки уведомлений
        """
        self.claude_runner = claude_runner
        self.notify = telegram_notify_fn
        self.scheduler = AsyncIOScheduler(timezone="Europe/Moscow")
        self._tasks_config = {}

    async def start(self):
        """Загружает задачи и запускает планировщик."""
        self._load_tasks()
        self._register_jobs()
        self.scheduler.start()
        logger.info(f"Scheduler started with {len(self._tasks_config)} tasks")

    async def stop(self):
        """Останавливает планировщик."""
        self.scheduler.shutdown(wait=False)
        logger.info("Scheduler stopped")

    def reload(self):
        """Перезагружает конфигурацию задач."""
        self.scheduler.remove_all_jobs()
        self._load_tasks()
        self._register_jobs()
        logger.info(f"Scheduler reloaded with {len(self._tasks_config)} tasks")

    def _load_tasks(self):
        """Загружает задачи из tasks.yaml."""
        if not os.path.exists(TASKS_FILE):
            logger.warning(f"Tasks file not found: {TASKS_FILE}")
            self._tasks_config = {}
            return

        with open(TASKS_FILE) as f:
            data = yaml.safe_load(f)

        self._tasks_config = data.get("tasks", {})
        logger.info(f"Loaded {len(self._tasks_config)} task configs")

    def _register_jobs(self):
        """Регистрирует задачи в APScheduler."""
        for task_name, config in self._tasks_config.items():
            if not config.get("enabled", True):
                logger.info(f"Task '{task_name}' disabled, skipping")
                continue

            schedule = config.get("schedule")
            if not schedule:
                logger.warning(f"Task '{task_name}' has no schedule, skipping")
                continue

            trigger = self._parse_cron(schedule)
            if not trigger:
                continue

            self.scheduler.add_job(
                self._execute_task,
                trigger=trigger,
                args=[task_name, config],
                id=task_name,
                replace_existing=True,
                misfire_grace_time=300,  # 5 мин допустимая задержка
            )
            logger.info(f"Registered task '{task_name}': {schedule}")

    def _parse_cron(self, schedule: str) -> CronTrigger | None:
        """Парсит cron-выражение в CronTrigger."""
        parts = schedule.split()
        if len(parts) != 5:
            logger.error(f"Invalid cron expression: {schedule}")
            return None

        try:
            return CronTrigger(
                minute=parts[0],
                hour=parts[1],
                day=parts[2],
                month=parts[3],
                day_of_week=parts[4],
            )
        except Exception as e:
            logger.error(f"Failed to parse cron '{schedule}': {e}")
            return None

    async def _execute_task(self, task_name: str, config: dict):
        """Выполняет запланированную задачу."""
        prompt = config.get("prompt", "")
        only_if_result = config.get("only_if_result", False)
        max_budget = config.get("max_budget_usd", 0.5)

        logger.info(f"Executing scheduled task: {task_name}")

        try:
            result = await self.claude_runner.run(
                prompt=prompt,
                max_budget=max_budget,
            )

            if result.is_error:
                logger.error(f"Task '{task_name}' error: {result.text[:200]}")
                await self.notify(f"Ошибка в задаче '{task_name}':\n{result.text[:500]}")
                return

            # Пропускаем пустые результаты, если only_if_result
            if only_if_result and not result.text.strip():
                logger.info(f"Task '{task_name}': no result, skipping notification")
                return

            # Проверяем, что результат не просто «ничего нового»
            if only_if_result and _is_empty_result(result.text):
                logger.info(f"Task '{task_name}': empty result, skipping")
                return

            await self.notify(
                f"**{_task_title(task_name)}**\n\n{result.text}"
            )
            logger.info(
                f"Task '{task_name}' completed: "
                f"${result.cost_usd:.3f}, {result.duration_sec:.1f}s"
            )

        except Exception as e:
            logger.exception(f"Task '{task_name}' failed: {e}")
            await self.notify(f"Сбой задачи '{task_name}': {str(e)[:200]}")

    def get_status(self) -> str:
        """Возвращает статус планировщика."""
        jobs = self.scheduler.get_jobs()
        if not jobs:
            return "Нет запланированных задач"

        lines = ["**Запланированные задачи:**\n"]
        for job in jobs:
            next_run = job.next_run_time
            next_str = next_run.strftime("%d.%m %H:%M") if next_run else "n/a"
            lines.append(f"- {job.id}: следующий запуск {next_str}")
        return "\n".join(lines)


def _task_title(task_name: str) -> str:
    """Конвертирует snake_case в заголовок."""
    titles = {
        "morning_digest": "Утренний дайджест",
        "meeting_watcher": "Мониторинг встреч",
        "weekly_review": "Еженедельный обзор",
        "evening_recap": "Вечерний кайдзен",
    }
    return titles.get(task_name, task_name.replace("_", " ").title())


def _is_empty_result(text: str) -> bool:
    """Проверяет, содержит ли ответ полезную информацию."""
    text_lower = text.strip().lower()
    # Явный маркер пустого результата
    if text_lower in ("no_result", "no result"):
        return True
    empty_markers = [
        "нет новых",
        "ничего нового",
        "новых транскриптов не найдено",
        "не найдено",
        "не обнаружено",
        "no new",
        "nothing found",
        "no transcripts",
        "no meetings",
    ]
    return any(marker in text_lower for marker in empty_markers)
