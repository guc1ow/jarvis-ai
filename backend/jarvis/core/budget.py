"""Money is reserved before a call and corrected after it. Days are UTC."""

from psycopg import AsyncConnection


class BudgetExceeded(Exception):
    pass


async def reserve(conn: AsyncConnection, task_id: str, user_id: str, amount: int) -> None:
    async with conn.transaction():
        day = (await (await conn.execute("SELECT (now() AT TIME ZONE 'utc')::date")).fetchone())[0]
        # The limit follows the setting, so a change applies to the current day too.
        await conn.execute(
            "INSERT INTO daily_budgets (user_id, day, limit_microusd)"
            " VALUES (%s, %s, coalesce((SELECT daily_limit_microusd FROM settings WHERE user_id = %s), 2000000))"
            " ON CONFLICT (user_id, day) DO UPDATE SET limit_microusd = excluded.limit_microusd",
            (user_id, day, user_id),
        )
        ok = await conn.execute(
            "UPDATE daily_budgets SET reserved_microusd = reserved_microusd + %s"
            " WHERE user_id = %s AND day = %s AND spent_microusd + reserved_microusd + %s <= limit_microusd",
            (amount, user_id, day, amount),
        )
        if not ok.rowcount:
            raise BudgetExceeded("daily")
        ok = await conn.execute(
            "UPDATE tasks SET reserved_microusd = %s, reserved_day = %s"
            " WHERE id = %s AND reserved_microusd = 0 AND spent_microusd + %s <= budget_microusd",
            (amount, day, task_id, amount),
        )
        if not ok.rowcount:
            raise BudgetExceeded("task")


async def settle(conn: AsyncConnection, task_id: str, cost: int | None, attempt: int | None = None) -> None:
    """Replace the reservation with the real cost. None means unknown: then the whole reservation counts as spent.

    With an attempt number, a worker that lost the task cannot touch the reservation of the next attempt.
    """
    async with conn.transaction():
        row = await (
            await conn.execute(
                "SELECT user_id, reserved_microusd, reserved_day FROM tasks"
                " WHERE id = %s AND attempt = coalesce(%s, attempt) FOR UPDATE",
                (task_id, attempt),
            )
        ).fetchone()
        if not row or row[2] is None:
            return
        user_id, reserved, day = row
        spent = reserved if cost is None else cost
        await conn.execute(
            "UPDATE daily_budgets SET reserved_microusd = reserved_microusd - %s, spent_microusd = spent_microusd + %s"
            " WHERE user_id = %s AND day = %s",
            (reserved, spent, user_id, day),
        )
        await conn.execute(
            "UPDATE tasks SET reserved_microusd = 0, reserved_day = NULL, spent_microusd = spent_microusd + %s"
            " WHERE id = %s",
            (spent, task_id),
        )
