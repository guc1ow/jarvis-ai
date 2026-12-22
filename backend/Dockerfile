FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS build
RUN pip install --no-cache-dir uv==0.14.0
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-python-downloads

FROM build AS build-speech
RUN uv sync --locked --no-dev --group speech --no-python-downloads

# Parakeet TDT 0.6B v3 by NVIDIA, CC-BY-4.0, converted by the sherpa-onnx project. 490 MB.
FROM build AS speech-model
ADD --checksum=sha256:a2bc508667e1016024d4a335627c1f3d866a0b9e70a2279fed299b18e756e3d1 \
  https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2 /model.tar.bz2
RUN python -m tarfile -e /model.tar.bz2 /tmp && mv /tmp/sherpa-onnx-* /model

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH
WORKDIR /app

FROM base AS speech
COPY --from=speech-model /model /model
COPY --from=build-speech /app/.venv .venv
COPY backend/jarvis/__init__.py backend/jarvis/speech.py jarvis/
ENV SPEECH_MODEL=/model
USER 10001
CMD ["uvicorn", "jarvis.speech:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM base AS app
COPY --from=build /app/.venv .venv
COPY backend/jarvis jarvis
USER 10001
CMD ["uvicorn", "--factory", "jarvis.api.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
