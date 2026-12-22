import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool
from test_chat import Fake, events, messages, money, send, task

from jarvis import worker
from jarvis.bridges import hermes as bridge

STEPS = [
    {"event": "message.delta", "delta": "\n\nNajpierw poszukam."},
    {"event": "tool.started", "tool": "web_search", "preview": "cena kawy"},
    {"event": "tool.completed", "tool": "web_search"},
    {"event": "message.delta", "delta": "\n\n12 zł"},
]
DONE = {
    "status": "completed",
    "session_id": "s1",
    "output": "12 zł (https://a.example/1)",
    "usage": {
        "input_tokens": 30_000,
        "cache_read_tokens": 20_000,
        "cache_write_tokens": 0,
        "output_tokens": 1000,
        "total_tokens": 31_000,
    },
}
FOUND = [
    {"role": "user", "content": "https://c.example/asked"},
    {
        "role": "tool",
        "tool_name": "web_search",
        "content": '<untrusted_tool_result source="web_search">\n{"success": true, "data": {"web": [{"title": "Kawa",'
        ' "url": "https://a.example/1", "description": "12 z\u0142"}]}}\n</untrusted_tool_result>',
    },
]
OPENED = {
    "role": "tool",
    "tool_name": "web_extract",
    "content": '{"results": [{"url": "https://a.example/1", "title": "Kawa", "content": "12", "error": null}]}',
}


class FakeHermes:
    """The part of the Hermes run API that Core uses, as recorded from version 1.0.8."""

    def __init__(self, steps=STEPS, result=DONE, hang=False, refuse=None, found=(*FOUND, OPENED)):
        self.found = found
        self.steps, self.result, self.hang, self.refuse = steps, result, hang, refuse
        self.runs, self.bodies, self.stopped = {}, [], []

    def client(self):
        return bridge.Hermes("http://hermes", "key", transport=httpx.MockTransport(self.answer))

    async def answer(self, request):
        path = request.url.path
        assert request.headers["authorization"] == "Bearer key"
        if path == "/api/model/options":
            slugs = {"anthropic": True, "openai-api": False, "lmstudio": True}
            return httpx.Response(200, json={"providers": [{"slug": s, "authenticated": a} for s, a in slugs.items()]})
        if path == "/v1/runs":
            if self.refuse:
                return httpx.Response(self.refuse)
            self.bodies.append(json.loads(request.content))
            run = self.runs.setdefault(request.headers["idempotency-key"], f"run_{len(self.runs)}")
            return httpx.Response(202, json={"run_id": run, "status": "started"})
        if path.endswith("/events"):
            return httpx.Response(200, content=self.stream())
        if path == "/api/sessions/s1/messages":
            return httpx.Response(200, json={"data": self.found})
        if path.endswith("/stop"):
            self.stopped.append(path.split("/")[3])
            return httpx.Response(200, json={"status": "stopping"})
        return httpx.Response(200, json=self.result) if self.result else httpx.Response(404)

    async def stream(self):
        yield b": open\n\n"
        for step in self.steps:
            yield f"id: 1\ndata: {json.dumps(step)}\n\n".encode()
        if self.hang:
            await asyncio.sleep(60)


def ask(api, conversation, text="ile kosztuje kawa?", model=None):
    return api.post(
        f"/api/v1/conversations/{conversation}/messages",
        json={"text": text, "model": model, "agent": "hermes"},
        headers={"idempotency-key": f"key-{text}-{model}".replace(" ", "")},
    )


def work(dsn, fake, providers=None, during=None):
    """Runs one task. `during` runs once the first text is out."""
    providers = {"anthropic": Fake("x")} if providers is None else providers

    async def _run():
        async with AsyncConnectionPool(dsn, min_size=1, max_size=9, open=False) as pool:
            client = fake and fake.client()
            await worker.check_providers(pool, providers, None, client)
            job = asyncio.create_task(worker.run_one(pool, {"hermes": bridge.make_handler(pool, client, providers)}))
            if during:
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    async with pool.connection() as conn:
                        if await (await conn.execute("SELECT 1 FROM task_events WHERE type = 'text.delta'")).fetchone():
                            break
                await during(pool, job)
            await asyncio.gather(job, return_exceptions=True)

    asyncio.run(_run())


def test_result_is_saved_with_origin_and_cost(api, conversation, app_dsn, db):
    fake = FakeHermes()
    send(api, conversation, "sekret z rozmowy")
    db.execute("UPDATE tasks SET status = 'cancelled'")
    sent = ask(api, conversation)
    work(app_dsn, fake)
    assert task(api, sent)["status"] == "succeeded"
    answer = messages(api, conversation)[-1]
    assert (answer["text"], answer["complete"]) == ("12 zł (https://a.example/1)", True)
    assert (answer["model"], answer["route_reason"]) == ("Hermes · Claude Sonnet 5.6", "strong:research")
    # 10,000 input tokens at $2, 20,000 cached at $0.10 and 1,000 output at $10 per million
    assert answer["cost_microusd"] == 32_000 and money(db) == (0, 32_000)
    assert db.execute("SELECT external_ref FROM tasks WHERE agent = 'hermes'").fetchone()[0] == "run_0"

    body = fake.bodies[0]
    assert (body["provider"], body["model"], body["input"]) == ("anthropic", "claude-sonnet-5-6", "ile kosztuje kawa?")
    assert "sekret" not in json.dumps(body)
    found = [(kind, data) for _, kind, data in events(api, sent)]
    assert ("search.started", {"queries": ["cena kawy"]}) in found
    assert [kind for kind, _ in found].count("text.reset") == 2  # the remark before the search is dropped
    assert api.get("/api/v1/models").json()["hermes"] == "ok"
    assert not fake.stopped


def test_local_model_is_free_and_does_not_reason(api, conversation, app_dsn, db):
    class Local(Fake):
        async def loaded(self):
            return "qwen"

    fake = FakeHermes()
    sent = ask(api, conversation, model="local")
    work(app_dsn, fake, {"local": Local("x")})
    assert task(api, sent)["status"] == "succeeded" and money(db) == (0, 0)
    assert (fake.bodies[0]["provider"], fake.bodies[0]["model"]) == ("lmstudio", "qwen")
    assert fake.bodies[0]["model_options"] == {"reasoning_effort": "none"}


@pytest.mark.parametrize(
    ("fake", "code", "cost", "stops"),
    [
        (None, "hermes_off", 0, 0),
        (FakeHermes(refuse=429), "hermes_busy", 0, 0),
        (FakeHermes(refuse=401), "hermes_unavailable", 0, 0),
        (FakeHermes(steps=[], result={"status": "failed", "output": "x", "usage": {}}), "hermes_failed", 0, 1),
        (FakeHermes(steps=[], found=FOUND[:1]), "hermes_no_search", 32_000, 1),
        (FakeHermes(result=None), "hermes_lost", bridge.RESERVE, 1),
        (FakeHermes(steps=[{"event": "approval.request"}], hang=True), "hermes_asked", bridge.RESERVE, 1),
        (
            FakeHermes(steps=[{"event": "tool.started", "tool": "terminal"}], hang=True),
            "hermes_tool",
            bridge.RESERVE,
            1,
        ),
    ],
)
def test_failures_are_named_and_stop_the_run(api, conversation, app_dsn, db, fake, code, cost, stops):
    sent = ask(api, conversation)
    work(app_dsn, fake)
    assert (task(api, sent)["status"], task(api, sent)["error"]) == ("failed", code)
    assert (money(db) or (0, 0)) == (0, cost)
    assert not fake or len(fake.stopped) == stops
    assert len(messages(api, conversation)) == 1


def test_only_pages_that_the_tools_returned_stay_as_links():
    opened = {
        "results": [
            {"url": "https://a.example/ok", "title": "A", "content": "x\nhttps://a.example/deep\ny", "error": None},
            {"url": "https://b.example/made-up", "title": "", "content": "", "error": "HTTP 404 from origin"},
        ]
    }
    failed = {"success": False, "error": "no results for https://d.example"}
    rows = [{"role": "tool", "content": json.dumps(o)} for o in (opened, failed)]
    seen = bridge.seen_pages([*FOUND, *rows, {"role": "assistant", "content": "https://e.example"}])
    assert seen == {"a.example/1", "a.example/ok", "a.example/deep"}
    kept = "[A](https://www.a.example/ok/) i https://a.example/deep. `curl https://x.example`"
    assert bridge.check_links(kept, seen) == kept
    made_up = "40 zł ([VPS](https://b.example/made-up)), https://d.example/a_(b)."
    assert bridge.check_links(made_up, seen) == "40 zł (VPS [link spoza wyników]), [link spoza wyników]."
    # A result that Hermes has cut is not valid JSON any more.
    cut = {"role": "tool", "content": json.dumps(opened)[:-20]}
    assert bridge.seen_pages([cut]) == {"a.example/ok", "a.example/deep"}


def test_an_answer_from_snippets_only_says_so(api, conversation, app_dsn):
    ask(api, conversation)
    work(app_dsn, FakeHermes(found=FOUND))
    assert messages(api, conversation)[-1]["text"] == "12 zł (https://a.example/1)" + bridge.ONLY_SNIPPETS


def test_a_model_without_a_key_in_hermes_is_not_swapped(api, conversation, app_dsn):
    fake = FakeHermes()
    sent = ask(api, conversation, model="gpt-6.2-sol")
    work(app_dsn, fake, {"openai": Fake("x"), "anthropic": Fake("x")})
    assert task(api, sent)["error"] == "hermes_no_model" and not fake.bodies


def test_cancel_stops_the_run_and_keeps_the_text(api, conversation, app_dsn, db):
    fake = FakeHermes(hang=True)
    sent = ask(api, conversation)

    async def cancel(pool, job):
        await asyncio.to_thread(api.post, f"/api/v1/tasks/{sent.json()['task_id']}/cancel")

    work(app_dsn, fake, during=cancel)
    assert task(api, sent)["status"] == "cancelled" and fake.stopped == ["run_0"]
    answer = messages(api, conversation)[-1]
    assert (answer["text"], answer["complete"]) == ("12 zł", False)
    # Two steps priced as cache writes at $2.50 per million, and three tokens of text at $10.
    assert money(db) == (0, 2 * bridge.STEP_TOKENS * 2.5 + 30)


def test_timeout_stops_the_run(api, conversation, app_dsn, db):
    fake = FakeHermes(hang=True)
    sent = ask(api, conversation)
    db.execute("UPDATE tasks SET deadline_at = now() + interval '1 second'")
    work(app_dsn, fake)
    assert task(api, sent)["status"] == "timed_out" and fake.stopped == ["run_0"]


def test_a_restarted_worker_gets_the_same_run_back(api, conversation, app_dsn, db):
    fake = FakeHermes(hang=True)
    sent = ask(api, conversation)

    async def shut_down(pool, job):
        job.cancel()

    work(app_dsn, fake, during=shut_down)
    assert task(api, sent)["status"] == "running" and not fake.stopped and money(db) == (0, 0)
    db.execute("UPDATE tasks SET status = 'queued'")  # what the housekeeping does when the lease has expired
    fake.hang = False
    work(app_dsn, fake)
    assert task(api, sent)["status"] == "succeeded"
    assert len(fake.runs) == 1 and money(db) == (0, 32_000)


def test_worker_reports_the_state(app_dsn, db):
    for fake, providers, state in [
        (None, {}, "off"),
        (FakeHermes(), {}, "ok"),
        (SimpleNamespace(client=lambda: bridge.Hermes("http://127.0.0.1:9", "key")), {}, "unavailable"),
    ]:
        work(app_dsn, fake, providers)
        assert db.execute("SELECT state FROM provider_status WHERE provider = 'hermes'").fetchone()[0] == state
