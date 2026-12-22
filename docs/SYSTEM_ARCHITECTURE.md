# System architecture

Evidence labels [T], [D] and [A] are defined in [COMPONENT_AUDIT.md](COMPONENT_AUDIT.md).

## Principles

1. **One of each.** One orchestrator, one task ledger, one memory owner, one scheduler, one approval authority. All five are Core.
2. **External engines are workers.** Hermes and OpenClaw receive a bounded task and return a result. Neither decides what JARVIS may do.
3. **Core performs every consequential action itself.** An agent proposes, the user approves, Core code executes.
4. **Text and voice share one path.** Voice only adds transcription before it and speech after it.
5. **Every module sits behind an interface**, so an engine or provider can be replaced.

## Target architecture

```mermaid
flowchart TB
  web[Web app / PWA] --> api
  android[Android app, later] --> api
  subgraph core[JARVIS Core: one Python codebase]
    api[API gateway: login, rate limits, SSE] --> orch[Orchestrator]
    voice[Voice: STT and TTS] --> orch
    api --> voice
    orch --> router[Model router]
    orch --> research[Research engine]
    orch --> memory[Memory engine]
    orch --> bridge[Agent bridge]
    orch --> integ[Integration engine]
    orch --> policy[Security core: policy, approvals, audit]
    worker[Worker] --> orch
  end
  router --> models[Anthropic / OpenAI / LM Studio / Gemini]
  research --> pplx[Perplexity]
  memory --> vault[(Obsidian vault)]
  core --> pg[(PostgreSQL)]
  bridge --> hermes[Hermes in Docker]
  bridge -.later.-> openclaw[OpenClaw]
  integ -.later.-> apps[GitHub, Calendar, Gmail ...]
```

## MVP deployment

Four containers on the user's Mac, started with Docker Compose:

| Container | Job | Network | Mounts |
|---|---|---|---|
| `web` | Next.js UI, passes `/api` on to `api` | Published on 127.0.0.1 only | None |
| `api` | FastAPI, login, streaming | Reached through `web` only | None |
| `worker` | Same image as `api`. Runs tasks and executes approved actions. | Internet, database, Hermes | The vault folder, and nothing else |
| `postgres` | Data and queue | Internal only | Its own volume |

Slice 5 adds `hermes`, off by default: no host folder, no JARVIS secrets, its own model key with a spending limit, and only the `worker` can reach its port.

**Laptop limit:** when the Mac sleeps, JARVIS is off. Phone access and scheduled jobs then need an always-on machine. This is an open question, not an MVP problem.

## One request, end to end

1. The client sends a message with an idempotency key. The API creates a task and a correlation ID.
2. The worker claims the task and checks the task budget and the daily budget.
3. The orchestrator loads recent messages and the few memories that match, filtered by project.
4. The router picks a model and records why.
5. The model answers or asks for a tool. The policy check runs before every tool.
6. READ tools run at once. An action at level APPROVE creates an approval record, and the task waits.
7. The user approves the exact payload. Core runs it once and writes the audit entry.
8. Events reach the client over SSE. After a reconnect the client resumes from its last event ID.

## Interfaces

These are the only seams the MVP needs. Python protocols, shown in outline.

```python
class ModelProvider(Protocol):
    async def capabilities(self, model: str) -> Capabilities: ...
    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]: ...
    async def health(self) -> Health: ...

class ResearchProvider(Protocol):
    async def search(self, query: str, limit: int) -> list[SourceRecord]: ...

class AgentBridge(Protocol):
    async def start(self, task: BridgeTask) -> str: ...            # returns the external run id
    def events(self, ref: str) -> AsyncIterator[BridgeEvent]: ...
    async def status(self, ref: str) -> BridgeStatus: ...
    async def cancel(self, ref: str) -> None: ...

class SpeechToText(Protocol):
    async def transcribe(self, audio: bytes, mime: str, language: str | None) -> Transcript: ...

class TextToSpeech(Protocol):
    def synthesize(self, text: str, voice: str) -> AsyncIterator[bytes]: ...
```

## Events

Events are rows in `task_events`, written in the same transaction as the state change they describe. Postgres `LISTEN/NOTIFY` wakes the streams, and the table is the source of truth. A separate broker is not needed for one user.

IDs carried everywhere: `correlation_id` (one user request), `task_id` (one unit of work), `external_ref` (the run ID inside Hermes).

## Decisions

| # | Decision | Alternative | Why | Revisit when |
|---|---|---|---|---|
| 1 | Thin Core, with Hermes as a worker | Full spec, or no Core at all | Keeps what is unique and rebuilds little | Core duplicates a third feature that Hermes already has |
| 2 | Hermes before OpenClaw | Both at once | Hermes has a run API with stop and idempotency, and uses less RAM [T] | A messaging channel or phone node is needed |
| 3 | The task table is also the queue | Redis and Celery | No second store and no sync between queue and ledger. 20 tasks, 30 parallel claims, no duplicates [T]. | Many workers, or measured queue delay |
| 4 | Two model adapters: Anthropic native and OpenAI-compatible | One adapter per vendor, or LiteLLM | Covers three of the four required engines with less code and less supply-chain risk | A Gemini-only feature is needed |
| 5 | Keyword and trigram search first | pgvector on day one | Handled Polish endings and missing diacritics on a small sample [T]. It does not find synonyms [T]. | The recall test in the roadmap fails |
| 6 | Direct vault files | Local REST API plugin | Works with Obsidian closed, limited to one folder | Remote sync is needed |
| 7 | Responsive web app first | Expo app now | One client, and push-to-talk works in a mobile browser over HTTPS [A] | Daily phone use, or background features |
| 8 | Modular monolith | Microservices | One developer, one user | A module needs its own scaling or isolation |

## Repository layout for the MVP

Same shape as the spec, without empty folders:

```
jarvis-ai/
├── apps/web/
├── backend/
│   ├── api/
│   ├── core/{orchestrator,model_router,memory,security,task_manager}/
│   ├── agents/          # profile files
│   ├── providers/       # anthropic, openai_compatible, perplexity
│   ├── bridges/hermes/
│   ├── voice/
│   ├── database/migrations/
│   └── tests/
├── infrastructure/      # compose files, pinned image digests
├── docs/
└── scripts/
```

`apps/mobile`, `integrations` and `bridges/openclaw` appear when their phase starts.

## UI

Dark navy and black with cyan accents, as specified. The MVP has five sections: Chat (with push-to-talk), Tasks, Approvals, Memory, and Settings (models and budget). The rest arrive with the features they show, so there are no empty screens.

## Observability

Structured JSON logs with the correlation ID, plus `model_calls` and `task_events` in Postgres. OpenTelemetry instrumentation can come in Phase 3; a collector and dashboards are not needed before then.
