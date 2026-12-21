from psycopg import AsyncConnection
from psycopg.types.json import Jsonb


async def audit(
    conn: AsyncConnection,
    actor: str,
    action: str,
    decision: str,
    *,
    target: str | None = None,
    correlation_id: str | None = None,
    detail: dict | None = None,
) -> None:
    """Record ids and hashes only. Never pass secrets, message text or note text."""
    await conn.execute(
        "INSERT INTO audit_log (actor, action, target, decision, correlation_id, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (actor, action, target, decision, correlation_id, Jsonb(detail or {})),
    )
