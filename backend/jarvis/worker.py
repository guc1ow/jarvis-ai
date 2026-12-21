import asyncio
import logging
import signal
import socket

import psycopg
from psycopg_pool import AsyncConnectionPool

from jarvis.core.task_manager import queue
from jarvis.core.task_manager.queue import Handler, Task
from jarvis.database import conninfo
from jarvis.logs import correlation_id, setup_logging

log = logging.getLogger("jarvis.worker")

RENEW_SECONDS = 5
IDLE_SECONDS = 1
CONCURRENCY = 4

# Agent name -> handler. The first one arrives with chat in slice 1.
HANDLERS: dict[str, Handler] = {}


async def _keep_lease(pool: AsyncConnectionPool, task: Task, running: asyncio.Task) -> None:
    while True:
        await asyncio.sleep(RENEW_SECONDS)
        async with pool.connection() as conn:
            if not await queue.renew(conn, task):
                running.cancel()
                return


async def run_one(pool: AsyncConnectionPool, handlers: dict[str, Handler]) -> bool:
    """Run one queued task. Returns False when the queue is empty."""
    async with pool.connection() as conn:
        task = await queue.claim(conn)
    if not task:
        return False
    correlation_id.set(task.correlation_id)
    handler = handlers.get(task.agent)
    result = error = None
    if not handler:
        status, error = "failed", {"code": "unknown_agent"}
    else:
        running = asyncio.ensure_future(handler(task))
        lease = asyncio.create_task(_keep_lease(pool, task, running))
        try:
            result = await asyncio.wait_for(running, task.seconds_left)
            status = "succeeded"
        except TimeoutError:
            status, error = "timed_out", {"code": "timeout"}
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # the worker itself is shutting down; the lease will expire and the task is retried
            status, error = "cancelled", None
        except Exception:
            log.exception("task %s failed", task.id)
            status, error = "failed", {"code": "internal"}
        finally:
            lease.cancel()
    async with pool.connection() as conn:
        if not await queue.finish(conn, task, status, result=result, error=error):
            log.warning("task %s was taken over, result dropped", task.id)
    return True


async def _loop(pool: AsyncConnectionPool) -> None:
    while True:
        try:
            worked = await run_one(pool, HANDLERS)
        except psycopg.OperationalError:
            log.exception("database unavailable")
            worked = False
        if not worked:
            await asyncio.sleep(IDLE_SECONDS)


async def _housekeeping(pool: AsyncConnectionPool, name: str) -> None:
    while True:
        try:
            async with pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO worker_heartbeats (worker) VALUES (%s)"
                    " ON CONFLICT (worker) DO UPDATE SET seen_at = now()",
                    (name,),
                )
                await conn.execute("DELETE FROM worker_heartbeats WHERE seen_at < now() - interval '1 day'")
                if n := await queue.reap(conn):
                    log.warning("recovered or closed %s stale tasks", n)
        except psycopg.OperationalError:
            log.exception("database unavailable")
        await asyncio.sleep(10)


async def main() -> None:
    setup_logging()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with AsyncConnectionPool(conninfo(), min_size=1, max_size=CONCURRENCY * 2 + 1, open=False) as pool:
        jobs = [asyncio.create_task(_housekeeping(pool, socket.gethostname()))]
        jobs += [asyncio.create_task(_loop(pool)) for _ in range(CONCURRENCY)]
        waiter = asyncio.create_task(stop.wait())
        # A loop only ends by crashing. Exit then, so Docker restarts the worker.
        done, _ = await asyncio.wait([waiter, *jobs], return_when=asyncio.FIRST_COMPLETED)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        for job in done - {waiter}:
            job.result()


if __name__ == "__main__":
    asyncio.run(main())
