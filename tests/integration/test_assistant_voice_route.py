"""The operator's dictation route: text back, audio never stored."""

from __future__ import annotations

from app.config import get_settings
from app.db import SessionLocal
from app.models import AssistantAttachment, User
from app.services import assistant_voice, transcription
from app.services.users import hash_password


def _operator(name):
    with SessionLocal() as session:
        session.add(User(username=name, password_hash=hash_password("pass"), role="admin"))
        session.commit()


def _thread(client, name):
    _operator(name)
    assert client.post("/panel/api/login", json={"username": name, "password": "pass"}).status_code == 200
    return client.post("/panel/api/chat/threads", json={"proyecto": "default"}).json()["thread"]["id"]


def _post(client, thread_id, body=b"audio-bytes", name="dictado.webm", mime="audio/webm"):
    return client.post(f"/panel/api/chat/threads/{thread_id}/transcribe", files={"audio": (name, body, mime)})


def test_dictation_returns_the_transcript_and_stores_nothing(client, monkeypatch):
    thread_id = _thread(client, "voice-dictation")
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 4)
    monkeypatch.setattr(transcription, "transcribe_path", lambda path: "agenda una visita el martes")

    response = _post(client, thread_id)

    assert response.status_code == 200, response.text
    assert response.json() == {"text": "agenda una visita el martes"}
    with SessionLocal() as session:
        assert session.query(AssistantAttachment).filter(AssistantAttachment.thread_id == thread_id).count() == 0


def test_a_recording_over_the_duration_limit_returns_413(client, monkeypatch):
    thread_id = _thread(client, "voice-too-long")
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 999)

    response = _post(client, thread_id)

    assert response.status_code == 413
    assert "largo" in response.json()["detail"] or "long" in response.json()["detail"]


def test_an_untranscribable_recording_returns_422(client, monkeypatch):
    thread_id = _thread(client, "voice-untranscribable")
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 3)
    monkeypatch.setattr(transcription, "transcribe_path", lambda path: "")

    response = _post(client, thread_id)

    assert response.status_code == 422
    assert response.json()["detail"]


def test_a_non_audio_upload_is_rejected(client):
    thread_id = _thread(client, "voice-not-audio")

    response = _post(client, thread_id, body=b"not audio", name="notas.txt", mime="text/plain")

    assert response.status_code == 400


def test_an_oversized_recording_returns_413(client, monkeypatch):
    thread_id = _thread(client, "voice-oversized")
    monkeypatch.setenv("ASSISTANT_ATTACHMENT_MAX_BYTES", "4")
    get_settings.cache_clear()
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: pytest_fail())

    response = _post(client, thread_id, body=b"way past the limit")

    assert response.status_code == 413
    get_settings.cache_clear()


def pytest_fail():
    raise AssertionError("the model must not be reached for an oversized recording")


def test_another_operators_thread_is_not_dictatable(client):
    owner_thread = _thread(client, "voice-owner")
    client.post("/panel/api/logout")
    _operator("voice-intruder")
    assert client.post("/panel/api/login", json={"username": "voice-intruder", "password": "pass"}).status_code == 200

    response = _post(client, owner_thread)

    assert response.status_code == 404
