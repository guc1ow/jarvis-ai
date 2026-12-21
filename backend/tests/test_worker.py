import asyncio

import pytest
from psycopg_pool import AsyncConnectionPool

from jarvis import worker
from jarvis.core.task_manager import queue


@pytest.fixture
def add(db, user_id):
    def _add(agent="echo", deadline="1 hour", max_attempts=2):
        return db.execute(
            "INSERT INTO tasks (user_id, correlation_id, agent, input, budget_microusd, deadline_at, max_attempts)"
            " VALUES (%s, gen_random_uuid(), %s, '{\"n\": 1}', 1000, now() + %s::interval, %s) RETURNING id",
            (user_id, agent, deadline, max_attempts),
        ).fetchone()[0]

    return _add


def state(db, task_id):
    return db.execute("SELECT status, attempt, result, error FROM tasks WHERE id = %s", (task_id,)).fetchone()


def run(dsn, job):
    async def _run():
        async with AsyncConnectionPool(dsn, min_size=1, max_size=9, open=False) as pool:
            return await job(pool)

    return asyncio.run(_run())


async def echo(task):
    return {"echo": task.input}


def test_success_writes_result_and_events(app_dsn, db, add):
    t = add()
    assert run(app_dsn, lambda p: worker.run_one(p, {"echo": echo}))
    assert state(db, t) == ("succeeded", 1, {"echo": {"n": 1}}, None)
    events = db.execute("SELECT data->>'status' FROM task_events ORDER BY id").fetchall()
    assert events == [("running",), ("succeeded",)]


def test_each_task_runs_once_with_parallel_workers(app_dsn, add):
    seen = []

    async def note(task):
        seen.append(task.id)
        return {}

    for _ in range(20):
        add()

    async def job(pool):
        async def drain():
            while await worker.run_one(pool, {"echo": note}):
                pass

        await asyncio.gather(*(drain() for _ in range(6)))

    run(app_dsn, job)
    assert len(seen) == len(set(seen)) == 20


def test_failures_do_not_leak_the_exception_text(app_dsn, db, add):
    async def boom(task):
        raise ValueError("sk-secret")

    a, b = add(), add("missing")
    run(app_dsn, lambda p: worker.run_one(p, {"echo": boom}))
    run(app_dsn, lambda p: worker.run_one(p, {"echo": boom}))
    assert state(db, a)[3] == {"code": "internal"}
    assert state(db, b)[3] == {"code": "unknown_agent"}


def test_timeout(app_dsn, db, add):
    async def slow(task):
        await asyncio.sleep(30)

    t = add(deadline="0.5 s")
    run(app_dsn, lambda p: worker.run_one(p, {"echo": slow}))
    assert state(db, t)[0] == "timed_out"


def test_cancel_stops_the_handler(app_dsn, db, add, monkeypatch):
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0.1)
    stopped = []

    async def slow(task):
        db.execute("UPDATE tasks SET status = 'cancelling' WHERE id = %s", (task.id,))
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append(True)
            raise

    t = add()
    run(app_dsn, lambda p: worker.run_one(p, {"echo": slow}))
    assert state(db, t)[0] == "cancelled" and stopped


def test_dead_worker_task_is_retried_then_failed(app_dsn, db, add):
    t = add()

    async def crash_once(pool):
        async with pool.connection() as conn:
            task = await queue.claim(conn)
            await conn.execute("UPDATE tasks SET lease_until = now() - interval '1 s'")
            await queue.reap(conn)
        return task

    first = run(app_dsn, crash_once)
    assert state(db, t)[0] == "queued"
    second = run(app_dsn, lambda p: _claim(p))
    assert second.attempt == 2

    async def late(pool):
        async with pool.connection() as conn:
            return await queue.finish(conn, first, "succeeded", result={"stale": True})

    # The first worker wakes up late: it must not overwrite the second run.
    assert run(app_dsn, late) is False
    db.execute("UPDATE tasks SET lease_until = now() - interval '1 s'")
    run(app_dsn, _reap)
    assert state(db, t) == ("failed", 2, None, {"code": "worker_lost"})


def test_queued_task_past_deadline_is_closed(app_dsn, db, add):
    t = add(deadline="-1 s")
    assert run(app_dsn, lambda p: worker.run_one(p, {"echo": echo})) is False
    run(app_dsn, _reap)
    assert state(db, t)[0] == "timed_out"


async def _claim(pool):
    async with pool.connection() as conn:
        return await queue.claim(conn)


async def _reap(pool):
    async with pool.connection() as conn:
        return await queue.reap(conn)
