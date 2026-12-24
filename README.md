# JARVIS

A personal AI assistant with one task ledger, one approval policy, memory with sources, and a hard spending limit.
Design documents are in [docs/](docs/), starting with the [roadmap](docs/IMPLEMENTATION_ROADMAP.md).

**Status: slice 5, the whole MVP.** You can chat with Anthropic, OpenAI and local models. JARVIS picks a cheap or a strong model, or you choose one.
Each answer shows the model, the reason and the cost, and a daily limit stops paid calls.
Turn on "Szukaj w sieci" and the answer rests on web sources that you can open next to it.
Press "Zapamiętaj" under an answer, or start a message with "Zapamiętaj", and JARVIS proposes a note. Once you approve it, it lands in Obsidian and JARVIS uses it in later chats.
Hold "Mów" and speak instead of typing. JARVIS reads the answer aloud, and holding the button again interrupts it.
Tick "Zleć Hermesowi" to hand a longer web research to [Hermes Agent](https://github.com/NousResearch/hermes-agent), which works in a container of its own. It is off until you turn it on.

Chat and notes were tried for real with Qwen3.5 9B in LM Studio on a Mac. Anthropic, OpenAI and Perplexity were tested with fakes only.

## Start

You need Docker (Docker Desktop on a Mac or on Windows) and about 10 GB of free disk space, 20 GB with Hermes.

```bash
scripts/start.sh
```

On Windows you also need [Git for Windows](https://git-scm.com/downloads/win). Run the scripts from PowerShell, in the folder of JARVIS:

```powershell
& "C:\Program Files\Git\bin\bash.exe" scripts/start.sh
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
| LM Studio | Load one model, start its server on port 1234, and pick "Lokalny" in the chat. JARVIS uses the first chat model that LM Studio lists, and asks it to answer without hidden reasoning, which can take minutes. Free, never chosen automatically. |

Run `scripts/start.sh` again after changing a key. An API key is billed separately from a ChatGPT or Claude subscription.
Set a spending limit at the provider too: the daily limit in JARVIS counts only the calls JARVIS makes.
Prices are in [models.toml](backend/jarvis/models.toml).

## Notes in Obsidian

JARVIS writes notes to one folder, `~/JARVIS-VAULT` unless you choose another. Open it in Obsidian with "Open folder as vault".

```bash
JARVIS_VAULT="$HOME/Documents/MyVault" scripts/start.sh   # remembered in infrastructure/.env
```

- **Nothing is written before you approve the exact text.** JARVIS only adds new files and never changes one that exists.
- **Your edits win.** Edit, rename or move a note in Obsidian, and JARVIS picks it up within about 30 seconds. The old text stays in the database.
- Only notes that you approved in JARVIS are used. It does not read your other notes into its memory.
- A chat in a project uses the notes of that project and your personal ones, never those of another project.
- Notes that match a question go to the model that answers it, so also to Anthropic or OpenAI. A note made in a chat with the local model is no exception.
- "Zapomnij" moves the file to `.trash` in the vault and deletes the text from the database. Older backups still contain it.
- `scripts/backup.sh` keeps the text of approved notes, but not the vault folder. Back up the folder yourself.

Limits: notes are found by words and their endings, not by meaning. JARVIS shows similar notes next to a new one, but does not detect contradictions.

## Voice

- Hold "Mów", or Space when it has the focus, speak for up to 60 seconds, and let go. The microphone is open only while you hold it.
- **Speech becomes text on your computer.** The speech container has no internet access, and the recording is not stored. The text is then a normal message, so it goes to the model you use.
- The answer is read by a Polish voice of your system. Voices that work over the internet are not used. On a Mac, add better ones in System Settings under Accessibility, in the spoken content settings.
- Voice cannot approve a note. That takes a click.
- The first start downloads a speech model of 490 MB. The container needs about 0.9 GB of memory; `docker compose -f infrastructure/compose.yaml stop speech` frees it, and typing still works.
- Browsers allow the microphone only on `localhost` or HTTPS, so voice does not work from a phone yet.

Names and tickers are often misheard ("Solana", "Nasdaq", "Docker" in our test with a synthetic voice). Check them before you rely on the answer.

## Hermes, for longer research

```bash
JARVIS_HERMES=1 scripts/start.sh   # remembered; JARVIS_HERMES=0 turns it off
```

The first time this downloads about 1.5 GB, which takes about 6 GB on disk. The container uses about 0.45 GB of memory and may take 2 GB.

Hermes needs a model of its own:

- **Paid:** make a separate key and paste it into `secrets/hermes_anthropic_api_key` or `secrets/hermes_openai_api_key`. **Give that key a low spending limit at the provider.** JARVIS sets $0.50 aside for each task and corrects it from the final report, but it cannot stop a call inside Hermes.
- **Local:** pick "Lokalny". In LM Studio the model needs a context of at least 64,000 tokens, which takes much more memory than the default.

What it can and cannot do:

- It has two tools: search the web and read a page. No terminal, no files, no browser.
- It sees the one message you send it, not the rest of the chat and not your notes.
- It cannot reach the vault, the database, your folders or the other keys. It does have internet access.
- **Its search is the free, keyless endpoint of [Exa](https://exa.ai/docs/reference/exa-mcp)**, which sees each query and the address of each page it opens. It has a rate limit. To use your own [SearXNG](https://docs.searxng.org) for the queries, put `HERMES_WEB_BACKEND=searxng` and `HERMES_SEARXNG_URL=...` in `infrastructure/.env`; Hermes then cannot open pages.
- What it writes, your question included, stays in the memory of the container until that restarts.
- A task ends after 10 minutes or 15 steps. "Zatrzymaj" stops it in Hermes too.
- JARVIS replaces a link with "[link spoza wyników]" when no web tool returned that page, adds a warning when Hermes opened no page, and rejects an answer when nothing was found at all. It does **not** check that the page says what Hermes claims, and small local models do get facts and prices wrong: with Qwen3.5 9B, two of three price comparisons had wrong prices. Open the link before you rely on it.

If JARVIS restarts during a task, it picks the same task up again after about a minute. If Hermes restarts, the task fails and you send it again.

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
| `backend/jarvis/core` | Task queue, chat, model choice, memory, budget, passwords, audit |
| `backend/jarvis/providers` | Anthropic, OpenAI, LM Studio and Perplexity |
| `backend/jarvis/bridges` | Hermes Agent |
| `backend/jarvis/database` | Migrations. Never edit one that was applied; add a new file. |
| `backend/jarvis/speech.py` | Speech to text, a container of its own |
| `backend/jarvis/worker.py` | Runs queued tasks and keeps the vault in step |
| `apps/web` | Next.js app |
| `infrastructure` | Docker Compose, settings of Hermes |

## License

[MIT](LICENSE). The speech model is [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) by NVIDIA, CC-BY-4.0, in the [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) version. It is downloaded, not part of this repository. So is Hermes Agent, MIT, © 2025 Nous Research.
