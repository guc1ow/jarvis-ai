FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS build
RUN pip install --no-cache-dir uv==0.14.0
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-python-downloads

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY backend/jarvis jarvis
USER 10001
CMD ["uvicorn", "--factory", "jarvis.api.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
