"""The main agent: answers one chat message. No tools yet."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from jarvis.core import budget
from jarvis.core.model_router import router
from jarvis.core.model_router.catalog import PRICE_VERSION, Model
from jarvis.core.task_manager.queue import Task, TaskFailed
from jarvis.providers.base import Done, Message, ModelProvider, ProviderError, Request, TextDelta, Usage

log = logging.getLogger("jarvis.chat")

HISTORY_CHARS = 60_000
MAX_OUTPUT = {"cheap": 4096, "strong": 8192, "max": 8192, "local": 4096}
FLUSH_SECONDS = 0.1
# Characters per token. Low on purpose: Polish needs more tokens than English, and a reservation must not be too small.
CHARS_PER_TOKEN = 2
TRY_NEXT = {"rate_limited", "auth", "unavailable"}

SYSTEM = """You are JARVIS, a personal assistant. Answer in the language the user writes in.
Give the answer first, then only the detail that helps. Say so when you are unsure or do not know.
You have no tools in this version: you cannot browse the web, read files, remember other conversations \
or act in other apps. Never claim that you did. Point out mistakes in the user's reasoning plainly."""


def _tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN + 1


async def _history(conn, conversation_id: str, upto: int) -> list[Message]:
    rows = await (
        await conn.execute(
            "SELECT role, content->>'text', complete FROM messages"
            " WHERE conversation_id = %s AND id <= %s AND role IN ('user', 'assistant') ORDER BY id DESC LIMIT 200",
            (conversation_id, upto),
        )
    ).fetchall()
    picked, size = [], 0
    for role, text, complete in rows:
        size += len(text)
        if picked and size > HISTORY_CHARS:
            break
        picked.append(Message(role, text if complete else f"{text}\n[This answer was cut off here.]"))
    picked.reverse()
    while picked[0].role != "user":
        picked.pop(0)
    return picked


class _Answer:
    """Collects the text and writes it to the event log in small batches."""

    def __init__(self, pool: AsyncConnectionPool, task_id: str):
        self.pool, self.task_id, self.text = pool, task_id, ""
        self._sent, self._last = 0, 0.0

    async def add(self, text: str) -> None:
        self.text += text
        if time.monotonic() - self._last >= FLUSH_SECONDS:
            await self.flush()

    async def flush(self) -> None:
        if len(self.text) > self._sent:
            await emit(self.pool, self.task_id, "text.delta", {"text": self.text[self._sent :]})
            self._sent, self._last = len(self.text), time.monotonic()


async def emit(pool: AsyncConnectionPool, task_id: str, kind: str, data: dict) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO task_events (task_id, type, data) VALUES (%s, %s, %s)", (task_id, kind, Jsonb(data))
        )


def make_handler(pool: AsyncConnectionPool, providers: dict[str, ModelProvider]) -> Callable[[Task], Awaitable[dict]]:
    async def handle(task: Task) -> dict:
        async with pool.connection() as conn:
            messages = await _history(conn, task.conversation_id, task.input["message_id"])
            healthy = await (await conn.execute("SELECT provider FROM provider_status WHERE state = 'ok'")).fetchall()
        # A second attempt starts the answer again, so the client must drop what it has.
        await emit(pool, task.id, "text.reset", {})
        candidates = router.choose(messages[-1].text, task.input.get("model"), {row[0] for row in healthy})
        failed = None
        for model, reason in candidates:
            if model.provider not in providers:
                continue
            if failed:
                reason = f"fallback:{failed}"
            try:
                return await _answer(pool, providers[model.provider], task, model, reason, messages)
            except ProviderError as e:
                log.warning("%s failed: %s", model.id, e)
                if e.code not in TRY_NEXT:
                    raise TaskFailed(f"provider_{e.code}") from e
                failed = e.code
        raise TaskFailed(f"provider_{failed}" if failed else "no_model")

    return handle


async def _answer(
    pool: AsyncConnectionPool,
    provider: ModelProvider,
    task: Task,
    model: Model,
    reason: str,
    messages: list[Message],
) -> dict:
    max_output = MAX_OUTPUT[model.tier]
    prompt_tokens = _tokens(SYSTEM) + sum(_tokens(m.text) for m in messages)
    # The whole prompt could be a cache write, the most expensive kind of input.
    worst_case = model.cost(Usage(cache_write_tokens=prompt_tokens, output_tokens=max_output))
    try:
        async with pool.connection() as conn:
            await budget.reserve(conn, task.id, task.user_id, worst_case)
    except budget.BudgetExceeded as e:
        raise TaskFailed(f"budget_exceeded_{e}") from e
    await emit(pool, task.id, "route.selected", {"provider": model.provider, "model": model.label, "reason": reason})

    answer = _Answer(pool, task.id)
    started, first, usage, outcome = time.monotonic(), None, None, "error"
    try:
        async for event in provider.stream(Request(model.id, SYSTEM, messages, max_output)):
            if isinstance(event, TextDelta):
                first = first or time.monotonic()
                await answer.add(event.text)
            elif isinstance(event, Done):
                usage, outcome = event.usage, event.outcome
        await answer.flush()
        if outcome == "refused" and not answer.text:
            raise TaskFailed("refused")
        if not answer.text:
            raise TaskFailed("empty_answer")
        complete = True
    except ProviderError as e:
        outcome = e.code
        if answer.text:
            # The user already saw text from this model. Keep it and let them retry.
            raise TaskFailed("provider_interrupted") from e
        raise
    except asyncio.CancelledError:
        outcome, complete = "cancelled", False
        raise
    finally:
        # shield: a second cancel must not lose the bill or the partial answer
        await asyncio.shield(
            _close(pool, task, model, reason, answer.text, outcome, usage, prompt_tokens, started, first)
        )
    return {"outcome": outcome, "model": model.id, "complete": complete}


async def _close(pool, task, model, reason, text, outcome, usage, prompt_tokens, started, first) -> None:
    """Save the call, its cost and the answer in one transaction."""
    if usage:
        cost = model.cost(usage)
    elif not text and outcome in ("rate_limited", "auth", "unavailable", "bad_request"):
        cost = 0  # the provider refused the call
    else:
        cost = None  # stopped early: the provider never sent the bill, so the reservation counts as spent
    # An interrupted answer is estimated from its text instead, plus the full prompt.
    if cost is None and outcome == "cancelled":
        usage = Usage(cache_write_tokens=prompt_tokens, output_tokens=_tokens(text))
        cost = model.cost(usage)
    async with pool.connection() as conn, conn.transaction():
        await budget.settle(conn, task.id, cost, task.attempt)
        await conn.execute(
            "INSERT INTO model_calls (task_id, correlation_id, provider, model, purpose, route_reason, input_tokens,"
            " cached_tokens, output_tokens, cost_microusd, price_version, first_token_ms, total_ms, outcome)"
            " VALUES (%s, %s, %s, %s, 'chat', %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                task.id,
                task.correlation_id,
                model.provider,
                model.id,
                reason,
                usage and usage.input_tokens + usage.cache_write_tokens + usage.cached_tokens,
                usage and usage.cached_tokens,
                usage and usage.output_tokens,
                cost,
                PRICE_VERSION,
                first and int((first - started) * 1000),
                int((time.monotonic() - started) * 1000),
                outcome,
            ),
        )
        if text:
            # Only the current attempt may write the answer.
            await conn.execute(
                "INSERT INTO messages (conversation_id, role, content, complete, task_id)"
                " SELECT conversation_id, 'assistant', %s, %s, id FROM tasks WHERE id = %s AND attempt = %s"
                " ON CONFLICT (task_id) DO UPDATE SET content = excluded.content, complete = excluded.complete",
                (Jsonb({"text": text, "model": model.label}), outcome in ("ok", "refused"), task.id, task.attempt),
            )
