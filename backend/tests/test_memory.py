import asyncio
import os
import time
import uuid
from functools import partial

import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from test_chat import Fake, messages, send, task, work

from jarvis.core.memory import notes, sync
from jarvis.core.memory.vault import SETTLE_SECONDS, Vault, file_name
from jarvis.core.orchestrator import chat as chat_module
from jarvis.core.task_manager.queue import TaskFailed
from jarvis.providers.perplexity import SourceRecord

DRAFT = "Kawa\nTags: jedzenie, Nawyki dnia\n\nLubię kawę bez cukru."


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    return Vault(root)


def tick(dsn, vault):
    """One round of the worker's vault loop."""

    async def _run():
        async with AsyncConnectionPool(dsn, min_size=1, max_size=4, open=False) as pool:
            await sync.write_approved(pool, vault)
            await sync.sync(pool, vault)
            await sync.remove_deleted(pool, vault)

    asyncio.run(_run())


def waiting(api):
    return api.get("/api/v1/approvals").json()["items"]


def memories(api):
    return api.get("/api/v1/memories").json()["items"]


def decide(api, item, decision="approve", sha=None):
    return api.post(
        f"/api/v1/approvals/{item['id']}/decision",
        json={"decision": decision, "payload_sha256": sha or item["payload_sha256"]},
    )


def files(vault):
    return sorted(p.relative_to(vault.root).as_posix() for p in vault.root.rglob("*.md"))


def edit(path, text):
    path.write_text(text)
    past = time.time() - SETTLE_SECONDS - 1
    os.utime(path, (past, past))


class Draft(Fake):
    """Answers a chat, and writes a note when it is asked for one."""

    def __init__(self, draft=DRAFT, answer="Jasne."):
        super().__init__(answer)
        self.draft = draft

    async def stream(self, request):
        self.script = (self.draft,) if request.system == notes.DRAFT_SYSTEM else ("Jasne.",)
        async for event in super().stream(request):
            yield event


@pytest.fixture
def propose(api, app_dsn):
    """Chat once in a new conversation and ask for a note. Returns what waits for a decision."""

    def _propose(draft=DRAFT, project=None):
        chat = api.post("/api/v1/conversations", json={"project_id": project}).json()["id"]
        send(api, chat, "Zapamiętaj, że lubię kawę bez cukru")
        work(app_dsn, {"anthropic": Draft(draft)})
        return waiting(api)[-1]

    return _propose


@pytest.fixture
def remember(api, app_dsn, vault, propose):
    """The whole way to an approved note."""

    def _remember(draft=DRAFT, project=None):
        assert decide(api, propose(draft, project)).status_code == 200
        tick(app_dsn, vault)
        return memories(api)[0]

    return _remember


def ask(api, dsn, text, project=None):
    """Ask in a new conversation. Returns the prompt the model got and the saved answer."""
    chat, fake = api.post("/api/v1/conversations", json={"project_id": project}).json()["id"], Fake("ok")
    send(api, chat, text)
    work(dsn, {"anthropic": fake})
    return fake.requests[0].messages[-1].text, messages(api, chat)[-1]


def test_nothing_is_written_before_the_approval(api, app_dsn, vault, propose):
    item = propose()
    tick(app_dsn, vault)
    assert files(vault) == [] and memories(api) == []
    assert (item["title"], item["body"], item["tags"]) == ("Kawa", "Lubię kawę bez cukru.", ["jedzenie", "nawyki-dnia"])
    assert item["folder"] == "02-Knowledge"

    assert decide(api, item).json() == {"status": "approved"}
    tick(app_dsn, vault)
    assert files(vault) == ["02-Knowledge/Kawa.md"]
    text = (vault.root / "02-Knowledge/Kawa.md").read_text()
    assert text.endswith('tags: ["jedzenie", "nawyki-dnia"]\n---\n\n# Kawa\n\nLubię kawę bez cukru.\n')
    assert memories(api)[0]["vault_path"] == "02-Knowledge/Kawa.md" and waiting(api) == []
    tick(app_dsn, vault)
    assert len(files(vault)) == len(memories(api)) == 1 and memories(api)[0]["version"] == 1


def test_only_the_shown_content_can_be_approved(api, propose):
    item = propose()
    assert decide(api, item, sha="0" * 64).json()["error"]["code"] == "approval_changed"
    assert decide(api, item).status_code == 200
    assert decide(api, item).status_code == 409


def test_payload_changed_after_the_approval_is_not_written(api, app_dsn, vault, propose, db):
    decide(api, propose())
    db.execute("UPDATE approvals SET payload = payload || %s", (Jsonb({"body": "coś innego"}),))
    tick(app_dsn, vault)
    assert files(vault) == [] and memories(api) == []
    assert db.execute("SELECT status FROM approvals").fetchone()[0] == "failed"


def test_rejected_and_expired_notes_are_not_written(api, app_dsn, vault, propose, db):
    assert decide(api, propose(), "reject").json() == {"status": "rejected"}
    late = propose()
    db.execute("UPDATE approvals SET expires_at = now() WHERE id = %s", (late["id"],))
    assert decide(api, late).json()["error"]["code"] == "approval_expired"
    tick(app_dsn, vault)
    assert files(vault) == [] and waiting(api) == []


def test_button_drafts_a_note_with_the_model_of_the_answer(api, conversation, app_dsn):
    send(api, conversation, "co wiesz o kawie?", model="claude-opus-5-6")
    fake = Draft()
    work(app_dsn, {"anthropic": fake})
    assert waiting(api) == []
    question, answer = messages(api, conversation)
    assert api.post(f"/api/v1/messages/{question['id']}/remember").status_code == 404
    sent = api.post(f"/api/v1/messages/{answer['id']}/remember")
    assert api.post(f"/api/v1/messages/{answer['id']}/remember").status_code == 409
    work(app_dsn, {"anthropic": fake})
    assert task(api, sent)["status"] == "succeeded"
    assert fake.requests[-1].model == "claude-opus-5-6"
    assert waiting(api)[0]["conversation_id"] == conversation
    assert len(messages(api, conversation)) == 2  # the draft is not a chat message


def test_draft_without_a_note(api, conversation, app_dsn):
    sent = send(api, conversation, "zapamiętaj to")
    work(app_dsn, {"anthropic": Draft("NONE")})
    assert task(api, sent)["error"] == "nothing_to_remember"
    assert messages(api, conversation)[-1]["text"] == chat_module.CONFIRM and waiting(api) == []


@pytest.mark.parametrize(
    "secret",
    ["Hasło do banku: kot123", "PIN to 1234", "sk-ant-api03-abcdefghijklmnop", "karta 4111 1111 1111 1111"],
)
def test_secrets_are_refused(secret):
    with pytest.raises(TaskFailed, match="secret_in_note"):
        notes.parse_draft(f"Tytuł\n\n{secret}")


def test_plain_request_is_confirmed_without_a_model(api, conversation, app_dsn):
    fake = Draft()
    send(api, conversation, "Zapamiętaj, że lubię kawę bez cukru")
    work(app_dsn, {"anthropic": fake})
    assert [r.system for r in fake.requests] == [notes.DRAFT_SYSTEM]
    assert messages(api, conversation)[-1]["text"] == chat_module.CONFIRM and len(waiting(api)) == 1

    fake = Draft()
    send(api, conversation, "Zapamiętaj, że lubię kawę. Ile kofeiny ma espresso?")
    work(app_dsn, {"anthropic": fake})
    assert [r.system for r in fake.requests] == [chat_module.SYSTEM, notes.DRAFT_SYSTEM]


def test_tags_without_their_label():
    draft = "Termin egzaminu\n{}\n\nEgzamin jest 14 marca."
    assert notes.parse_draft(draft.format("Chemia, Egzamin, Nauka")) == (
        "Termin egzaminu",
        ["chemia", "egzamin", "nauka"],
        "Egzamin jest 14 marca.",
    )
    assert notes.parse_draft(draft.format("Uczę się, bo lubię."))[1] == []


def test_source_numbers_without_sources_are_removed(propose):
    assert propose("Egzamin\nTags: chemia\n\nEgzamin 14 marca [1].")["body"] == "Egzamin 14 marca."


def test_draft_is_cleaned():
    title, tags, body = notes.parse_draft(
        "# Tytuł\nTagi: A B, 2026, a b\n\nLata 2021 2022 2023 2024.\n![x](https://evil.example/?q=1)\n"
        "<img src=x>\n```dataviewjs\nx\n```"
    )
    assert (title, tags) == ("Tytuł", ["a-b"])
    assert "\n[x](https" in body and "<img" not in body and "```text dataviewjs" in body


def test_user_edit_wins_and_the_old_text_is_kept(api, app_dsn, vault, remember, db):
    note = remember()
    path = vault.root / note["vault_path"]
    mine = path.read_text().replace("bez cukru", "z mlekiem")
    edit(path, mine)
    tick(app_dsn, vault)
    after = memories(api)[0]
    assert (after["body"], after["origin"], after["version"]) == ("Lubię kawę z mlekiem.", "vault_edit", 2)
    assert db.execute("SELECT version, body FROM memory_revisions").fetchall() == [(1, "Lubię kawę bez cukru.")]
    # A new note with the same title gets its own file.
    remember()
    assert files(vault) == ["02-Knowledge/Kawa (2).md", "02-Knowledge/Kawa.md"]
    assert path.read_text() == mine


def test_unfinished_edit_waits(api, app_dsn, vault, remember):
    note = remember()
    (vault.root / note["vault_path"]).write_text("w połowie")
    tick(app_dsn, vault)
    assert memories(api)[0]["body"] == note["body"]


def test_renamed_and_missing_files(api, app_dsn, vault, remember):
    note = remember()
    old, new = vault.root / note["vault_path"], vault.root / "Moje/Napoje.md"
    new.parent.mkdir()
    old.rename(new)
    tick(app_dsn, vault)
    assert (memories(api)[0]["vault_path"], memories(api)[0]["version"]) == ("Moje/Napoje.md", 1)

    text = new.read_text()
    new.unlink()
    tick(app_dsn, vault)
    assert memories(api)[0]["missing"] is True
    assert "bez cukru" not in ask(api, app_dsn, "jaką kawę lubię?")[0]
    edit(new, text)
    tick(app_dsn, vault)
    assert memories(api)[0]["missing"] is False


def test_retry_after_a_crash_does_not_write_twice(api, app_dsn, vault, propose, monkeypatch):
    decide(api, propose())
    real, crash = sync.audit, partial(_raise, RuntimeError)
    monkeypatch.setattr(sync, "audit", crash)
    with pytest.raises(RuntimeError):
        tick(app_dsn, vault)
    assert len(files(vault)) == 1 and memories(api) == []
    monkeypatch.setattr(sync, "audit", real)
    tick(app_dsn, vault)
    assert len(files(vault)) == len(memories(api)) == 1


async def _raise(error, *_args, **_kwargs):
    raise error


def test_unavailable_vault_keeps_the_note_waiting(api, app_dsn, vault, propose):
    decide(api, propose())
    away = vault.root.rename(vault.root.with_name("away"))
    with pytest.raises(OSError):
        tick(app_dsn, vault)
    assert waiting(api)[0]["status"] == "approved"
    away.rename(vault.root)
    tick(app_dsn, vault)
    assert len(memories(api)) == 1


def test_recall_in_a_new_chat(api, app_dsn, remember):
    note = remember()
    prompt, answer = ask(api, app_dsn, "Kup mi kawy")  # another ending of the word
    assert "Lubię kawę bez cukru." in prompt and prompt.endswith("Kup mi kawy")
    assert answer["memories"] == [{"id": note["id"], "title": "Kawa"}]
    prompt, answer = ask(api, app_dsn, "Ile to jest 2+2?")
    assert prompt == "Ile to jest 2+2?" and answer["memories"] is None


def test_marks_copied_from_the_prompt_are_not_shown(api, conversation, app_dsn, monkeypatch):
    streamed, emit = [], chat_module.emit

    async def _emit(pool, task_id, kind, data):
        if kind == "text.delta":
            streamed.append(data["text"])
        await emit(pool, task_id, kind, data)

    monkeypatch.setattr(chat_module, "emit", _emit)
    mark = "0123456789abcdef"
    parts = ("Tak, a <", " b. <no", f"tes-{mark}", ">Kawa", f"</notes-{mark}> i <b", "r>")
    send(api, conversation, "Czy a < b?")
    work(app_dsn, {"anthropic": Fake(*(step for part in parts for step in (part, 0.11)))})  # each part goes out alone
    assert len(streamed) > 2 and "".join(streamed) == "Tak, a < b. Kawa i <br>"
    assert messages(api, conversation)[-1]["text"] == "Tak, a < b. Kawa i <br>"


def test_projects_do_not_see_each_other(api, app_dsn, vault, remember):
    a, b = (api.post("/api/v1/projects", json={"name": n}).json()["id"] for n in ("Alfa", "Beta"))
    assert api.post("/api/v1/projects", json={"name": "Alfa"}).status_code == 409
    remember("Tajny plan\n\nPremiera projektu w marcu.", a)
    assert files(vault) == ["01-Projects/Alfa/Tajny plan.md"]
    question = "Kiedy premiera projektu?"
    assert "w marcu" in ask(api, app_dsn, question, a)[0]
    assert "w marcu" not in ask(api, app_dsn, question, b)[0]
    assert "w marcu" not in ask(api, app_dsn, question)[0]
    remember("Styl premiery\n\nPremiera zawsze po polsku.")
    assert "po polsku" in ask(api, app_dsn, question, b)[0]
    assert api.post("/api/v1/conversations", json={"project_id": str(uuid.uuid4())}).status_code == 404


def test_delete_moves_the_file_to_the_trash(api, app_dsn, vault, remember, db):
    note = remember()
    assert api.delete(f"/api/v1/memories/{note['id']}").status_code == 204
    assert memories(api) == [] and "cukru" not in ask(api, app_dsn, "jaka kawa?")[0]
    tick(app_dsn, vault)
    assert files(vault) == [".trash/Kawa.md"]
    left = "SELECT (SELECT count(*) FROM memory_items), (SELECT count(*) FROM approvals)"
    assert db.execute(left).fetchone() == (0, 0)
    assert api.delete(f"/api/v1/memories/{note['id']}").status_code == 404


def test_deleting_a_chat_drops_its_proposals(api, propose, db):
    item = propose()
    assert api.delete(f"/api/v1/conversations/{item['conversation_id']}").status_code == 204
    assert db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0


def test_research_note_lists_its_sources(api, conversation, app_dsn, vault, db):
    class Search:
        name = "perplexity"

        async def search(self, queries, limit):
            return [SourceRecord("https://a.example/", "Strona [A]", "tekst", None)]

    fake = Draft("Wynik\n\nCena to 5 zł [1].")
    send(api, conversation, "zapamiętaj cenę", research=True)
    work(app_dsn, {"anthropic": fake}, searcher=Search())
    item = waiting(api)[0]
    assert item["folder"] == "03-Research"
    assert item["body"].endswith(
        "## Źródła (niezweryfikowane)\n\n- [1] [Strona A](<https://a.example/>), data nieznana"
    )
    decide(api, item)
    tick(app_dsn, vault)
    assert api.delete(f"/api/v1/conversations/{conversation}").status_code == 204
    kept = "SELECT count(*) FROM sources"
    assert len(memories(api)) == 1 and db.execute(kept).fetchone()[0] == 1
    api.delete(f"/api/v1/memories/{memories(api)[0]['id']}")
    tick(app_dsn, vault)
    assert db.execute(kept).fetchone()[0] == 0


def test_file_names_stay_inside_the_vault(vault, tmp_path):
    assert file_name("../../etc/passwd") == "etc passwd"
    assert file_name('a/b\\c:d*?"<>|#^[e]') == "a b c d e"
    assert file_name("...") == "Notatka" and len(file_name("🙂" * 90).encode()) <= 200
    outside = tmp_path / "outside"
    outside.mkdir()
    (vault.root / "02-Knowledge").symlink_to(outside)
    for folder in ("02-Knowledge", "02-Knowledge/deeper", "../outside"):
        with pytest.raises(OSError):
            vault.create(folder, "x", "y")
    assert not list(outside.iterdir())


def test_scan_skips_hidden_linked_and_broken_files(vault, tmp_path):
    (tmp_path / "secret.md").write_text("secret")
    (vault.root / "link.md").symlink_to(tmp_path / "secret.md")
    (vault.root / ".trash").mkdir()
    (vault.root / ".trash/old.md").write_text("old")
    (vault.root / "bad.md").write_bytes(b"\xff\xfe\xff")
    (vault.root / "ok.md").write_text("tekst")
    assert [(n.path, n.title, n.body) for n in vault.scan()] == [("ok.md", "ok", "tekst")]
