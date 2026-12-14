"""Bounded local transcription for the operator's voice input to the assistant.

It reuses the same local Whisper model as the inbound WhatsApp voice notes
(`app/services/transcription.py`) — no API key, no cost per minute, no second
service to deploy. It is a separate seam for one reason: a dictation runs while
an operator waits on a request, so it needs a wait ceiling and a worker cap that
the customer sweep does not, and a test that exercises it must never load the
model.

`transcription.get_model` already serializes the *load* under a lock
(`transcription.py:28-44`). That lock does not serialize a *transcription*:
Whisper on CPU takes seconds per minute of audio, so the concurrency limit has
to live here or a handful of dictations would occupy every request thread.
"""

from __future__ import annotations

import logging
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.config import get_settings
from app.services import transcription
from app.services.audio_format import audio_duration_seconds

logger = logging.getLogger(__name__)

# Two is the honest number for CPU int8 `small`: a third concurrent decode does
# not finish sooner, it only makes all three later.
MAX_WORKERS = 2

_executor: ThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


class VoiceError(RuntimeError):
    """The recording could not be turned into text."""


class VoiceTooLong(VoiceError):
    """The recording is longer than the configured limit."""


class VoiceTimeout(VoiceError):
    """Transcription did not finish inside the configured wait."""


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="assistant-voice")
        return _executor


def transcribe_audio_file(path: str | Path, *, max_seconds: int | None = None, timeout_seconds: float | None = None) -> str:
    """Return the text of one recording, or raise `VoiceError`.

    The duration guard runs first and costs a header read, so a recording that is
    too long is refused without occupying a worker. A transcription that outlives
    `timeout_seconds` is abandoned: the caller stops waiting, and the worker
    thread finishes on its own rather than being killed mid-decode.
    """
    settings = get_settings()
    max_seconds = settings.assistant_voice_max_seconds if max_seconds is None else max_seconds
    timeout_seconds = settings.assistant_voice_timeout_seconds if timeout_seconds is None else timeout_seconds
    try:
        duration = audio_duration_seconds(path)
    except (subprocess.SubprocessError, ValueError, OSError) as exc:
        raise VoiceError("no se pudo leer el audio de la grabación") from exc
    if duration > max_seconds:
        raise VoiceTooLong(f"el audio es más largo que el límite: {duration:.0f}s > {max_seconds}s")
    future = _get_executor().submit(transcription.transcribe_path, str(path))
    try:
        raw = future.result(timeout=timeout_seconds)
    except TimeoutError as exc:
        future.cancel()
        logger.warning("assistant voice transcription exceeded %.0fs", timeout_seconds)
        raise VoiceTimeout(f"la transcripción superó los {timeout_seconds:.0f}s de espera") from exc
    except Exception as exc:  # the model raises library-specific errors; the caller gets one type
        logger.warning("assistant voice transcription failed: %s", exc)
        raise VoiceError("no se pudo transcribir el audio") from exc
    text = " ".join(raw.split()) if raw else ""
    if not text:
        raise VoiceError("la transcripción quedó vacía: el audio no tiene voz reconocible")
    return text
