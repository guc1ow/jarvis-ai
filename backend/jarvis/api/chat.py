import asyncio
import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StringConstraints

from jarvis.api.errors import ApiError
from jarvis.api.session import User
from jarvis.core.model_router.catalog import MODELS
from jarvis.core.security.audit import audit
from jarvis.logs import correlation_id

router = APIRouter()

TASK_BUDGET = 500_000  # micro-dollars
TIMEOUT = "3 minutes"
# Room for a second attempt, because a crash of the worker counts the first reservation as spent.
HERMES_BUDGET = 1_000_000
HERMES_TIMEOUT = "10 minutes"
FINAL = {"succeeded", "failed", "cancelled", "timed_out"}
POLL_SECONDS = 0.15
KEEPALIVE_SECONDS = 15

NOT_FOUND = "No such item."


class NewMessage(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]
    model: str | None = Field(None, max_length=100)
    input_mode: Literal["text", "voice"] = "text"
    research: bool = False  # search the web first; the search query goes to Perplexity
    agent: Literal["main", "hermes"] = "main"  # hermes: a longer web research, done outside Core


class NewConversation(BaseModel):
    project_id: UUID | None = None


@router.get("/conversations")
async def list_conversations(
    user: User, request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 50, cursor: UUID | None = None
) -> dict:
    async with request.app.state.pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT id, title, created_at, project_id FROM conversations"
                " WHERE user_id = %(u)s AND (%(c)s::uuid IS NULL OR (created_at, id) <"
                " (SELECT created_at, id FROM conversations WHERE id = %(c)s AND user_id = %(u)s))"
                " ORDER BY created_at DESC, id DESC LIMIT %(n)s",
                {"u": user["id"], "c": cursor, "n": limit + 1},
            )
        ).fetchall()
    items = [{"id": r[0], "title": r[1], "created_at": r[2], "project_id": r[3]} for r in rows[:limit]]
    return {"items": items, "next_cursor": items[-1]["id"] if len(rows) > limit else None}


@router.post("/conversations", status_code=201)
async def create_conversation(user: User, request: Request, body: NewConversation | None = None) -> dict:
    project_id = body and body.project_id
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO conversations (user_id, project_id) SELECT %(u)s, %(p)s WHERE %(p)s::uuid IS NULL"
                " OR EXISTS (SELECT 1 FROM projects WHERE id = %(p)s AND owner_id = %(u)s) RETURNING id",
                {"u": user["id"], "p": project_id},
            )
        ).fetchone()
    if not row:
        raise ApiError(404, "not_found", NOT_FOUND)
    return {"id": row[0], "title": None, "project_id": project_id}


async def _own_conversation(conn, conversation_id: UUID, user: dict) -> None:
    """Also locks the row, so sending and deleting cannot overlap."""
    row = await (
        await conn.execute(
            "SELECT 1 FROM conversations WHERE id = %s AND user_id = %s FOR UPDATE", (conversation_id, user["id"])
        )
    ).fetchone()
    if not row:
        raise ApiError(404, "not_found", NOT_FOUND)


async def _active_task(conn, conversation_id: UUID) -> UUID | None:
    row = await (
        await conn.execute(
            "SELECT id FROM tasks WHERE conversation_id = %s"
            " AND status IN ('queued', 'running', 'waiting_approval', 'cancelling')",
            (conversation_id,),
        )
    ).fetchone()
    return row and row[0]


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: UUID, user: User, request: Request) -> None:
    async with request.app.state.pool.connection() as conn:
        await _own_conversation(conn, conversation_id, user)
        if await _active_task(conn, conversation_id):
            raise ApiError(409, "conflict", "Stop the running answer first.")
        # Search queries repeat what the user asked, so they go too, unless a memory rests on the source.
        await conn.execute(
            "DELETE FROM sources s USING tasks t WHERE t.id = s.task_id AND t.conversation_id = %s"
            " AND NOT EXISTS (SELECT 1 FROM memory_sources m WHERE m.source_id = s.id)",
            (conversation_id,),
        )
        # Proposed notes repeat the chat too. An approved one stays, because the user asked for it.
        await conn.execute(
            "DELETE FROM approvals a USING tasks t WHERE t.id = a.task_id AND t.conversation_id = %s"
            " AND a.status IN ('pending', 'rejected', 'expired')",
            (conversation_id,),
        )
        await conn.execute("DELETE FROM conversations WHERE id = %s", (conversation_id,))
        await audit(
            conn,
            f"user:{user['id']}",
            "conversation.delete",
            "executed",
            target=str(conversation_id),
            correlation_id=correlation_id.get(),
        )


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(conversation_id: UUID, user: User, request: Request) -> dict:
    """The newest 200 messages, oldest first, and the task that is still answering."""
    async with request.app.state.pool.connection() as conn:
        await _own_conversation(conn, conversation_id, user)
        rows = await (
            await conn.execute(
                "SELECT m.id, m.role, m.content->>'text', m.complete, m.content->>'model', c.route_reason, c.cost,"
                " s.items, m.content->'memories'"
                " FROM messages m LEFT JOIN LATERAL ("
                "   SELECT (array_agg(route_reason ORDER BY id DESC) FILTER (WHERE purpose IN ('chat', 'research')))[1]"
                "     AS route_reason,"
                "     CASE WHEN bool_and(cost_microusd IS NOT NULL) THEN sum(cost_microusd)::bigint END AS cost"
                "   FROM model_calls WHERE task_id = m.task_id) c ON true"
                " LEFT JOIN LATERAL ("
                "   SELECT jsonb_agg(jsonb_build_object('id', id, 'position', position, 'url', url, 'title', title,"
                "     'published_on', published_on, 'query', query) ORDER BY position) AS items"
                "   FROM sources WHERE task_id = m.task_id) s ON true"
                " WHERE m.conversation_id = %s ORDER BY m.id DESC LIMIT 200",
                (conversation_id,),
            )
        ).fetchall()
        active = await _active_task(conn, conversation_id)
    keys = ("id", "role", "text", "complete", "model", "route_reason", "cost_microusd", "sources", "memories")
    return {"items": [dict(zip(keys, r, strict=True)) for r in reversed(rows)], "active_task_id": active}


@router.post("/conversations/{conversation_id}/messages", status_code=202)
async def send_message(
    conversation_id: UUID,
    body: NewMessage,
    user: User,
    request: Request,
    idempotency_key: Annotated[str, Header(min_length=8, max_length=100)],
) -> dict:
    if body.model and body.model not in MODELS:
        raise ApiError(422, "invalid_request", "Unknown model.")
    digest = hashlib.sha256(json.dumps([str(conversation_id), body.model_dump()]).encode()).hexdigest()
    async with request.app.state.pool.connection() as conn:
        await _own_conversation(conn, conversation_id, user)
        old = await (
            await conn.execute(
                "SELECT id, input FROM tasks WHERE user_id = %s AND idempotency_key = %s", (user["id"], idempotency_key)
            )
        ).fetchone()
        if old:
            if old[1].get("request_sha256") != digest:
                raise ApiError(409, "idempotency_mismatch", "This key was used for another message.")
            return _accepted(old[0], old[1]["message_id"])
        if await _active_task(conn, conversation_id):
            raise ApiError(409, "conflict", "Wait for the current answer, or stop it.")
        message_id = (
            await (
                await conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, input_mode)"
                    " VALUES (%s, 'user', %s, %s) RETURNING id",
                    (conversation_id, Jsonb({"text": body.text}), body.input_mode),
                )
            ).fetchone()
        )[0]
        await conn.execute(
            "UPDATE conversations SET title = coalesce(title, %s) WHERE id = %s",
            (body.text.splitlines()[0][:80], conversation_id),
        )
        task_input = {
            "message_id": message_id,
            "model": body.model,
            "research": body.research,
            "voice": body.input_mode == "voice",
            "request_sha256": digest,
        }
        try:
            task_id = await _new_task(conn, user, conversation_id, body.agent, task_input, idempotency_key)
        except psycopg.errors.UniqueViolation as e:
            # The same key raced in another conversation.
            raise ApiError(409, "idempotency_mismatch", "This key was used for another message.") from e
    return _accepted(task_id, message_id)


async def _new_task(conn, user: dict, conversation_id: UUID, agent: str, task_input: dict, key: str | None) -> UUID:
    limits = (HERMES_BUDGET, HERMES_TIMEOUT) if agent == "hermes" else (TASK_BUDGET, TIMEOUT)
    row = await (
        await conn.execute(
            "INSERT INTO tasks (user_id, conversation_id, correlation_id, idempotency_key, agent, input,"
            " budget_microusd, deadline_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, now() + %s::interval) RETURNING id",
            (user["id"], conversation_id, correlation_id.get(), key, agent, Jsonb(task_input), *limits),
        )
    ).fetchone()
    return row[0]


@router.post("/messages/{message_id}/remember", status_code=202)
async def remember(message_id: int, user: User, request: Request) -> dict:
    """Draft a note from this answer. It is saved only after the user approves it."""
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT m.conversation_id, t.input->>'model' FROM messages m"
                " JOIN conversations c ON c.id = m.conversation_id LEFT JOIN tasks t ON t.id = m.task_id"
                " WHERE m.id = %s AND c.user_id = %s AND m.role = 'assistant' AND m.complete",
                (message_id, user["id"]),
            )
        ).fetchone()
        if not row:
            raise ApiError(404, "not_found", NOT_FOUND)
        await _own_conversation(conn, row[0], user)
        if await _active_task(conn, row[0]):
            raise ApiError(409, "conflict", "Wait for the current answer, or stop it.")
        # The same model choice as the answer, so a chat with a local model stays local.
        task_id = await _new_task(conn, user, row[0], "memory", {"message_id": message_id, "model": row[1]}, None)
    return _accepted(task_id, message_id)


def _accepted(task_id: UUID, message_id: int) -> dict:
    return {"message_id": message_id, "task_id": task_id, "events_url": f"/api/v1/tasks/{task_id}/events"}


@router.get("/sources/{source_id}")
async def get_source(source_id: UUID, user: User, request: Request) -> dict:
    """The text that the answer was based on."""
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT s.id, s.url, s.title, s.published_on, s.retrieved_at, s.excerpt FROM sources s"
                " JOIN tasks t ON t.id = s.task_id WHERE s.id = %s AND t.user_id = %s",
                (source_id, user["id"]),
            )
        ).fetchone()
    if not row:
        raise ApiError(404, "not_found", NOT_FOUND)
    return dict(zip(("id", "url", "title", "published_on", "retrieved_at", "excerpt"), row, strict=True))


@router.get("/tasks/{task_id}")
async def get_task(task_id: UUID, user: User, request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT id, agent, status, error->>'code', spent_microusd, budget_microusd, created_at, finished_at"
                " FROM tasks WHERE id = %s AND user_id = %s",
                (task_id, user["id"]),
            )
        ).fetchone()
    if not row:
        raise ApiError(404, "not_found", NOT_FOUND)
    keys = ("id", "agent", "status", "error", "spent_microusd", "budget_microusd", "created_at", "finished_at")
    return dict(zip(keys, row, strict=True))


@router.post("/tasks/{task_id}/cancel", status_code=202)
async def cancel_task(task_id: UUID, user: User, request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "UPDATE tasks SET"
                "   finished_at = CASE WHEN status = 'queued' THEN now() ELSE finished_at END,"
                "   status = CASE status WHEN 'queued' THEN 'cancelled' WHEN 'running' THEN 'cancelling'"
                "     ELSE status END"
                " WHERE id = %s AND user_id = %s RETURNING status",
                (task_id, user["id"]),
            )
        ).fetchone()
        if not row:
            raise ApiError(404, "not_found", NOT_FOUND)
        if row[0] == "cancelled":
            await conn.execute(
                "INSERT INTO task_events (task_id, type, data) SELECT %(t)s, 'task.status', %(d)s"
                " WHERE NOT EXISTS (SELECT 1 FROM task_events WHERE task_id = %(t)s AND data->>'status' = 'cancelled')",
                {"t": task_id, "d": Jsonb({"status": "cancelled", "error": None})},
            )
    return {"status": row[0]}


@router.get("/tasks/{task_id}/events")
async def task_events(
    task_id: UUID, user: User, request: Request, last_event_id: Annotated[int, Header(ge=0)] = 0
) -> StreamingResponse:
    """Server-sent events. A client that reconnects continues after the last event it saw."""
    await get_task(task_id, user, request)
    pool = request.app.state.pool

    async def stream():
        last, quiet = last_event_id, 0.0
        # shortcut: polls the table, fine for a few open tabs, switch to LISTEN/NOTIFY for many users
        while True:
            async with pool.connection() as conn:
                rows = await (
                    await conn.execute(
                        "SELECT id, type, data FROM task_events WHERE task_id = %s AND id > %s ORDER BY id",
                        (task_id, last),
                    )
                ).fetchall()
                if not rows:
                    # Reconnected after the end: say so again instead of waiting forever.
                    done = await (
                        await conn.execute("SELECT status, error->>'code' FROM tasks WHERE id = %s", (task_id,))
                    ).fetchone()
                    if not done or done[0] in FINAL:
                        rows = [(last, "task.status", {"status": done[0], "error": done[1]} if done else {})]
            for event_id, kind, data in rows:
                last = event_id
                yield f"id: {event_id}\nevent: {kind}\ndata: {json.dumps(data)}\n\n"
                if kind == "task.status" and data.get("status") not in ("running", "queued"):
                    return
            quiet = 0.0 if rows else quiet + POLL_SECONDS
            if quiet >= KEEPALIVE_SECONDS:
                quiet = 0.0
                yield ": keep-alive\n\n"
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
