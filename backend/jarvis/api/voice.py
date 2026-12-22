import os

import httpx
from fastapi import APIRouter, Request

from jarvis.api.errors import ApiError
from jarvis.api.session import User

router = APIRouter(prefix="/voice")

MAX_BYTES = 2_000_000  # 60 seconds of 16 kHz mono sound, with some room


@router.post("/transcriptions")
async def transcribe(user: User, request: Request) -> dict:
    """The words in a WAV clip. The sound is not stored; the client sends the text as a normal message."""
    clip = bytearray()
    async for part in request.stream():
        clip += part
        if len(clip) > MAX_BYTES:
            raise ApiError(413, "recording_too_long", "Clips are limited to 60 seconds.")
    try:
        async with httpx.AsyncClient(base_url=os.environ["SPEECH_URL"], timeout=30) as client:
            r = await client.post("/transcribe", content=bytes(clip))
    except httpx.HTTPError as e:
        raise ApiError(503, "voice_unavailable", "Speech recognition is not running.", retryable=True) from e
    if r.status_code == 422:
        raise ApiError(422, "invalid_request", "Send a WAV file: mono, 16 kHz, 16 bits.")
    if r.status_code != 200:
        raise ApiError(503, "voice_unavailable", "Speech recognition failed.", retryable=True)
    return {"text": r.json()["text"]}
