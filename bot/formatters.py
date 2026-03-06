"""
SecondBrain Remote — Telegram Formatters
Форматирование ответов Claude для Telegram (HTML mode).
"""

import io
import re

# Лимит сообщения Telegram
TG_MAX_LENGTH = 4096


def format_for_telegram(text: str) -> list[str]:
    """
    Форматирует текст для Telegram.
    Конвертирует Markdown → HTML, разбивает длинные сообщения.

    Returns:
        Список сообщений (разбитых по лимиту Telegram)
    """
    if not text:
        return ["Пустой ответ"]

    text = _md_to_telegram_html(text)

    if len(text) <= TG_MAX_LENGTH:
        return [text]

    return _split_message(text)


def _md_to_telegram_html(text: str) -> str:
    """Конвертирует Markdown в Telegram HTML."""

    # 1. Убираем Mermaid-блоки
    text = re.sub(
        r"```mermaid\n.*?```",
        "<i>[диаграмма]</i>",
        text,
        flags=re.DOTALL,
    )

    # 2. Конвертируем MD-таблицы в читаемый текст
    text = _convert_tables(text)

    # 3. Код-блоки (``` ... ```)
    text = re.sub(
        r"```(\w*)\n(.*?)```",
        lambda m: f"<pre>{_escape_html(m.group(2).strip())}</pre>",
        text,
        flags=re.DOTALL,
    )

    # 4. Инлайн-код (`...`)
    text = re.sub(
        r"`([^`]+)`",
        lambda m: f"<code>{_escape_html(m.group(1))}</code>",
        text,
    )

    # 5. Заголовки → bold
    text = re.sub(r"^#{1,3}\s+(.+)$", r"<b>\1</b>", text, flags=re.MULTILINE)

    # 6. Bold (**text** или __text__)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)

    # 7. Italic (*text* или _text_) — осторожно, не ломаем snake_case
    text = re.sub(r"(?<!\w)\*([^*]+?)\*(?!\w)", r"<i>\1</i>", text)

    # 8. Strikethrough (~~text~~)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)

    # 9. Blockquotes (> text)
    text = re.sub(r"^>\s?(.+)$", r"│ <i>\1</i>", text, flags=re.MULTILINE)

    # 10. Горизонтальные линии (---, ***)
    text = re.sub(r"^[-*]{3,}\s*$", "—" * 20, text, flags=re.MULTILINE)

    # 11. Дефисы в списках → Unicode-буллеты
    text = re.sub(r"^- ", "• ", text, flags=re.MULTILINE)

    # 12. Пустая строка после заголовков-секций (bold + двоеточие без списка сразу)
    # Паттерн: <b>Текст</b>: или <b>Текст:</b> за которым сразу идёт строка с буллетом
    text = re.sub(
        r"(<b>[^<]+</b>:?[^\n]*)\n(•)",
        r"\1\n\n\2",
        text,
    )
    # Также обработка без bold — просто "Текст:" перед списком
    text = re.sub(
        r"^([^\n•<][^:\n]+:[^\n]*)\n(•)",
        r"\1\n\n\2",
        text,
        flags=re.MULTILINE,
    )

    # 13. Убираем HTML-теги из исходного текста (не наши)
    # Только опасные, не трогаем <b>, <i>, <code>, <pre>, <s>
    text = re.sub(r"<(?!/?(?:b|i|code|pre|s|u)[ >])[^>]+>", "", text)

    return text.strip()


def _convert_tables(text: str) -> str:
    """Конвертирует Markdown-таблицы в читаемый текстовый формат."""

    def _table_to_text(match: re.Match) -> str:
        lines = match.group(0).strip().split("\n")
        rows = []
        for line in lines:
            # Пропускаем разделительные строки (|---|---|)
            if re.match(r"^\|[\s\-:]+\|$", line.strip()):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            rows.append(cells)

        if not rows:
            return match.group(0)

        # Первая строка — заголовок
        header = rows[0]
        data = rows[1:]

        result_lines = []

        if data:
            for row in data:
                parts = []
                for i, cell in enumerate(row):
                    if i < len(header) and header[i].strip():
                        parts.append(f"<b>{header[i]}</b>: {cell}")
                    else:
                        parts.append(cell)
                result_lines.append(" | ".join(parts))
        else:
            result_lines.append(" | ".join(header))

        return "\n".join(result_lines)

    # Ищем таблицы: строки начинающиеся с |
    table_pattern = r"(?:^\|.+\|$\n?){2,}"
    text = re.sub(table_pattern, _table_to_text, text, flags=re.MULTILINE)

    return text


def _escape_html(text: str) -> str:
    """Экранирует HTML-спецсимволы."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _split_message(text: str, max_length: int = TG_MAX_LENGTH) -> list[str]:
    """
    Разбивает длинное сообщение на части.
    Старается разбивать по абзацам, не по середине тега.
    """
    messages = []
    remaining = text

    while remaining:
        if len(remaining) <= max_length:
            messages.append(remaining)
            break

        split_at = _find_split_point(remaining, max_length)
        chunk = remaining[:split_at].rstrip()
        # Закрываем незакрытые теги
        chunk = _fix_unclosed_tags(chunk)
        messages.append(chunk)
        remaining = remaining[split_at:].lstrip()

    return messages


def _find_split_point(text: str, max_length: int) -> int:
    """Находит оптимальную точку разбивки."""
    # 1. Двойной перенос строки
    pos = text.rfind("\n\n", 0, max_length)
    if pos > max_length // 2:
        return pos + 2

    # 2. Одинарный перенос строки
    pos = text.rfind("\n", 0, max_length)
    if pos > max_length // 2:
        return pos + 1

    # 3. Точка с пробелом
    pos = text.rfind(". ", 0, max_length)
    if pos > max_length // 2:
        return pos + 2

    # 4. Пробел
    pos = text.rfind(" ", 0, max_length)
    if pos > 0:
        return pos + 1

    return max_length


def _fix_unclosed_tags(text: str) -> str:
    """Закрывает незакрытые HTML-теги."""
    tags = ["b", "i", "code", "pre", "s", "u"]
    for tag in tags:
        opens = len(re.findall(f"<{tag}>", text))
        closes = len(re.findall(f"</{tag}>", text))
        if opens > closes:
            text += f"</{tag}>" * (opens - closes)
    return text


def create_file_message(text: str, filename: str = "response.md") -> io.BytesIO:
    """Создаёт файл для отправки длинного ответа как документ."""
    buffer = io.BytesIO()
    buffer.write(text.encode("utf-8"))
    buffer.seek(0)
    buffer.name = filename
    return buffer
