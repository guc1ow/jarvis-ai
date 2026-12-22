"""Speech to text on this computer. Runs in its own container with no internet, no database and no keys."""

import asyncio
import io
import os
import wave
from array import array
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request

RATE = 16_000
MAX_SECONDS = 60


def samples(clip: bytes) -> list[float]:
    """The sound of a WAV file: mono, 16 kHz, 16 bits, which is what the web app records."""
    try:
        with wave.open(io.BytesIO(clip)) as w:
            if (w.getnchannels(), w.getframerate(), w.getsampwidth()) != (1, RATE, 2):
                raise ValueError("wrong format")
            if w.getnframes() > RATE * MAX_SECONDS:
                raise ValueError("too long")
            return [s / 32768 for s in array("h", w.readframes(w.getnframes()))]
    except (wave.Error, EOFError, ValueError) as e:
        raise HTTPException(422, "not a usable recording") from e


def _load():
    import sherpa_onnx  # only the speech image has it

    path = os.environ["SPEECH_MODEL"]
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        **{part: f"{path}/{part}.int8.onnx" for part in ("encoder", "decoder", "joiner")},
        tokens=f"{path}/tokens.txt",
        num_threads=4,
        model_type="nemo_transducer",
    )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    app.state.recognizer, app.state.lock = await asyncio.to_thread(_load), asyncio.Lock()
    yield


app = FastAPI(lifespan=_lifespan, openapi_url=None)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/transcribe")
async def transcribe(request: Request) -> dict:
    sound = samples(await request.body())
    if len(sound) < RATE // 10:
        return {"text": ""}

    def run() -> str:
        stream = app.state.recognizer.create_stream()
        stream.accept_waveform(RATE, sound)
        app.state.recognizer.decode_stream(stream)
        return stream.result.text.strip()

    async with app.state.lock:  # one clip at a time uses all the threads
        return {"text": await asyncio.to_thread(run)}
