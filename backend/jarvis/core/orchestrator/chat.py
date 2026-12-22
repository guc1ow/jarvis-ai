"""The main agent: answers one chat message, with web sources when the user asks for them."""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from jarvis.core import budget
from jarvis.core.memory import notes
from jarvis.core.model_router import router
from jarvis.core.model_router.catalog import PRICE_VERSION, Model
from jarvis.core.orchestrator import research
from jarvis.core.task_manager.queue import Task, TaskFailed
from jarvis.providers.base import Done, Message, ModelProvider, ProviderError, Request, TextDelta, Usage
from jarvis.providers.perplexity import PerplexitySearch

log = logging.getLogger("jarvis.chat")

HISTORY_CHARS = 60_000
SHOWN = {"chat", "research"}
MAX_OUTPUT = {"cheap": 4096, "strong": 8192, "max": 8192, "local": 4096}
FLUSH_SECONDS = 0.1
# Characters per token. Low on purpose: Polish needs more tokens than English, and a reservation must not be too small.
CHARS_PER_TOKEN = 2
# The marks around notes and sources in a prompt. Small models copy them into the answer.
_MARK = re.compile(r"</?(?:notes|sources)-[0-9a-f]{16}>")
_OPEN_MARK = re.compile(r"<[/\w-]{0,30}\Z")
TRY_NEXT = {"rate_limited", "auth", "unavailable"}

SYSTEM = """You are JARVIS, a personal assistant.
Give the answer first, then only the detail that helps. Say so when you are unsure or do not know.
You have no tools in this conversation: you cannot browse the web, read files or act in other apps. \
Never claim that you did. You know other conversations only from the saved notes that come with a message. \
When the user asks you to remember something, say that a note becomes permanent once they approve it, and that \
"Zapamiętaj" under an answer prepares one; never say it is saved. \
For fresh information, suggest turning on "Szukaj w sieci". \
Point out mistakes in the user's reasoning plainly.
Always answer in the language of the user's last message."""


SPOKEN = """
The user spoke this message and will hear the answer read aloud. Use a few short, plain sentences. \
No headings, lists, tables or links, and code only when asked for it. The text may contain mishearings: \
go by the likely meaning, and ask when a name or a number matters and looks wrong."""

CONFIRM = "Przygotowuję notatkę. Zapiszę ją, gdy ją zatwierdzisz."


def _tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN + 1


async def _history(conn, conversation_id: str, upto: int) -> list[Message]:
    rows = await (
        await conn.execute(
            "SELECT role, content->>'text', complete, content ? 'research' FROM messages"
            " WHERE conversation_id = %s AND id <= %s AND role IN ('user', 'assistant') ORDER BY id DESC LIMIT 200",
            (conversation_id, upto),
        )
    ).fetchall()
    picked, size = [], 0
    for role, text, complete, cited in rows:
        if cited:
            text = research.without_citations(text)
        size += len(text)
        if picked and size > HISTORY_CHARS:
            break
        picked.append(Message(role, text if complete else f"{text}\n[This answer was cut off here.]"))
    picked.reverse()
    while picked[0].role != "user":
        picked.pop(0)
    return picked


@dataclass(frozen=True)
class Prompt:
    system: str
    messages: list[Message]
    purpose: str = "chat"  # SHOWN ones are streamed and saved as an answer, the others are internal
    sources: int = 0
    memories: tuple[notes.Note, ...] = ()


async def _healthy(conn) -> set[str]:
    rows = await (await conn.execute("SELECT provider FROM provider_status WHERE state = 'ok'")).fetchall()
    return {row[0] for row in rows}


class _Answer:
    """Collects the text and writes it to the event log in small batches."""

    def __init__(self, pool: AsyncConnectionPool, task_id: str, shown: bool):
        self.pool, self.task_id, self.shown, self.text = pool, task_id, shown, ""
        self._sent, self._last = 0, 0.0

    async def add(self, text: str) -> None:
        self.text = _MARK.sub("", self.text + text)
        if time.monotonic() - self._last >= FLUSH_SECONDS:
            await self.flush()

    async def flush(self, final: bool = False) -> None:
        # What may be the start of a mark waits until the rest of it is here.
        part = None if final else _OPEN_MARK.search(self.text)
        end = part.start() if part else len(self.text)
        if self.shown and end > self._sent:
            await emit(self.pool, self.task_id, "text.delta", {"text": self.text[self._sent : end]})
            self._sent, self._last = end, time.monotonic()


async def emit(pool: AsyncConnectionPool, task_id: str, kind: str, data: dict) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO task_events (task_id, type, data) VALUES (%s, %s, %s)", (task_id, kind, Jsonb(data))
        )


def make_handler(
    pool: AsyncConnectionPool, providers: dict[str, ModelProvider], searcher: PerplexitySearch | None = None
) -> Callable[[Task], Awaitable[dict]]:
    async def handle(task: Task) -> dict:
        if task.agent == "memory":
            await remember(task, task.input["message_id"])
            return {"outcome": "ok"}
        async with pool.connection() as conn:
            question = await (
                await conn.execute("SELECT content->>'text' FROM messages WHERE id = %s", (task.input["message_id"],))
            ).fetchone()
        wants_note = notes.REMEMBER.match(question[0])
        if wants_note and "?" not in question[0] and not task.input.get("research"):
            await confirm(task)
            await remember(task, task.input["message_id"])
            return {"outcome": "ok"}
        result = await reply(task)
        if wants_note:
            async with pool.connection() as conn:
                answer = await (await conn.execute("SELECT id FROM messages WHERE task_id = %s", (task.id,))).fetchone()
            await remember(task, answer[0])
        return result

    async def confirm(task: Task) -> None:
        """Answer a plain "remember this" without a model: small ones claim that it is saved already."""
        await emit(pool, task.id, "text.reset", {})
        await emit(pool, task.id, "text.delta", {"text": CONFIRM})
        async with pool.connection() as conn:
            await _save_answer(conn, task, {"text": CONFIRM}, True)

    async def remember(task: Task, message_id: int) -> None:
        await emit(pool, task.id, "memory.drafting", {})
        async with pool.connection() as conn:
            text = await notes.transcript(conn, task.conversation_id, message_id)
            healthy = await _healthy(conn)
        # Small models forget the language rule when it stands far from the end.
        text = (
            f"Transcript:\n\n{text}\n\nWrite the title, the tags and the note in the language of the user's messages."
        )
        prompt = Prompt(notes.DRAFT_SYSTEM, [Message("user", text)], "note_draft")
        _, draft = await ask(task, router.choose("", task.input.get("model"), healthy), prompt)
        async with pool.connection() as conn:
            await notes.propose(conn, task, message_id, draft)

    async def reply(task: Task) -> dict:
        async with pool.connection() as conn:
            messages = await _history(conn, task.conversation_id, task.input["message_id"])
            healthy = await _healthy(conn)
            project = await (
                await conn.execute("SELECT project_id FROM conversations WHERE id = %s", (task.conversation_id,))
            ).fetchone()
            # The message before gives the topic when the last one is only "and how much?"
            topic = " ".join([m.text for m in messages if m.role == "user"][-2:])
            known = await notes.recall(conn, task.user_id, project[0], topic)
        # A second attempt starts the answer again, so the client must drop what it has.
        await emit(pool, task.id, "text.reset", {})
        override = task.input.get("model")
        question = messages[-1].text
        spoken = SPOKEN if task.input.get("voice") else ""
        if not task.input.get("research"):
            messages[-1] = Message("user", notes.with_notes(question, known))
            prompt = Prompt(SYSTEM + spoken, messages, memories=tuple(known))
            result, _ = await ask(task, router.choose(question, override, healthy), prompt)
            return result

        if not searcher:
            raise TaskFailed("search_not_configured")
        found = await research.stored(pool, task)
        if not found:
            queries = await write_queries(task, router.choose("", override, healthy), messages)
            await emit(pool, task.id, "search.started", {"queries": queries})
            found = await research.search(pool, searcher, task, queries)
        await emit(pool, task.id, "search.finished", {"queries": found.queries, "sources": len(found.sources)})
        messages[-1] = Message("user", notes.with_notes(research.with_sources(question, found.sources), known))
        system = research.ANSWER_SYSTEM.format(today=research.today()) + spoken
        prompt = Prompt(system, messages, "research", len(found.sources), tuple(known))
        result, _ = await ask(task, router.choose(question, override, healthy, research=True), prompt)
        return result

    async def write_queries(task: Task, candidates: list[tuple[Model, str]], messages: list[Message]) -> list[str]:
        recent = messages[-5:]
        while recent[0].role != "user":
            recent.pop(0)
        prompt = Prompt(research.QUERY_SYSTEM.format(today=research.today()), recent, "search_query")
        try:
            _, text = await ask(task, candidates, prompt)
            if queries := research.parse_queries(text):
                return queries
        except TaskFailed as e:
            if e.code.startswith("budget_exceeded") or e.code == "no_model":
                raise
            log.warning("no search queries: %s", e.code)
        return [" ".join(messages[-1].text.split())[: research.QUERY_CHARS]]

    async def ask(task: Task, candidates: list[tuple[Model, str]], prompt: Prompt) -> tuple[dict, str]:
        """Try the models in order. Returns the result for the task and the text."""
        failed = None
        for model, reason in candidates:
            if model.provider not in providers:
                continue
            if failed:
                reason = f"fallback:{failed}"
            try:
                return await _answer(pool, providers[model.provider], task, model, reason, prompt)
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
    prompt: Prompt,
) -> tuple[dict, str]:
    shown = prompt.purpose in SHOWN
    max_output = MAX_OUTPUT[model.tier]
    prompt_tokens = _tokens(prompt.system) + sum(_tokens(m.text) for m in prompt.messages)
    # The whole prompt could be a cache write, the most expensive kind of input.
    worst_case = model.cost(Usage(cache_write_tokens=prompt_tokens, output_tokens=max_output))
    try:
        async with pool.connection() as conn:
            await budget.reserve(conn, task.id, task.user_id, worst_case)
    except budget.BudgetExceeded as e:
        raise TaskFailed(f"budget_exceeded_{e}") from e
    if shown:
        route = {"provider": model.provider, "model": model.label, "reason": reason}
        await emit(pool, task.id, "route.selected", route)

    answer = _Answer(pool, task.id, shown)
    started, first, usage, outcome = time.monotonic(), None, None, "error"
    try:
        async for event in provider.stream(Request(model.id, prompt.system, prompt.messages, max_output)):
            if isinstance(event, TextDelta):
                first = first or time.monotonic()
                await answer.add(event.text)
            elif isinstance(event, Done):
                usage, outcome = event.usage, event.outcome
        await answer.flush(final=True)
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
            _close(pool, task, model, reason, prompt, answer.text, outcome, usage, prompt_tokens, started, first)
        )
    return {"outcome": outcome, "model": model.id, "complete": complete}, answer.text


async def _close(pool, task, model, reason, prompt, text, outcome, usage, prompt_tokens, started, first) -> None:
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
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                task.id,
                task.correlation_id,
                model.provider,
                model.id,
                prompt.purpose,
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
        if text and prompt.purpose in SHOWN:
            content = {"text": text, "model": model.label}
            if prompt.memories:
                content["memories"] = [{"id": n.id, "title": n.title} for n in prompt.memories]
            if prompt.sources:
                content = {**content, "text": research.check_citations(text, prompt.sources), "research": True}
            await _save_answer(conn, task, content, outcome in ("ok", "refused"))


async def _save_answer(conn, task: Task, content: dict, complete: bool) -> None:
    # Only the current attempt may write the answer.
    await conn.execute(
        "INSERT INTO messages (conversation_id, role, content, complete, task_id)"
        " SELECT conversation_id, 'assistant', %s, %s, id FROM tasks WHERE id = %s AND attempt = %s"
        " ON CONFLICT (task_id) DO UPDATE SET content = excluded.content, complete = excluded.complete",
        (Jsonb(content), complete, task.id, task.attempt),
    )
