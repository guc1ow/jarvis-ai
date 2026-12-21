# JARVIS

A personal AI assistant with one task ledger, one approval policy, memory with sources, and a hard spending limit.
Design documents are in [docs/](docs/), starting with the [roadmap](docs/IMPLEMENTATION_ROADMAP.md).

**Status: slice 0.** You can log in and see whether the parts are running. There is no chat yet.

## Start

You need Docker (Docker Desktop on a Mac).

```bash
scripts/start.sh
```

The first run creates the secrets, builds the images and asks for a login and a password.
Then open http://localhost:3000. Use `localhost`, not `127.0.0.1`: requests from another address are refused.
Set `JARVIS_PORT` to use another port.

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
| `backend/jarvis/core` | Task queue, passwords, audit |
| `backend/jarvis/database` | Migrations. Never edit one that was applied; add a new file. |
| `backend/jarvis/worker.py` | Runs queued tasks |
| `apps/web` | Next.js app |
| `infrastructure` | Docker Compose |

## License

[MIT](LICENSE)
