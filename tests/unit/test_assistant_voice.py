"""Bounded local transcription for the operator's voice input to the assistant."""

from __future__ import annotations

import threading

import pytest

from app.services import assistant_voice, transcription


def _recording(tmp_path):
    path = tmp_path / "dictado.webm"
    path.write_bytes(b"audio-bytes")
    return path


def test_transcribe_returns_the_model_text(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 3.2)
    monkeypatch.setattr(transcription, "transcribe_path", lambda path: "  hola, ¿cómo estás?  ")

    assert assistant_voice.transcribe_audio_file(_recording(tmp_path)) == "hola, ¿cómo estás?"


def test_audio_longer_than_the_limit_is_rejected_before_the_model_loads(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 121)
    monkeypatch.setattr(transcription, "transcribe_path", lambda path: pytest.fail("must not transcribe"))

    with pytest.raises(assistant_voice.VoiceTooLong):
        assistant_voice.transcribe_audio_file(_recording(tmp_path), max_seconds=120)


def test_an_empty_transcript_is_an_error_not_a_silent_success(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 2)
    monkeypatch.setattr(transcription, "transcribe_path", lambda path: "   ")

    with pytest.raises(assistant_voice.VoiceError):
        assistant_voice.transcribe_audio_file(_recording(tmp_path))


def test_a_slow_model_is_abandoned_instead_of_blocking_the_caller(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 2)
    release = threading.Event()

    def slow(path):
        release.wait(5)
        return "tarde"

    monkeypatch.setattr(transcription, "transcribe_path", slow)
    try:
        with pytest.raises(assistant_voice.VoiceTimeout):
            assistant_voice.transcribe_audio_file(_recording(tmp_path), timeout_seconds=0.05)
    finally:
        release.set()


def test_a_decoder_failure_surfaces_as_a_voice_error(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant_voice, "audio_duration_seconds", lambda path: 1)

    def boom(path):
        raise RuntimeError("decode failed")

    monkeypatch.setattr(transcription, "transcribe_path", boom)

    with pytest.raises(assistant_voice.VoiceError):
        assistant_voice.transcribe_audio_file(_recording(tmp_path))


def test_audio_duration_comes_from_ffprobe_not_from_the_decoder(tmp_path, monkeypatch):
    import subprocess

    from app.services import audio_format

    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="7.5\n", stderr="")

    monkeypatch.setattr(audio_format.subprocess, "run", fake_run)

    assert audio_format.audio_duration_seconds(tmp_path / "a.ogg") == 7.5
    assert calls[0][0] == "ffprobe"
