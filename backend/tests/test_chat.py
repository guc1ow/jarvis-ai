import asyncio
import json
import uuid

import pytest
from psycopg_pool import AsyncConnectionPool
from test_session import log_in

from jarvis import worker
from jarvis.core.model_router import router
from jarvis.core.model_router.catalog import MODELS
from jarvis.core.orchestrator import chat, research
from jarvis.core.task_manager import queue
from jarvis.providers.base import Done, ProviderError, TextDelta, Usage
from jarvis.providers.perplexity import COST_MICROUSD, EXCERPT_CHARS


class Fake:
    """A provider that follows a script: text to send, an error to raise, or a pause in seconds."""

    def __init__(self, *script, usage=Usage(1000, 0, 0, 100), outcome="ok"):  # noqa: B008
        self.script, self.usage, self.outcome, self.requests = script, usage, outcome, []

    async def stream(self, request):
        self.requests.append(request)
        for step in self.script:
            if isinstance(step, str):
                yield TextDelta(step)
            elif isinstance(step, Exception):
                raise step
            else:
                await asyncio.sleep(step)
        yield Done(self.usage, self.outcome)

    async def models(self):
        return ["m"]


@pytest.fixture
def api(client):
    client.headers["x-csrf-token"] = log_in(client).json()["csrf_token"]
    return client


@pytest.fixture
def conversation(api):
    return api.post("/api/v1/conversations").json()["id"]


def send(api, conversation, text="cześć", model=None, key=None, research=False):
    return api.post(
        f"/api/v1/conversations/{conversation}/messages",
        json={"text": text, "model": model, "research": research},
        headers={"idempotency-key": key or str(uuid.uuid4())},
    )


def work(dsn, providers, while_running=None, searcher=None):
    async def _run():
        async with AsyncConnectionPool(dsn, min_size=1, max_size=9, open=False) as pool:
            await worker.check_providers(pool, providers, searcher)
            jobs = [worker.run_one(pool, {"main": chat.make_handler(pool, providers, searcher)})]
            if while_running:
                jobs.append(asyncio.to_thread(while_running))
            await asyncio.gather(*jobs)

    asyncio.run(_run())


def messages(api, conversation):
    return api.get(f"/api/v1/conversations/{conversation}/messages").json()["items"]


def task(api, sent):
    return api.get(f"/api/v1/tasks/{sent.json()['task_id']}").json()


def events(api, sent, after=0):
    r = api.get(sent.json()["events_url"], headers={"last-event-id": str(after)})
    blocks = [dict(line.split(": ", 1) for line in b.splitlines()) for b in r.text.strip().split("\n\n")]
    return [(int(b["id"]), b["event"], json.loads(b["data"])) for b in blocks]


def money(db):
    return db.execute("SELECT reserved_microusd, spent_microusd FROM daily_budgets").fetchone()


def test_answer_is_stored_with_model_reason_and_cost(api, conversation, app_dsn, db):
    fake = Fake("Hej", "!")
    sent = send(api, conversation)
    assert sent.status_code == 202
    work(app_dsn, {"anthropic": fake})
    question, answer = messages(api, conversation)
    assert (question["text"], answer["text"], answer["complete"]) == ("cześć", "Hej!", True)
    assert (answer["model"], answer["route_reason"]) == ("Claude Haiku 5.5", "cheap:short_chat")
    # 1000 input tokens at $0.10 and 100 output tokens at $0.50 per million
    assert answer["cost_microusd"] == 150
    assert money(db) == (0, 150)
    assert api.get("/api/v1/usage").json() == {"spent_microusd": 150, "daily_limit_microusd": 2_000_000}
    assert events(api, sent)[-1][2] == {"status": "succeeded", "error": None}


def test_next_message_carries_the_history(api, conversation, app_dsn):
    fake = Fake("Hej")
    for text in ("pierwsza", "druga"):
        send(api, conversation, text)
        work(app_dsn, {"anthropic": fake})
    assert [(m.role, m.text) for m in fake.requests[1].messages] == [
        ("user", "pierwsza"),
        ("assistant", "Hej"),
        ("user", "druga"),
    ]


def test_same_key_creates_one_task(api, conversation, db):
    a, b = send(api, conversation, key="same-key-1"), send(api, conversation, key="same-key-1")
    assert a.json() == b.json()
    assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
    assert send(api, conversation, "inna", key="same-key-1").json()["error"]["code"] == "idempotency_mismatch"


def test_one_answer_at_a_time(api, conversation):
    send(api, conversation)
    assert send(api, conversation).status_code == 409
    assert api.delete(f"/api/v1/conversations/{conversation}").status_code == 409


def test_fallback_before_the_first_word(api, conversation, app_dsn, db):
    broken, good = Fake(ProviderError("rate_limited")), Fake("ok")
    send(api, conversation)
    work(app_dsn, {"anthropic": broken, "openai": good})
    answer = messages(api, conversation)[1]
    assert (answer["model"], answer["route_reason"]) == ("GPT-6 Luna", "fallback:rate_limited")
    assert money(db) == (0, 150)  # the refused call costs nothing


def test_no_switch_after_the_first_word(api, conversation, app_dsn, db):
    broken, other = Fake("Zaczynam", ProviderError("unavailable")), Fake("ok")
    sent = send(api, conversation)
    work(app_dsn, {"anthropic": broken, "openai": other})
    assert task(api, sent)["error"] == "provider_interrupted"
    assert messages(api, conversation)[1]["text"] == "Zaczynam"
    assert messages(api, conversation)[1]["complete"] is False
    assert not other.requests
    # The bill is unknown, so the full reservation is counted and the cost is shown as unknown.
    assert money(db)[0] == 0 and money(db)[1] > 0
    assert messages(api, conversation)[1]["cost_microusd"] is None


def test_chosen_model_is_never_swapped(api, conversation, app_dsn):
    broken, other = Fake(ProviderError("unavailable")), Fake("ok")
    sent = send(api, conversation, model="claude-opus-5-6")
    work(app_dsn, {"anthropic": broken, "openai": other})
    assert task(api, sent)["error"] == "provider_unavailable"
    assert broken.requests[0].model == "claude-opus-5-6" and not other.requests


def test_daily_limit_stops_the_call(api, conversation, app_dsn, db):
    api.put("/api/v1/settings", json={"daily_limit_microusd": 100})
    fake = Fake("ok")
    sent = send(api, conversation)
    work(app_dsn, {"anthropic": fake})
    assert task(api, sent)["error"] == "budget_exceeded_daily"
    assert not fake.requests and money(db) is None  # nothing reserved, nothing spent


def test_cancel_keeps_the_partial_answer(api, conversation, app_dsn, db):
    fake = Fake("Pierwsze słowa", 30)
    sent = send(api, conversation)

    def stop():
        url = sent.json()["events_url"].removesuffix("/events")
        for _ in range(100):
            if db.execute("SELECT 1 FROM task_events WHERE type = 'text.delta'").fetchone():
                break
        assert api.post(f"{url}/cancel").json() == {"status": "cancelling"}

    work(app_dsn, {"anthropic": fake}, stop)
    assert task(api, sent)["status"] == "cancelled"
    answer = messages(api, conversation)[1]
    assert (answer["text"], answer["complete"]) == ("Pierwsze słowa", False)
    assert money(db)[0] == 0 and answer["cost_microusd"] > 0


def test_cancel_while_queued(api, conversation, app_dsn):
    sent = send(api, conversation)
    url = sent.json()["events_url"].removesuffix("/events") + "/cancel"
    assert api.post(url).json() == api.post(url).json() == {"status": "cancelled"}
    assert [e[2]["status"] for e in events(api, sent)] == ["cancelled"]


def test_stream_resumes_without_loss_or_repeats(api, conversation, app_dsn, db, monkeypatch):
    monkeypatch.setattr(chat, "FLUSH_SECONDS", 0)
    sent = send(api, conversation)
    seen = []

    def read():
        # Drop the connection after every event and continue from its id.
        last = 0
        while True:
            with api.stream("GET", sent.json()["events_url"], headers={"last-event-id": str(last)}) as r:
                lines = r.iter_lines()
                last = int(next(lines).removeprefix("id: "))
                kind = next(lines).removeprefix("event: ")
                data = json.loads(next(lines).removeprefix("data: "))
            seen.append((kind, data))
            if data.get("status") == "succeeded":
                return

    # The final pause gives the slow reader time to catch up before the pieces are cleaned up.
    work(app_dsn, {"anthropic": Fake("a", 0.2, "b", 0.2, "c", 2.5)}, read)
    assert [d["text"] for k, d in seen if k == "text.delta"] == ["a", "b", "c"]
    assert db.execute("SELECT count(*) FROM task_events WHERE type = 'text.delta'").fetchone()[0] == 0


def test_crash_counts_the_reservation_and_retries_with_one_answer(api, conversation, app_dsn, db):
    sent = send(api, conversation)

    async def crash():
        async with AsyncConnectionPool(app_dsn, min_size=1, open=False) as pool, pool.connection() as conn:
            t = await queue.claim(conn)
            await chat.budget.reserve(conn, t.id, t.user_id, 777)
            await conn.execute("UPDATE tasks SET lease_until = now() - interval '1 s'")
            await queue.reap(conn)

    asyncio.run(crash())
    assert money(db) == (0, 777)
    work(app_dsn, {"anthropic": Fake("druga próba")})
    assert task(api, sent)["status"] == "succeeded"
    assert [m["text"] for m in messages(api, conversation)] == ["cześć", "druga próba"]


def test_refusal_without_text_is_reported(api, conversation, app_dsn):
    sent = send(api, conversation)
    work(app_dsn, {"anthropic": Fake(outcome="refused")})
    assert task(api, sent)["error"] == "refused"


def test_no_provider(api, conversation, app_dsn):
    sent = send(api, conversation)
    work(app_dsn, {})
    assert task(api, sent)["error"] == "no_model"


def test_other_users_get_404(api, conversation, db):
    sent = send(api, conversation)
    db.execute("UPDATE users SET login = 'first'")
    db.execute(
        "INSERT INTO users (login, password_hash, role) SELECT 'owner', password_hash, 'member' FROM users LIMIT 1"
    )
    api.headers["x-csrf-token"] = log_in(api).json()["csrf_token"]
    task_url = f"/api/v1/tasks/{sent.json()['task_id']}"
    assert api.get("/api/v1/conversations").json()["items"] == []
    assert api.get(f"/api/v1/conversations/{conversation}/messages").status_code == 404
    assert api.delete(f"/api/v1/conversations/{conversation}").status_code == 404
    assert api.get(task_url).status_code == api.get(f"{task_url}/events").status_code == 404
    assert api.post(f"{task_url}/cancel").status_code == 404


def test_delete_removes_the_messages(api, conversation, app_dsn, db):
    send(api, conversation)
    work(app_dsn, {"anthropic": Fake("ok")})
    assert api.delete(f"/api/v1/conversations/{conversation}").status_code == 204
    assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    assert "cześć" not in str(db.execute("SELECT input, result FROM tasks").fetchall())


def test_conversation_paging(api):
    ids = [api.post("/api/v1/conversations").json()["id"] for _ in range(3)]
    first = api.get("/api/v1/conversations?limit=2").json()
    second = api.get(f"/api/v1/conversations?limit=2&cursor={first['next_cursor']}").json()
    assert [c["id"] for c in first["items"] + second["items"]] == ids[::-1]
    assert second["next_cursor"] is None


@pytest.mark.parametrize(
    ("text", "tier"),
    [
        ("hej, co tam?", "cheap"),
        ("Jaka jest stolica Francji?", "cheap"),
        ("Porównaj Postgresa i MySQL", "strong"),
        ("napisz skrypt do backupu", "strong"),
        ("x " * 300, "strong"),
    ],
)
def test_router_tier(text, tier):
    model, reason = router.choose(text, None, {"anthropic", "openai", "local"})[0]
    assert model.tier == tier and reason.startswith(tier)


def test_router_never_picks_max_or_local_alone():
    assert {m.tier for m, _ in router.choose("hej", None, {"anthropic", "openai", "local"})} == {"cheap", "strong"}


def test_largest_chat_fits_the_task_budget():
    from jarvis.api.chat import TASK_BUDGET

    prompt = chat._tokens("x" * (chat.HISTORY_CHARS + len(chat.SYSTEM))) + 200
    # A research prompt also carries the sources, with room for titles and links.
    prompt += chat._tokens("x" * research.LIMIT * (EXCERPT_CHARS + 1000))
    for m in MODELS.values():
        cost = m.cost(Usage(cache_write_tokens=prompt, output_tokens=chat.MAX_OUTPUT[m.tier]))
        assert cost + COST_MICROUSD + 10_000 <= TASK_BUDGET, m.id  # 10 000: writing the queries
