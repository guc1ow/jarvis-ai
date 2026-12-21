"""The tasks table is the ledger and the queue. Each state change and its event share a transaction."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

LEASE_SECONDS = 60


@dataclass(frozen=True)
class Task:
    id: str
    agent: str
    input: dict
    attempt: int
    correlation_id: str
    seconds_left: float


Handler = Callable[[Task], Awaitable[dict]]


async def _event(conn: AsyncConnection, task_id: str, status: str) -> None:
    await conn.execute(
        "INSERT INTO task_events (task_id, type, data) VALUES (%s, 'task.status', %s)",
        (task_id, Jsonb({"status": status})),
    )


async def claim(conn: AsyncConnection) -> Task | None:
    async with conn.transaction():
        row = await (
            await conn.execute(
                """UPDATE tasks SET status = 'running', attempt = attempt + 1,
                     lease_until = now() + make_interval(secs => %s)
                   WHERE id = (SELECT id FROM tasks
                               WHERE status = 'queued' AND run_after <= now() AND deadline_at > now()
                               ORDER BY run_after FOR UPDATE SKIP LOCKED LIMIT 1)
                   RETURNING id, agent, input, attempt, correlation_id,
                     extract(epoch FROM deadline_at - now())::float8""",
                (LEASE_SECONDS,),
            )
        ).fetchone()
        if not row:
            return None
        await _event(conn, row[0], "running")
    return Task(str(row[0]), row[1], row[2], row[3], str(row[4]), row[5])


async def renew(conn: AsyncConnection, task: Task) -> bool:
    """Extend the lease. False means stop: the task was cancelled or taken over."""
    cur = await conn.execute(
        "UPDATE tasks SET lease_until = now() + make_interval(secs => %s)"
        " WHERE id = %s AND attempt = %s AND status = 'running'",
        (LEASE_SECONDS, task.id, task.attempt),
    )
    return cur.rowcount == 1


async def finish(
    conn: AsyncConnection, task: Task, status: str, *, result: dict | None = None, error: dict | None = None
) -> bool:
    """Close the task. The attempt number stops a worker that lost its lease from overwriting a newer run."""
    async with conn.transaction():
        row = await (
            await conn.execute(
                """UPDATE tasks SET status = CASE WHEN status = 'cancelling' THEN 'cancelled' ELSE %s END,
                     result = %s, error = %s, lease_until = NULL, finished_at = now()
                   WHERE id = %s AND attempt = %s AND status IN ('running', 'cancelling') RETURNING status""",
                (
                    status,
                    Jsonb(result) if result is not None else None,
                    Jsonb(error) if error is not None else None,
                    task.id,
                    task.attempt,
                ),
            )
        ).fetchone()
        if row:
            await _event(conn, task.id, row[0])
    return row is not None


async def reap(conn: AsyncConnection) -> int:
    """Recover tasks whose worker died, and close queued tasks that are past their deadline."""
    async with conn.transaction():
        rows = await (
            await conn.execute(
                """WITH stale AS (
                     SELECT id, CASE
                       WHEN status = 'cancelling' THEN 'cancelled'
                       WHEN deadline_at <= now() THEN 'timed_out'
                       WHEN attempt < max_attempts THEN 'queued'
                       ELSE 'failed' END AS next
                     FROM tasks
                     WHERE (status IN ('running', 'cancelling') AND lease_until < now())
                        OR (status = 'queued' AND deadline_at <= now())
                     FOR UPDATE SKIP LOCKED)
                   UPDATE tasks t SET status = s.next, lease_until = NULL,
                     finished_at = CASE WHEN s.next = 'queued' THEN NULL ELSE now() END,
                     error = CASE WHEN s.next = 'failed' THEN '{"code": "worker_lost"}'::jsonb ELSE t.error END
                   FROM stale s WHERE t.id = s.id RETURNING t.id, t.status"""
            )
        ).fetchall()
        for task_id, status in rows:
            await _event(conn, task_id, status)
    return len(rows)
