"""POST /api/speak and the laptop speaker's level tap (#34)."""

import asyncio
import struct

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from kraveil import audit, server, voice  # noqa: E402

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(monkeypatch):
    return TestClient(server.create_app(TOKEN), base_url="http://127.0.0.1")


def speak(client, body, headers=AUTH):
    return client.post("/api/speak", json=body, headers=headers)


def test_returns_the_engine_audio(client, monkeypatch):
    seen = []
    monkeypatch.setattr(voice, "synthesize", lambda t: seen.append(t) or b"RIFFwav", raising=False)
    reply = speak(client, {"text": "Salam"})
    assert reply.status_code == 200
    assert reply.headers["content-type"] == "audio/wav"
    assert reply.content == b"RIFFwav" and seen == ["Salam"]


def test_none_is_text_only(client, monkeypatch):
    monkeypatch.setattr(voice, "synthesize", lambda t: None, raising=False)
    assert speak(client, {"text": "hi"}).status_code == 204


def test_failure_is_silent_and_does_not_log_the_reply(client, monkeypatch):
    def boom(text):
        raise RuntimeError(text)

    records = []
    monkeypatch.setattr(voice, "synthesize", boom, raising=False)
    monkeypatch.setattr(audit, "record", lambda kind, **f: records.append((kind, f)))
    assert speak(client, {"text": "private words"}).status_code == 204
    assert records and "private words" not in str(records)


def test_needs_the_token(client, monkeypatch):
    monkeypatch.setattr(voice, "synthesize", lambda t: pytest.fail("called"), raising=False)
    assert speak(client, {"text": "hi"}, headers={}).status_code == 401


@pytest.mark.parametrize("body", [{}, {"text": "  "}, {"text": 5}, [], {"text": "x" * 20_001}])
def test_bad_body(client, body):
    assert speak(client, body).status_code == 400


def parts(client, text):
    reply = client.post("/api/speak/parts", json={"text": text}, headers=AUTH)
    assert reply.status_code == 200
    return reply.json()["parts"]


def settings(monkeypatch, **values):
    config_ = voice.VoiceConfig(**values)
    monkeypatch.setattr(voice.VoiceConfig, "from_settings", classmethod(lambda cls: config_))


def test_first_sentence_alone_then_grouped_without_markup(client, monkeypatch):
    settings(monkeypatch)
    assert parts(client, "**Ji.** Disk theek hai. Kuch aur? ```rm -rf```") == [
        "Ji.", "Disk theek hai. Kuch aur?"]
    long = "word " * 40 + "end."
    assert len(parts(client, f"One. {long} {long}")) == 3


def test_the_cap_covers_the_whole_reply(client, monkeypatch):
    settings(monkeypatch, max_reply_chars=60)
    assert sum(map(len, parts(client, "This sentence is long enough. " * 20))) <= 61


def test_speech_switched_off_means_no_parts(client, monkeypatch):
    settings(monkeypatch, speak_replies=False)
    assert parts(client, "Hello.") == []


def test_parts_need_the_token_and_text(client):
    assert client.post("/api/speak/parts", json={"text": "hi"}).status_code == 401
    assert client.post("/api/speak/parts", json={}, headers=AUTH).status_code == 400


def pcm(value, samples=1200):
    return struct.pack(f"<{samples}h", *([value] * samples))


def test_levels_per_50ms():
    assert server._levels(pcm(0) + pcm(32767)) == {"levels": [0.0, 1.0], "bright": [0.0, 0.0]}
    assert server._levels(b"\x01") == {"levels": [], "bright": []}


def test_level_sink_reports_what_is_played_and_silence_on_barge_in():
    played, reported = [], []

    class Inner:
        def interrupt(self):
            with pytest.raises(asyncio.QueueEmpty):
                while True:
                    self.queue.get_nowait()

        async def play(self, queue, stop):
            self.queue = queue
            played.append(await queue.get())

    async def run():
        inner = Inner()
        sink = server._LevelSink(inner, reported.append)
        queue = asyncio.Queue()
        queue.put_nowait(pcm(32767))
        await sink.play(queue, None)
        sink.interrupt()

    asyncio.run(run())
    assert played == [pcm(32767)]
    assert [r["levels"] for r in reported] == [[1.0], []]
