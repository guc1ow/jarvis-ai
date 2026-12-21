import asyncio
import hashlib
import hmac
import os
import secrets
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Request, Response
from pydantic import BaseModel, Field

from jarvis.api.errors import ApiError
from jarvis.core.security.audit import audit
from jarvis.core.security.passwords import verify_password
from jarvis.logs import correlation_id

COOKIE = "jarvis_session"
LIFETIME = timedelta(days=14)
MAX_FAILURES = 10
WINDOW = timedelta(minutes=5)

router = APIRouter(prefix="/session")


class Login(BaseModel):
    login: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=1000)


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _csrf(token: str) -> str:
    return hashlib.sha256(b"csrf:" + token.encode()).hexdigest()


def check_origin(request: Request) -> None:
    if request.headers.get("origin") != os.environ["PUBLIC_ORIGIN"]:
        raise ApiError(403, "forbidden", "Request came from an unexpected origin.")


async def current_user(request: Request, jarvis_session: Annotated[str | None, Cookie()] = None) -> dict:
    """The logged-in user. State changes also need a matching Origin and CSRF token."""
    if not jarvis_session:
        raise ApiError(401, "not_authenticated", "Log in first.")
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT u.id, u.login, u.role FROM auth_sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.token_sha256 = %s AND s.revoked_at IS NULL AND s.expires_at > now()",
                (_digest(jarvis_session),),
            )
        ).fetchone()
    if not row:
        raise ApiError(401, "not_authenticated", "Log in first.")
    csrf = _csrf(jarvis_session)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        check_origin(request)
        if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), csrf.encode()):
            raise ApiError(403, "forbidden", "Missing or wrong CSRF token.")
    return {"id": str(row[0]), "login": row[1], "role": row[2], "csrf_token": csrf, "token": jarvis_session}


User = Annotated[dict, Depends(current_user)]


def _public(user: dict) -> dict:
    return {k: user[k] for k in ("login", "role", "csrf_token")}


@router.post("")
async def log_in(body: Login, request: Request, response: Response) -> dict:
    check_origin(request)
    async with request.app.state.pool.connection() as conn:
        # Serialise attempts, so parallel guesses cannot slip past the counter.
        await conn.execute("SELECT pg_advisory_xact_lock(724002)")
        failures = await (
            await conn.execute(
                "SELECT count(*) FROM audit_log"
                " WHERE action = 'session.login' AND decision = 'denied' AND at > now() - %s",
                (WINDOW,),
            )
        ).fetchone()
        if failures[0] >= MAX_FAILURES:
            raise ApiError(429, "rate_limited", "Too many failed logins. Try again in 5 minutes.", retryable=True)
        row = await (
            await conn.execute("SELECT id, role, password_hash FROM users WHERE login = %s", (body.login,))
        ).fetchone()
        ok = await asyncio.to_thread(verify_password, row and row[2], body.password)
        if ok:
            token = secrets.token_urlsafe(32)
            await conn.execute(
                "INSERT INTO auth_sessions (token_sha256, user_id, client_label, expires_at)"
                " VALUES (%s, %s, %s, now() + %s)",
                (_digest(token), row[0], request.headers.get("user-agent", "unknown")[:200], LIFETIME),
            )
        # The attempted login is not stored: people type passwords into that field by mistake.
        await audit(
            conn,
            f"user:{row[0]}" if ok else "anonymous",
            "session.login",
            "allowed" if ok else "denied",
            correlation_id=correlation_id.get(),
        )
    if not ok:
        raise ApiError(401, "not_authenticated", "Wrong login or password.")
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(LIFETIME.total_seconds()),
        httponly=True,
        samesite="strict",
        secure=os.environ["PUBLIC_ORIGIN"].startswith("https://"),
    )
    return {"login": body.login, "role": row[1], "csrf_token": _csrf(token)}


@router.get("")
async def who_am_i(user: User) -> dict:
    return _public(user)


@router.delete("", status_code=204)
async def log_out(user: User, request: Request, response: Response) -> None:
    async with request.app.state.pool.connection() as conn:
        await conn.execute(
            "UPDATE auth_sessions SET revoked_at = now() WHERE token_sha256 = %s", (_digest(user["token"]),)
        )
        await audit(conn, f"user:{user['id']}", "session.logout", "allowed", correlation_id=correlation_id.get())
    response.delete_cookie(COOKIE)
