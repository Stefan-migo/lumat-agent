"""Private attachment validation, context preparation, and cleanup."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.config import get_settings
from app.services import assistant_voice
from app.services.document_extract import extract_document_text

MAX_FILE_SIZE = 5 * 1024 * 1024  # backwards-compatible defaults for callers/tests
MAX_ATTACHMENTS_PER_THREAD = 10
MAX_CONTEXT_CHARS = 20_000
MAX_IMAGE_BYTES = 5 * 1024 * 1024

_DOCUMENTS = {
    ".pdf": ("pdf", {"application/pdf"}),
    ".csv": ("csv", {"text/csv"}),
    ".txt": ("txt", {"text/plain"}),
    ".md": ("md", {"text/markdown", "text/plain"}),
    ".docx": ("docx", {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}),
    ".xlsx": ("xlsx", {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}),
}
_IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}

# Recordings the operator can hand the assistant. The values are the mime types a browser or a phone
# actually declares; a declared type that does not match the extension is refused instead of guessed,
# because the decoder is the thing that would otherwise have to guess.
_AUDIO = {
    ".ogg": {"audio/ogg", "audio/opus"},
    ".oga": {"audio/ogg"},
    ".opus": {"audio/ogg", "audio/opus"},
    ".mp3": {"audio/mpeg", "audio/mp3"},
    ".m4a": {"audio/mp4", "audio/x-m4a", "audio/aac"},
    ".mp4": {"audio/mp4"},
    ".aac": {"audio/aac"},
    ".wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    ".webm": {"audio/webm"},
    ".flac": {"audio/flac"},
}


def audio_extension(filename: str, content_type: str | None) -> str | None:
    """Return the audio extension for an accepted recording, or None.

    Used by the dictation route, which never stores the file, and by
    `allowed_attachment`, which does.
    """
    suffix = Path(filename).suffix.lower()
    mime = (content_type or mimetypes.guess_type(filename)[0] or "").split(";", 1)[0].lower()
    return suffix if suffix in _AUDIO and mime in _AUDIO[suffix] else None


def allowed_attachment(filename: str, content_type: str | None, size: int) -> str:
    settings = get_settings()
    if size > settings.assistant_attachment_max_bytes:
        raise ValueError("file size exceeds the configured limit")
    suffix = Path(filename).suffix.lower()
    mime = (content_type or mimetypes.guess_type(filename)[0] or "").split(";", 1)[0].lower()
    if suffix in _DOCUMENTS:
        kind, expected = _DOCUMENTS[suffix]
        if mime in expected and kind in settings.assistant_attachment_allowed_types:
            return kind
    if suffix in _IMAGES and mime == _IMAGES[suffix] and "image" in settings.assistant_attachment_allowed_types:
        return "image"
    if audio_extension(filename, content_type) and "audio" in settings.assistant_attachment_allowed_types:
        return "audio"
    raise ValueError("unsupported attachment type")


def attachment_path(thread_id: int, opaque_id: str | None = None) -> Path:
    value = opaque_id or uuid4().hex
    return Path(get_settings().media_dir) / "assistant" / str(thread_id) / value


def store_attachment(thread_id: int, filename: str, content_type: str | None, content: bytes):
    kind = allowed_attachment(filename, content_type, len(content))
    destination = attachment_path(thread_id)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    return kind, destination, hashlib.sha256(content).hexdigest()


def _audio_context_text(attachment) -> tuple[str, bool]:
    """Turn one recording into the text the planner reads, and say whether it is a transcript.

    A recording that cannot be transcribed does not break the turn: the evidence says the attachment
    exists and could not be heard. Dropping it silently would leave the assistant answering as if the
    operator had said nothing.
    """
    try:
        text = assistant_voice.transcribe_audio_file(attachment.stored_path)
    except assistant_voice.VoiceError as exc:
        return f"[audio {attachment.filename}: no se pudo transcribir — {exc}]", False
    return f"[transcripción de {attachment.filename}] {text}", True


def prepare_attachment_context(attachments, max_chars: int | None = None) -> list[dict]:
    context: list[dict] = []
    max_chars = get_settings().assistant_attachment_max_context_chars if max_chars is None else max_chars
    remaining = max_chars
    for attachment in attachments:
        if attachment.kind == "image":
            if Path(attachment.stored_path).stat().st_size > get_settings().assistant_attachment_max_image_bytes:
                raise ValueError("image exceeds the vision size limit")
            context.append({
                "type": "image", "filename": attachment.filename, "kind": attachment.kind,
                "attachment_id": getattr(attachment, "id", None),
            })
            continue
        if attachment.kind == "audio":
            text, transcribed = _audio_context_text(attachment)
            text = text[:remaining]
            remaining -= len(text)
            context.append({
                "type": "document", "filename": attachment.filename, "kind": "audio",
                "text": text, "transcript": transcribed, "attachment_id": getattr(attachment, "id", None),
            })
            if remaining <= 0:
                break
            continue
        content = Path(attachment.stored_path).read_bytes()
        text = extract_document_text(content, attachment.kind)[:remaining]
        remaining -= len(text)
        context.append({"type": "document", "filename": attachment.filename, "kind": attachment.kind, "text": text, "attachment_id": getattr(attachment, "id", None)})
        if remaining <= 0:
            break
    return context


def image_url_part(path, *, mime: str | None = None, filename: str | None = None) -> dict:
    """One OpenAI-style `image_url` part from a stored image file, bounded by the vision limit."""
    content = Path(path).read_bytes()
    if len(content) > get_settings().assistant_attachment_max_image_bytes:
        raise ValueError("image exceeds the vision size limit")
    resolved_mime = mime or mimetypes.guess_type(filename or str(path))[0] or "application/octet-stream"
    encoded = base64.b64encode(content).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{resolved_mime};base64,{encoded}"}}


def build_multimodal_content(attachments, prompt: str) -> list[dict]:
    parts: list[dict] = [{"type": "text", "text": prompt}]
    for attachment in attachments:
        if attachment.kind != "image":
            continue
        parts.append(image_url_part(attachment.stored_path, filename=attachment.filename))
    return parts


def cleanup_attachments(rows, active_thread_ids: set[int], now: datetime | None = None, expired: bool = False) -> int:
    removed = 0
    for row in rows:
        if row.thread_id in active_thread_ids and row.deleted_at is None and not expired:
            continue
        path = Path(row.stored_path)
        path.unlink(missing_ok=True)
        row.deleted_at = now or datetime.now(timezone.utc)
        removed += 1
    return removed


def cleanup_expired(session, older_than: datetime, active_thread_ids: set[int] | None = None) -> int:
    """Remove expired/orphaned assistant metadata and private files only."""
    from sqlalchemy import select
    from app.models import AssistantAttachment

    rows = list(session.scalars(select(AssistantAttachment).where(AssistantAttachment.created_at < older_than, AssistantAttachment.deleted_at.is_(None))))
    removed = cleanup_attachments(rows, active_thread_ids or set(), expired=True)
    for row in rows:
        session.delete(row)
    session.flush()
    return removed
