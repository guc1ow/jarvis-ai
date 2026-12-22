# API specification

Design, version 1. FastAPI generates the OpenAPI file from code; this page is the contract.

**Built so far (slices 0 to 5):** session, `/health/live`, `/health/ready`, conversations and their messages, `GET /tasks/{id}`, its events and cancel, `GET /sources/{id}`, `/models`, `/usage` for today, `PUT /settings` with the daily limit, projects, approvals and memories as marked below. Everything else is planned.

## Conventions

| Topic | Rule |
|---|---|
| Base path | `/api/v1` |
| Login | Session cookie: HttpOnly, SameSite=Strict, Secure outside localhost. Mobile will use a bearer token later. |
| CSRF | Every state change needs a matching `Origin` and an `X-CSRF-Token` header |
| Correlation | The server creates `X-Correlation-ID` and returns it on every response |
| Repeats | `Idempotency-Key` is required where marked. Same key and body returns the first result. Same key with another body returns 409. |
| Paging | `?limit=50&cursor=...`, response has `next_cursor` |
| Times | UTC, ISO 8601 |
| Money | Integer `*_microusd`. `null` means unknown, never zero. |

Errors use one shape:

```json
{ "error": { "code": "budget_exceeded", "message": "Daily limit of $2.00 reached.", "retryable": false, "correlation_id": "..." } }
```

| Status | Codes |
|---|---|
| 400 / 422 | `invalid_request` |
| 401 / 403 | `not_authenticated`, `forbidden` |
| 404 | `not_found`, also for objects of another user |
| 409 | `conflict`, `idempotency_mismatch`, `approval_expired`, `approval_changed`, `already_decided`, `project_exists` |
| 413 / 415 | `too_large`, `unsupported_media` |
| 429 | `rate_limited`, `budget_exceeded`, `too_many_tasks` |
| 502 / 503 | `provider_error`, `provider_unavailable` |

## MVP endpoints

### Session and health

| Method | Path | Purpose |
|---|---|---|
| POST | `/session` | Log in |
| DELETE | `/session` | Log out |
| GET | `/session` | Current user, role and CSRF token |
| GET | `/health/live` | Process is up. No login. |
| GET | `/health/ready` | Database and worker status. No login, no detail. |
| GET | `/health/providers` | State of each model, Perplexity and Hermes |

### Chat

| Method | Path | Purpose |
|---|---|---|
| GET, POST | `/projects` | List, create |
| GET, POST | `/projects` | List, create with a `name` |
| GET, POST | `/conversations` | List, create, optionally with a `project_id` |
| GET | `/conversations/{id}/messages` | The newest 200 messages with model, reason, cost, sources and the memories that were used, and `active_task_id` |
| DELETE | `/conversations/{id}` | Delete with its messages and undecided notes |
| POST | `/conversations/{id}/messages` | Send a message. `Idempotency-Key` required. |

```http
POST /api/v1/conversations/9b1c.../messages
Idempotency-Key: 5f0c...

{ "text": "Compare the three cheapest Polish STT options",
  "model": null,
  "input_mode": "text",
  "research": true,
  "agent": "main" }
```

`model: null` lets the router choose. A model name is an override. `research: true` searches the web first and answers from the sources. `agent: "hermes"` hands the message to Hermes instead; `research` is then ignored. `GET /models` says in `hermes` whether that works: `ok`, `off`, `not_configured` or `unavailable`.

```json
HTTP 202
{ "message_id": 412, "task_id": "0c7e...", "events_url": "/api/v1/tasks/0c7e.../events" }
```

### Sources

| Method | Path | Purpose |
|---|---|---|
| GET | `/sources/{id}` | One stored source with the text the answer was based on |

### Tasks

| Method | Path | Purpose |
|---|---|---|
| GET | `/tasks?status=&project_id=` | List |
| POST | `/tasks` | Start a background task with a named agent. `Idempotency-Key` required. |
| GET | `/tasks/{id}` | State, cost, result |
| GET | `/tasks/{id}/events` | SSE stream. Resumes from `Last-Event-ID`. |
| POST | `/tasks/{id}/cancel` | Ask to stop. Returns 202; the final state arrives as an event. |

Event types:

| Event | Data |
|---|---|
| `task.status` | `status`, `error`. A final status is always the last event; then read the messages again. |
| `text.reset` | The answer starts from the beginning: drop the text so far |
| `route.selected` | `provider`, `model`, `reason` |
| `text.delta` | `text` |
| `tool.started`, `tool.finished` | `tool`, `level`, `ok` |
| `search.started` | `queries`, as sent to the search provider |
| `search.finished` | `queries`, `sources` (how many) |
| `memory.drafting` | none. The model is writing a note to propose. |
| `speech.ready` | `sequence`, `url` |
| `usage.updated` | `spent_microusd`, `budget_microusd` |

`text.delta` rows are removed when the task ends, because the full text is in `messages`.

Error codes of a chat task: `budget_exceeded_daily`, `budget_exceeded_task`, `no_model`, `provider_auth`, `provider_rate_limited`, `provider_unavailable`, `provider_bad_request`, `provider_interrupted`, `search_not_configured`, `search_auth`, `search_rate_limited`, `search_unavailable`, `search_bad_request`, `search_empty`, `nothing_to_remember`, `secret_in_note`, `refused`, `empty_answer`, `timeout`, `worker_lost`, `internal`.

One conversation has one running answer. A second message gets 409 `conflict` until the first ends or is stopped.

### Approvals

| Method | Path | Purpose |
|---|---|---|
| GET | `/approvals` | Notes that wait for a decision or for the worker, with the exact text and its hash |
| POST | `/approvals/{id}/decision` | `{ "decision": "approve", "payload_sha256": "..." }`, or `reject` |

The client must send back the hash it displayed. A different hash returns 409. Only a user session may call this. A proposal expires after 24 hours.

### Memory

| Method | Path | Purpose |
|---|---|---|
| POST | `/messages/{id}/remember` | Draft a note from this answer. Returns a task. When it succeeds, the note is in `/approvals`. |
| GET | `/memories` | The newest 500 active notes, with path, version and `missing` |
| DELETE | `/memories/{id}` | Forget at once. The worker then moves the file to `.trash` and deletes the text. |
| GET | `/memories/{id}` | Planned: sources and revisions |
| GET, POST | `/memories/conflicts` | Planned: contradictions and their resolution |

Agents have no endpoint for writing memory. Their proposals become approvals. The user edits a note in Obsidian, so there is no edit endpoint.

### Voice, models and cost

| Method | Path | Purpose |
|---|---|---|
| POST | `/voice/transcriptions` | WAV, mono, 16 kHz, up to 60 s. Returns text; the client then sends a normal message with `input_mode: "voice"`. |
| GET | `/models` | Models, tiers, capabilities, prices, health |
| GET | `/usage?from=&to=` | Cost by day, provider and purpose |
| GET, PUT | `/settings` | Voice, daily limit, default tier. Changes are audited. |
| GET | `/audit?cursor=` | Audit log. Owner only. |

## Later

| Phase | Endpoints |
|---|---|
| 6 | `WS /voice/stream` for live audio |
| 7 | `/integrations`, `/integrations/{kind}/connect`, `/schedules`, `POST /webhooks/{kind}` with a signature or secret check |
| 8 | Device pairing for the mobile app |

## Contract tests

1. The same `Idempotency-Key` twice creates one task.
2. A dropped SSE stream resumes with no lost or repeated event.
3. A user cannot read another user's objects, and gets 404.
4. A decision with the wrong hash returns 409 and changes nothing.
5. A memory search inside project A never returns project B.
6. Cancel during streaming ends in `cancelled`, and cost stops growing.
