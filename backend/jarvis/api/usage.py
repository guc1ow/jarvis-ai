from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from jarvis.api.session import User
from jarvis.core.model_router.catalog import MODELS
from jarvis.core.security.audit import audit
from jarvis.logs import correlation_id

router = APIRouter()


class Settings(BaseModel):
    daily_limit_microusd: Annotated[int, Field(ge=0, le=100_000_000)]


@router.get("/models")
async def models(user: User, request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        rows = await (await conn.execute("SELECT provider, state FROM provider_status")).fetchall()
    state = dict(rows)
    return {
        "items": [
            {"id": m.id, "label": m.label, "tier": m.tier, "state": state.get(m.provider, "unknown")}
            for m in MODELS.values()
        ],
        "search": state.get("perplexity", "unknown"),
        "hermes": state.get("hermes", "unknown"),
    }


@router.get("/usage")
async def usage(user: User, request: Request) -> dict:
    """Today's spending (UTC day)."""
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT coalesce((SELECT spent_microusd FROM daily_budgets"
                "   WHERE user_id = %(u)s AND day = (now() AT TIME ZONE 'utc')::date), 0),"
                " coalesce((SELECT daily_limit_microusd FROM settings WHERE user_id = %(u)s), 2000000)",
                {"u": user["id"]},
            )
        ).fetchone()
    return {"spent_microusd": row[0], "daily_limit_microusd": row[1]}


@router.put("/settings")
async def save_settings(body: Settings, user: User, request: Request) -> Settings:
    async with request.app.state.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO settings (user_id, daily_limit_microusd) VALUES (%s, %s)"
            " ON CONFLICT (user_id) DO UPDATE SET daily_limit_microusd = excluded.daily_limit_microusd",
            (user["id"], body.daily_limit_microusd),
        )
        await audit(
            conn,
            f"user:{user['id']}",
            "settings.save",
            "executed",
            correlation_id=correlation_id.get(),
            detail=body.model_dump(),
        )
    return body
