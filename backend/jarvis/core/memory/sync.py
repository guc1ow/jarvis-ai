"""Carries approved notes into the vault and the user's edits back into the database."""

import asyncio
import logging
import time

import psycopg
from psycopg_pool import AsyncConnectionPool

from jarvis.core.memory.notes import payload_hash
from jarvis.core.memory.vault import Vault, render
from jarvis.core.security.audit import audit

log = logging.getLogger("jarvis.vault")

SYNC_SECONDS = 15


async def run(pool: AsyncConnectionPool, vault: Vault) -> None:
    """Write approved notes every second, and look for edits less often."""
    synced = 0.0
    while True:
        try:
            await write_approved(pool, vault)
            if time.monotonic() - synced >= SYNC_SECONDS:
                await sync(pool, vault)
                await remove_deleted(pool, vault)
                synced = time.monotonic()
        except psycopg.OperationalError:
            log.exception("database unavailable")
        except OSError as e:
            # Nothing is lost: the work stays in the database until the folder is back.
            log.error("the vault is unavailable: %s", e.strerror or e)
            await asyncio.sleep(SYNC_SECONDS)
        await asyncio.sleep(1)


async def write_approved(pool: AsyncConnectionPool, vault: Vault) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE approvals SET status = 'expired' WHERE status = 'pending' AND expires_at <= now()")
        rows = await (
            await conn.execute(
                "SELECT id FROM approvals WHERE status = 'approved' AND action = 'vault.create_note'"
                " ORDER BY decided_at"
            )
        ).fetchall()
    failed = None
    for (approval_id,) in rows:
        try:
            await _write(pool, vault, approval_id)
        except OSError as e:
            failed = e  # one bad note must not hold back the others
    if failed:
        raise failed


async def _write(pool: AsyncConnectionPool, vault: Vault, approval_id) -> None:
    async with pool.connection() as conn, conn.transaction():
        row = await (
            await conn.execute(
                "SELECT a.payload, a.payload_sha256, a.decided_by, a.decided_at, t.correlation_id"
                " FROM approvals a JOIN tasks t ON t.id = a.task_id"
                " WHERE a.id = %s AND a.status = 'approved' FOR UPDATE OF a SKIP LOCKED",
                (approval_id,),
            )
        ).fetchone()
        if not row:
            return
        payload, sha256, user_id, decided_at, correlation = row
        same = payload_hash(payload) == sha256
        if same:
            # An earlier try may have written the file and died before it could say so.
            files = await asyncio.to_thread(vault.scan)
            note = next((f for f in files if f.memory_id == payload["id"]), None)
            if not note:
                text = render(
                    memory_id=payload["id"],
                    title=payload["title"],
                    body=payload["body"],
                    tags=payload["tags"],
                    project=payload["project"],
                    approved_at=decided_at,
                )
                note = await asyncio.to_thread(vault.create, payload["folder"], payload["title"], text)
            await conn.execute(
                "INSERT INTO memory_items (id, user_id, scope, project_id, title, body, tags, origin, status,"
                " vault_path, vault_sha256, approved_by, approved_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, 'agent_proposed', 'active', %s, %s, %s, %s)",
                (
                    payload["id"],
                    user_id,
                    "project" if payload["project_id"] else "personal",
                    payload["project_id"],
                    note.title,
                    note.body,
                    payload["tags"],
                    note.path,
                    note.sha256,
                    user_id,
                    decided_at,
                ),
            )
            # The chat may be gone by now, and its sources with it.
            await conn.execute(
                "INSERT INTO memory_sources (memory_id, message_id) SELECT %s, id FROM messages WHERE id = %s",
                (payload["id"], payload["message_id"]),
            )
            await conn.execute(
                "INSERT INTO memory_sources (memory_id, source_id)"
                " SELECT %s, id FROM sources WHERE id = ANY(%s::uuid[])",
                (payload["id"], payload["source_ids"]),
            )
        outcome = "executed" if same else "failed"
        await conn.execute(
            "UPDATE approvals SET status = %s, executed_at = now() WHERE id = %s", (outcome, approval_id)
        )
        await audit(
            conn,
            "system",
            "vault.create_note",
            outcome,
            target=payload["id"] if same else None,
            correlation_id=str(correlation),
            detail={"approval_id": str(approval_id), "sha256": sha256.hex()},
        )


async def sync(pool: AsyncConnectionPool, vault: Vault) -> None:
    """Take over what the user changed in Obsidian. The file always wins, and the old text stays as a revision."""
    async with pool.connection() as conn:
        # Rows first. A note written after this is not in the list, so it cannot look missing.
        rows = await (
            await conn.execute(
                "SELECT id, vault_path, vault_sha256, missing_since FROM memory_items WHERE vault_path IS NOT NULL"
            )
        ).fetchall()
    if not rows:
        return
    files = await asyncio.to_thread(vault.scan)
    by_path, by_id = {f.path: f for f in files}, {f.memory_id: f for f in files if f.memory_id}
    async with pool.connection() as conn, conn.transaction():
        for memory_id, path, sha256, missing in rows:
            # By id, because files get renamed and moved. A copy has the same id, so the known path goes first.
            file = by_path.get(path)
            if not file or file.memory_id not in (str(memory_id), None):
                file = by_id.get(str(memory_id))
            if not file:
                if not missing:
                    await conn.execute("UPDATE memory_items SET missing_since = now() WHERE id = %s", (memory_id,))
            elif missing or (file.path, file.sha256) != (path, sha256):
                await conn.execute(
                    "UPDATE memory_items SET vault_path = %(path)s, vault_sha256 = %(sha)s, missing_since = NULL,"
                    " origin = CASE WHEN (title, body) = (%(title)s, %(body)s) THEN origin ELSE 'vault_edit' END,"
                    " title = %(title)s, body = %(body)s WHERE id = %(id)s",
                    {"path": file.path, "sha": file.sha256, "title": file.title, "body": file.body, "id": memory_id},
                )


async def remove_deleted(pool: AsyncConnectionPool, vault: Vault) -> None:
    """Finish what the user deleted in the app: move the file to the vault's trash and drop the text here."""
    async with pool.connection() as conn:
        rows = await (
            await conn.execute("SELECT id, vault_path, missing_since FROM memory_items WHERE status = 'rejected'")
        ).fetchall()
        for memory_id, path, missing in rows:
            async with conn.transaction():
                if path and not missing:
                    await asyncio.to_thread(vault.trash, path)
                await conn.execute("DELETE FROM approvals WHERE payload->>'id' = %s", (str(memory_id),))
                await conn.execute("DELETE FROM memory_items WHERE id = %s", (memory_id,))
                # Sources of a deleted chat were kept only for this note.
                await conn.execute(
                    "DELETE FROM sources s USING tasks t WHERE t.id = s.task_id AND t.conversation_id IS NULL"
                    " AND NOT EXISTS (SELECT 1 FROM memory_sources m WHERE m.source_id = s.id)"
                )
                await audit(conn, "system", "memory.delete", "executed", target=str(memory_id))
