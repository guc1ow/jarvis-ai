# JARVIS

A personal AI assistant with one task ledger, one approval policy, memory with sources, and a hard spending limit.
Design documents are in [docs/](docs/), starting with the [roadmap](docs/IMPLEMENTATION_ROADMAP.md).

**Status: slice 2.** You can chat with Anthropic, OpenAI and local models. JARVIS picks a cheap or a strong model, or you choose one.
Each answer shows the model, the reason and the cost, and a daily limit stops paid calls.
Turn on "Szukaj w sieci" and the answer rests on web sources that you can open next to it.
Memory, voice and agents are not built yet.

Tested with fake providers only: no call to a real model or to Perplexity has been made yet.

## Start

You need Docker (Docker Desktop on a Mac).

```bash
scripts/start.sh
```

The first run creates the secrets, builds the images and asks for a login and a password.
Then open http://localhost:3000. Use `localhost`, not `127.0.0.1`: requests from another address are refused.
Set `JARVIS_PORT` to use another port.

## Connect a model

Use at least one model. Keys stay on your computer, in `secrets/`, which git ignores.

| Provider | How |
|---|---|
| Anthropic | Paste an [API key](https://platform.claude.com/settings/keys) into `secrets/anthropic_api_key` |
| OpenAI | Paste an [API key](https://platform.openai.com/api-keys) into `secrets/openai_api_key` |
| Perplexity, for web search | Paste an [API key](https://console.perplexity.ai/project/keys) into `secrets/perplexity_api_key`. $5 per 1,000 searches, plus the model. |
| LM Studio | Load a model, start its server on port 1234, and pick "Lokalny" in the chat. Free, never chosen automatically. |

Run `scripts/start.sh` again after changing a key. An API key is billed separately from a ChatGPT or Claude subscription.
Set a spending limit at the provider too: the daily limit in JARVIS counts only the calls JARVIS makes.
Prices are in [models.toml](backend/jarvis/models.toml).

## Everyday commands

| Task | Command |
|---|---|
| Stop, keep the data | `docker compose -f infrastructure/compose.yaml stop` |
| Change the password | `docker compose -f infrastructure/compose.yaml run --rm api python -m jarvis.create_owner --reset` |
| Back up | `scripts/backup.sh` |
| Restore | `scripts/restore.sh backups/<file>` |
| Test the whole stack with separate data | `scripts/smoke.sh` |

**Copy `secrets/backup_key` to a password manager.** Without it a backup cannot be opened.
Backups run when you start them; there is no schedule yet. Restoring keeps the previous database under a new name.

## Develop

```bash
docker run -d --rm --name jarvis-test -e POSTGRES_PASSWORD=t -p 127.0.0.1:55432:5432 postgres:18-alpine
cd backend
uv sync
uv run ruff check .
TEST_DATABASE_URL=postgresql://postgres:t@127.0.0.1:55432/postgres uv run pytest

cd ../apps/web
npm ci
npm run build
```

| Folder | Content |
|---|---|
| `backend/jarvis/api` | HTTP API, login, health |
| `backend/jarvis/core` | Task queue, chat, model choice, budget, passwords, audit |
| `backend/jarvis/providers` | Anthropic, OpenAI, LM Studio and Perplexity |
| `backend/jarvis/database` | Migrations. Never edit one that was applied; add a new file. |
| `backend/jarvis/worker.py` | Runs queued tasks |
| `apps/web` | Next.js app |
| `infrastructure` | Docker Compose |

## License

[MIT](LICENSE)
