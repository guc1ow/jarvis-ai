import asyncio
import logging
import os
import signal
import socket
from pathlib import Path

import psycopg
from psycopg_pool import AsyncConnectionPool

from jarvis.bridges import hermes as bridge
from jarvis.bridges.hermes import Hermes
from jarvis.core.memory import sync
from jarvis.core.memory.vault import Vault
from jarvis.core.orchestrator import chat
from jarvis.core.task_manager import queue
from jarvis.core.task_manager.queue import Handler, Task, TaskFailed
from jarvis.database import conninfo
from jarvis.logs import correlation_id, setup_logging
from jarvis.providers import registry
from jarvis.providers.base import ModelProvider, ProviderError
from jarvis.providers.perplexity import PerplexitySearch

log = logging.getLogger("jarvis.worker")

RENEW_SECONDS = 1  # also how fast a cancel is noticed
IDLE_SECONDS = 1
CONCURRENCY = 4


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
        except TaskFailed as e:
            status, error = "failed", {"code": e.code}
        except Exception:
            log.exception("task %s failed", task.id)
            status, error = "failed", {"code": "internal"}
        finally:
            lease.cancel()
    async with pool.connection() as conn:
        if not await queue.finish(conn, task, status, result=result, error=error):
            log.warning("task %s was taken over, result dropped", task.id)
    return True


async def _loop(pool: AsyncConnectionPool, handlers: dict[str, Handler]) -> None:
    while True:
        try:
            worked = await run_one(pool, handlers)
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


async def check_providers(
    pool: AsyncConnectionPool,
    providers: dict[str, ModelProvider],
    searcher: PerplexitySearch | None = None,
    hermes: Hermes | None = None,
) -> None:
    async def state(name: str) -> str:
        if name not in providers:
            return "not_configured"
        try:
            await providers[name].models()
            return "ok"
        except ProviderError as e:
            return e.code

    names = ("anthropic", "openai", "local")
    states = await asyncio.gather(*map(state, names))
    # Every search costs money, so a working key is not checked, only that there is one.
    engine = "off"
    if hermes:
        try:
            engine = "ok" if await hermes.providers() or states[2] == "ok" else "not_configured"
        except TaskFailed:
            engine = "unavailable"
    names, states = (*names, "perplexity", "hermes"), [*states, "unknown" if searcher else "not_configured", engine]
    async with pool.connection() as conn:
        for name, value in zip(names, states, strict=True):
            await conn.execute(
                "INSERT INTO provider_status (provider, state) VALUES (%s, %s)"
                " ON CONFLICT (provider) DO UPDATE SET state = excluded.state, checked_at = now()",
                (name, value),
            )


async def _watch_providers(
    pool: AsyncConnectionPool,
    providers: dict[str, ModelProvider],
    searcher: PerplexitySearch | None,
    hermes: Hermes | None,
) -> None:
    while True:
        try:
            await check_providers(pool, providers, searcher, hermes)
        except psycopg.OperationalError:
            log.exception("database unavailable")
        await asyncio.sleep(60)


async def main() -> None:
    setup_logging()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with AsyncConnectionPool(conninfo(), min_size=1, max_size=CONCURRENCY * 2 + 1, open=False) as pool:
        jobs = [asyncio.create_task(_housekeeping(pool, socket.gethostname()))]
        providers, searcher, hermes = registry.build(), registry.build_search(), registry.build_hermes()
        jobs.append(asyncio.create_task(_watch_providers(pool, providers, searcher, hermes)))
        jobs.append(asyncio.create_task(sync.run(pool, Vault(Path(os.environ["VAULT_PATH"])))))
        assistant = chat.make_handler(pool, providers, searcher)
        handlers = {
            "main": assistant,
            "memory": assistant,
            "hermes": bridge.make_handler(pool, hermes, providers),
        }
        jobs += [asyncio.create_task(_loop(pool, handlers)) for _ in range(CONCURRENCY)]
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
