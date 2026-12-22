import io
import wave

import httpx
import pytest
from fastapi import HTTPException
from test_chat import Fake, messages, send, work

from jarvis.core.orchestrator import chat
from jarvis.speech import RATE, samples


def clip(seconds=1.0, rate=RATE, channels=1, width=2):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((channels, width, rate, 0, "NONE", ""))
        w.writeframes(b"\x00\x40" * int(seconds * rate * channels * width / 2))
    return out.getvalue()


@pytest.fixture
def speech(api, monkeypatch):
    """The speech container. Set .reply to an answer or an error."""

    class Speech:
        reply, seen = httpx.Response(200, json={"text": "Cześć."}), None

        async def post(self, path, content):
            self.seen = content
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

    fake = Speech()
    monkeypatch.setenv("SPEECH_URL", "http://speech")
    monkeypatch.setattr("jarvis.api.voice.httpx.AsyncClient", lambda **_: fake)
    return fake


def test_transcription(api, speech):
    r = api.post("/api/v1/voice/transcriptions", content=clip())
    assert r.json() == {"text": "Cześć."} and speech.seen == clip()


@pytest.mark.parametrize(
    ("reply", "status", "code"),
    [
        (httpx.ConnectError("off"), 503, "voice_unavailable"),
        (httpx.Response(500), 503, "voice_unavailable"),
        (httpx.Response(422), 422, "invalid_request"),
    ],
)
def test_transcription_errors(api, speech, reply, status, code):
    speech.reply = reply
    r = api.post("/api/v1/voice/transcriptions", content=clip())
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)


def test_transcription_is_limited_and_needs_a_login(api, speech):
    assert api.post("/api/v1/voice/transcriptions", content=b"x" * 2_000_001).status_code == 413
    assert speech.seen is None
    api.cookies.clear()
    assert api.post("/api/v1/voice/transcriptions", content=clip()).status_code == 401


def test_only_the_expected_sound_is_read():
    assert samples(clip(0.5)) == [0.5] * (RATE // 2)
    for bad in (b"", b"RIFF....WAVE", clip()[:30], clip(rate=48_000), clip(channels=2), clip(width=1), clip(61)):
        with pytest.raises(HTTPException):
            samples(bad)


def test_spoken_message_gets_an_answer_to_listen_to(api, conversation, app_dsn, db):
    fake = Fake("Hej.")
    path = f"/api/v1/conversations/{conversation}/messages"
    r = api.post(path, json={"text": "cześć", "input_mode": "voice"}, headers={"idempotency-key": "voice-key-1"})
    assert r.status_code == 202
    work(app_dsn, {"anthropic": fake})
    assert fake.requests[0].system == chat.SYSTEM + chat.SPOKEN
    assert db.execute("SELECT input_mode FROM messages WHERE role = 'user'").fetchone()[0] == "voice"
    send(api, conversation, "a teraz pisemnie")
    work(app_dsn, {"anthropic": fake})
    assert fake.requests[1].system == chat.SYSTEM and len(messages(api, conversation)) == 4
