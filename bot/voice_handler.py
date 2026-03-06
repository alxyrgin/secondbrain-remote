"""
SecondBrain Remote — Voice Message Handler
Транскрипция голосовых сообщений через faster-whisper (локально, бесплатно).
"""

import asyncio
import logging
import os
import tempfile

logger = logging.getLogger(__name__)

# Модель whisper: base — быстрая, small — точнее для русского
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")

# Lazy-загрузка модели
_model = None


def _get_model():
    """Ленивая загрузка модели faster-whisper."""
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        logger.info(f"Loading Whisper model '{WHISPER_MODEL}' on {WHISPER_DEVICE}...")
        _model = WhisperModel(
            WHISPER_MODEL,
            device=WHISPER_DEVICE,
            compute_type="int8" if WHISPER_DEVICE == "cpu" else "float16",
        )
        logger.info("Whisper model loaded")
    return _model


async def transcribe_voice(ogg_data: bytes) -> str:
    """
    Транскрибирует голосовое сообщение.

    Args:
        ogg_data: Байты OGG-файла из Telegram

    Returns:
        Распознанный текст
    """
    # Сохраняем во временный файл
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as f:
        f.write(ogg_data)
        temp_path = f.name

    try:
        # Транскрипция в отдельном потоке (CPU-intensive)
        text = await asyncio.get_event_loop().run_in_executor(
            None, _transcribe_sync, temp_path
        )
        return text.strip()
    finally:
        os.unlink(temp_path)


def _transcribe_sync(audio_path: str) -> str:
    """Синхронная транскрипция файла."""
    model = _get_model()

    segments, info = model.transcribe(
        audio_path,
        language="ru",
        beam_size=5,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=500),
    )

    logger.info(
        f"Transcription: language={info.language}, "
        f"probability={info.language_probability:.2f}, "
        f"duration={info.duration:.1f}s"
    )

    text_parts = []
    for segment in segments:
        text_parts.append(segment.text)

    return " ".join(text_parts)
