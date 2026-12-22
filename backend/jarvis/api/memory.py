"""Projects, notes that wait for a decision, and what JARVIS remembers."""

from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Request
from pydantic import BaseModel, StringConstraints

from jarvis.api.errors import ApiError
from jarvis.api.session import User
from jarvis.core.memory.vault import file_name
from jarvis.core.security.audit import audit
from jarvis.logs import correlation_id

router = APIRouter()


class NewProject(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    payload_sha256: str  # what the user saw, so nothing else can be approved


@router.get("/projects")
async def list_projects(user: User, request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT id, name FROM projects WHERE owner_id = %s AND archived_at IS NULL ORDER BY lower(name)",
                (user["id"],),
            )
        ).fetchall()
    return {"items": [{"id": r[0], "name": r[1]} for r in rows]}


@router.post("/projects", status_code=201)
async def create_project(body: NewProject, user: User, request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        try:
            row = await (
                await conn.execute(
                    "INSERT INTO projects (owner_id, name, vault_folder) VALUES (%s, %s, %s) RETURNING id",
                    (user["id"], body.name, f"01-Projects/{file_name(body.name)}"),
                )
            ).fetchone()
        except psycopg.errors.UniqueViolation as e:
            raise ApiError(409, "project_exists", "A project with this name exists.") from e
    return {"id": row[0], "name": body.name}


@router.get("/approvals")
async def list_approvals(user: User, request: Request) -> dict:
    """Notes that wait for a decision, or for the worker to write them."""
    async with request.app.state.pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT a.id, t.conversation_id, a.status, a.payload, encode(a.payload_sha256, 'hex'), a.expires_at"
                " FROM approvals a JOIN tasks t ON t.id = a.task_id WHERE t.user_id = %s"
                " AND (a.status = 'approved' OR (a.status = 'pending' AND a.expires_at > now())) ORDER BY a.created_at",
                (user["id"],),
            )
        ).fetchall()
    shown = ("title", "body", "tags", "project", "folder", "similar")
    return {
        "items": [
            {
                "id": r[0],
                "conversation_id": r[1],
                "status": r[2],
                **{k: r[3][k] for k in shown},
                "payload_sha256": r[4],
                "expires_at": r[5],
            }
            for r in rows
        ]
    }


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: UUID, body: Decision, user: User, request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT a.status, a.payload_sha256, a.expires_at <= now(), a.action FROM approvals a"
                " JOIN tasks t ON t.id = a.task_id WHERE a.id = %s AND t.user_id = %s FOR UPDATE OF a",
                (approval_id, user["id"]),
            )
        ).fetchone()
        if not row:
            raise ApiError(404, "not_found", "No such item.")
        status, sha256, expired, action = row
        if status == "expired" or (status == "pending" and expired):
            raise ApiError(409, "approval_expired", "This request has expired.")
        if status != "pending":
            raise ApiError(409, "already_decided", "This was already decided.")
        if body.payload_sha256 != sha256.hex():
            raise ApiError(409, "approval_changed", "This is not the content you saw. Reload the page.")
        status = "approved" if body.decision == "approve" else "rejected"
        await conn.execute(
            "UPDATE approvals SET status = %s, decided_by = %s, decided_at = now() WHERE id = %s",
            (status, user["id"], approval_id),
        )
        await audit(
            conn,
            f"user:{user['id']}",
            action,
            status,
            target=str(approval_id),
            correlation_id=correlation_id.get(),
            detail={"sha256": sha256.hex()},
        )
    return {"status": status}


@router.get("/memories")
async def list_memories(user: User, request: Request) -> dict:
    # shortcut: the newest 500 without paging, add a cursor when someone has more
    async with request.app.state.pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT m.id, m.title, m.body, m.tags, p.name, m.origin, m.version, m.vault_path,"
                " m.missing_since IS NOT NULL, m.updated_at"
                " FROM memory_items m LEFT JOIN projects p ON p.id = m.project_id"
                " WHERE m.user_id = %s AND m.status = 'active' ORDER BY m.updated_at DESC LIMIT 500",
                (user["id"],),
            )
        ).fetchall()
    keys = ("id", "title", "body", "tags", "project", "origin", "version", "vault_path", "missing", "updated_at")
    return {"items": [dict(zip(keys, r, strict=True)) for r in rows]}


@router.delete("/memories/{memory_id}", status_code=204)
async def delete_memory(memory_id: UUID, user: User, request: Request) -> None:
    """Forget at once. The worker then moves the file to the vault's trash and deletes the text."""
    async with request.app.state.pool.connection() as conn:
        done = await conn.execute(
            "UPDATE memory_items SET status = 'rejected' WHERE id = %s AND user_id = %s AND status = 'active'",
            (memory_id, user["id"]),
        )
        if not done.rowcount:
            raise ApiError(404, "not_found", "No such item.")
        await audit(
            conn,
            f"user:{user['id']}",
            "memory.delete",
            "approved",
            target=str(memory_id),
            correlation_id=correlation_id.get(),
        )
