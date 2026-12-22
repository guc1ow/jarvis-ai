import logging
import uuid
from contextlib import asynccontextmanager

import psycopg
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from jarvis.api import chat, errors, memory, session, usage, voice
from jarvis.database import conninfo
from jarvis.logs import correlation_id, setup_logging

log = logging.getLogger("jarvis.api")
health = APIRouter(prefix="/health")


@health.get("/live")
async def live() -> dict:
    return {"status": "ok"}


@health.get("/ready")
async def ready(request: Request) -> JSONResponse:
    database = worker = False
    try:
        async with request.app.state.pool.connection(timeout=2) as conn:
            row = await (
                await conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM worker_heartbeats WHERE seen_at > now() - interval '30 s')"
                )
            ).fetchone()
            database, worker = True, row[0]
    except (psycopg.Error, PoolTimeout):
        log.exception("readiness check failed")
    ok = database and worker
    body = {"status": "ok" if ok else "degraded", "database": database, "worker": worker}
    return JSONResponse(body, 200 if ok else 503)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with AsyncConnectionPool(conninfo(), min_size=1, max_size=10, open=False) as pool:
        app.state.pool = pool
        yield


def create_app() -> FastAPI:
    setup_logging()
    app = FastAPI(title="JARVIS Core", lifespan=lifespan, openapi_url="/api/v1/openapi.json", docs_url=None)

    @app.middleware("http")
    async def correlate(request: Request, call_next):
        cid = str(uuid.uuid4())
        correlation_id.set(cid)
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error")
            response = errors.error_response(500, "internal", "Something broke on the server.")
        response.headers["X-Correlation-ID"] = cid
        response.headers["Cache-Control"] = "no-store"
        log.info("%s %s %s", request.method, request.url.path, response.status_code)
        return response

    errors.install(app)
    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(session.router)
    v1.include_router(health)
    v1.include_router(chat.router)
    v1.include_router(memory.router)
    v1.include_router(usage.router)
    v1.include_router(voice.router)
    app.include_router(v1)
    return app
