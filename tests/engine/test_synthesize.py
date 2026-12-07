"""voice.synthesize: spoken text replies (#33)."""

from __future__ import annotations

import io
import json
import threading
import wave

import pytest

from kraveil import audit, config, voice

PCM = b"\x01\x00" * 2400


@pytest.fixture
def env(monkeypatch):
    """A key, default settings, a stubbed network call and a captured audit."""
    sent: list[str] = []
    records: list[tuple[str, dict]] = []
    settings: dict = {}
    real_get = config.get
    monkeypatch.setattr(config, "get",
                        lambda key, default=None: settings.get(key, real_get(key, default)))
    monkeypatch.setattr(config, "gemini_api_key", lambda: "secret-key")
    monkeypatch.setattr(audit, "record", lambda event, **data: records.append((event, data)))
    monkeypatch.setattr(voice, "_request_speech", lambda text: sent.append(text) or PCM)
    return type("Env", (), {"sent": sent, "records": records, "settings": settings})


def test_returns_a_playable_wav(env):
    data = voice.synthesize("Kya haal hai?")
    with wave.open(io.BytesIO(data)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 24000)
        assert wav.readframes(wav.getnframes()) == PCM


def test_markdown_is_not_read_out(env):
    voice.synthesize(
        "## Result\n\n- **Done**: see [the docs](https://example.com/x)\n"
        "```bash\nrm secret\n```\nRun `set_api_key` _now_ at https://example.com\n"
        "| a | b |\n|---|---|\n")
    assert env.sent == ["Result Done: see the docs Run set_api_key now at link a b"]


def test_long_replies_are_cut_at_max_reply_chars(env):
    env.settings["voice.max_reply_chars"] = 40
    voice.synthesize("This is the first sentence. " * 10)
    assert env.sent and len(env.sent[0]) <= 40


@pytest.mark.parametrize("text", ["", "   ", None, "```\ncode only\n```"])
def test_nothing_speakable_makes_no_request(env, text):
    assert voice.synthesize(text) is None
    assert env.sent == []


def test_speak_replies_off_makes_no_request(env):
    env.settings["voice.speak_replies"] = False
    assert voice.synthesize("hello") is None
    assert env.sent == []


def test_no_key_makes_no_request(env, monkeypatch):
    monkeypatch.setattr(config, "gemini_api_key", lambda: "")
    assert voice.synthesize("hello") is None
    assert env.sent == []


def test_failure_returns_none_and_leaks_nothing(env, monkeypatch):
    def boom(text):
        raise RuntimeError(f"bad request for secret-key: {text}")

    monkeypatch.setattr(voice, "_request_speech", boom)
    assert voice.synthesize("private reply") is None
    logged = json.dumps(env.records)
    assert "RuntimeError" in logged
    assert "private reply" not in logged and "secret-key" not in logged


def test_success_logs_sizes_only(env):
    voice.synthesize("private reply")
    assert "private reply" not in json.dumps(env.records)


def test_empty_audio_is_a_failure(env, monkeypatch):
    monkeypatch.setattr(voice, "_request_speech", lambda text: b"")
    assert voice.synthesize("hello") is None


def test_a_hung_request_is_abandoned(env, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(voice, "SYNTHESIS_TIMEOUT", 0.05)
    monkeypatch.setattr(voice, "_request_speech", lambda text: release.wait(5) and PCM)
    try:
        assert voice.synthesize("hello") is None
        assert env.records[-1][1]["error"] == "Timeout"
    finally:
        release.set()


def test_bad_settings_do_not_raise(env):
    env.settings["voice.max_reply_chars"] = "lots"
    assert voice.synthesize("hello") is None


def test_the_request_uses_the_live_voice_and_stored_key(monkeypatch):
    from google import genai

    seen: dict = {}

    class Part:
        inline_data = type("Blob", (), {"data": PCM})

    class Client:
        def __init__(self, **kwargs):
            seen.update(kwargs)
            self.models = self

        def generate_content(self, **kwargs):
            seen.update(kwargs)
            content = type("C", (), {"parts": [Part]})
            return type("R", (), {"candidates": [type("D", (), {"content": content})]})

    monkeypatch.setattr(genai, "Client", Client)
    monkeypatch.setattr(config, "gemini_api_key", lambda: "k")
    assert voice._request_speech("hi") == PCM
    chosen = seen["config"].speech_config.voice_config.prebuilt_voice_config.voice_name
    assert chosen == config.get("voice.live_voice")
    assert seen["api_key"] == "k"
    assert seen["http_options"]["api_version"] == "v1beta"
