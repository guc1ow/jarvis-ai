# Component audit

Audit date: 2026-12-21. Versions and prices move quickly, so recheck them before each phase starts.

Evidence labels used in all ten documents:

- **[T]** Tested: run in a Linux sandbox on 2026-12-21, with a fake local model and no real keys.
- **[D]** Documented: read in the vendor's docs, source code or registry entry.
- **[A]** Assumption or judgement.

## Main finding

**OpenClaw and Hermes are each already close to a complete JARVIS.** Both ship desktop and mobile apps, voice, wake word, memory, scheduling, subagents, several model providers and a Perplexity plugin [D]. Building all eight phases of the spec would mostly rebuild them.

What neither gives you, and what JARVIS Core should be, is:

1. One task ledger across every agent and model.
2. One approval policy (READ / PREPARE / APPROVE) that an agent cannot get around.
3. Memory with sources, approval and history, readable in Obsidian.
4. Routing with a hard spending limit.

| Capability in the spec | OpenClaw | Hermes | Build in Core? |
|---|---|---|---|
| Messaging channels | Yes, 20+ | Yes | No |
| Desktop and Android app | Yes | Yes | Web app only at first |
| Voice, interruption | Yes (Talk mode) | Yes, but not through its API server | Yes, small push-to-talk |
| Wake word | Yes, including on-device Android | Yes | No, use theirs later |
| Memory | Yes, several backends | Yes, two small files | Yes, this is the point of Core |
| Scheduling | Yes | Yes | Later |
| Subagents | Yes | Yes, 10 concurrent by default | Small, with hard limits |
| Coding and terminal work | Yes | Yes | No, use Hermes |
| Model providers | Yes | Yes | Yes, small, for cost control |
| Task ledger and approvals across engines | No | No | **Yes** |

## Summary

| Component | License | Maintenance | Integration effort | Verdict |
|---|---|---|---|---|
| OpenClaw | MIT | Very active, near-daily releases | M | Defer until you need a messaging channel or phone node |
| Hermes Agent | MIT | Very active | M | First external engine, in Docker, restricted tools |
| Obsidian app | Proprietary | Active | S | Use as the viewer and editor over plain files |
| Perplexity API | Commercial service | Active | S | Use the Search API first |
| Anthropic API | Commercial service | Active | S | Native adapter |
| OpenAI-compatible (OpenAI, LM Studio) | Commercial / local | Active | S | One shared adapter |
| Gemini API | Commercial service | Active | S–M | Add after MVP |

S = one adapter and its tests. M = adapter, process isolation, event mapping and recovery.

---

## A. OpenClaw

| Field | Finding |
|---|---|
| Repository | [openclaw/openclaw](https://github.com/openclaw/openclaw), inspected at `1900c2265e930fa5361b6cdeead89d293d02089e` [D] |
| License | MIT, © 2026 OpenClaw Foundation [D] |
| Version | npm `latest` 2026.12.17, `extended-stable` 2026.11.34 [D] |
| Runtime | Node >=24.16 <25, or >=26.1 [D] |
| Maintenance | Three releases between 18 and 21 December 2026 [D] |

**Integration methods [D]**

| Method | Notes |
|---|---|
| Gateway WebSocket protocol v4 | `@openclaw/gateway-client` and `@openclaw/gateway-protocol`, both MIT. Device pairing with scopes. External clients must match the current protocol version. |
| `POST /v1/responses`, `POST /v1/chat/completions` | Off by default |
| `POST /tools/invoke` | Direct tool call |
| `openclaw mcp serve` | Exposes OpenClaw over MCP |
| CLI, webhooks | For scripts and inbound events |

**Checked in the sandbox [T]**

| Check | Result |
|---|---|
| Install 2026.12.17 | Works, about 31 s, 747 MB of dependencies |
| Start | Ready in about 11 s, 0.94 GB RAM at start, 1.2 GB later |
| Request without a token | 401 |
| `/v1/responses`, plain and streamed | Works |
| Context overhead | About 10,000 input tokens for a one-line message (estimated at 4 bytes per token) |
| Narrow the shared token with `x-openclaw-scopes: operator.read` | **Ignored.** A write turn still returned 200. |

**Limitations**

- One trusted operator per gateway. It is not multi-tenant [D].
- The shared HTTP token carries full operator rights [D][T]. Narrow rights need the WebSocket protocol and a paired device token [D]. That path was not tested.
- Releases come faster than a personal project can follow. Pin `extended-stable`.

**Security**

- Sandboxing is off by default, and prompt injection is outside its security policy [D].
- Recent high-severity advisories include one where delegation could skip approval for restricted agents (`GHSA-pw3x-g8v8-fvj2`, 19 November 2026) [D]. See the [advisories page](https://github.com/openclaw/openclaw/security/advisories).
- An audit of 2,890+ community skills found substantive vulnerabilities in 41.7% of them ([eSecurity Planet](https://www.esecurityplanet.com/threats/over-41-of-popular-openclaw-skills-found-to-contain-security-vulnerabilities/), February 2026). Install no ClawHub skills by default.
- If it is used: start from `docs/gateway/security/hardened-baseline.md`, bind to loopback, deny the runtime, filesystem and automation tool groups, and turn off update checks.

**Integration effort:** M.

---

## B. Hermes Agent

| Field | Finding |
|---|---|
| Repository | [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent), inspected at `32287442bf400cd4ee47da0138dbfc3c5d9927ca` [D] |
| License | MIT, © 2025 Nous Research. Forks may not reuse the Nous Google OAuth client. [D] |
| Version | 1.0.6 in the inspected source, tags up to v1.0.8 [D] |
| Maintenance | Commit on the audit date [D] |
| Packaging | **Do not install from PyPI.** It holds 0.19.0 from July 2026. Use the Docker image `nousresearch/hermes-agent`, pinned by digest, or a git tag. [D] |

**Integration methods [D]**

| Method | Notes |
|---|---|
| API server | HTTP on 127.0.0.1:8642, needs `API_SERVER_KEY`. Recommended. |
| ACP | Over stdio, for editors |
| TUI gateway | JSON-RPC and WebSocket |
| MCP | Hermes can consume MCP servers |

API server endpoints that matter to JARVIS: `POST /v1/runs`, `/events` (SSE), `/stop`, `/approval`, `/clarify`, and `GET /v1/capabilities`. It accepts an `Idempotency-Key` and returns 429 above 10 concurrent runs by default [D].

**Checked in the sandbox [T]**

| Check | Result |
|---|---|
| Start | Ready in about 13 s, about 430 MB RAM plus helper processes |
| Request without a key | 401 |
| Run, event stream, status | Works |
| Repeat with the same idempotency key | Same run returned, `replayed: true` |
| Context overhead, default tools | About 11,000 input tokens (estimate), 19 tools |
| Harmless shell command, default tools | **Ran on the host with no approval** |
| `rm -rf` on a scratch folder | Paused for approval. After a deny, the folder was intact. |
| Restricted to the `web` toolset | 2 tools sent, about 1,800 tokens (estimate). A forced `terminal` call was refused. |
| `/v1/capabilities` | `realtime_voice: false`, `audio_api: false` |

Slice 5 tested the Docker image of v1.0.8 as well: isolation, `/stop`, restarts, and a read-only root with its data in memory.

**Not tested:** paid models, and web search (the sandbox blocks it).

**Limitations**

- Its API does not cover voice, so JARVIS voice cannot run through it.
- No file upload through the API [D].
- Its own memory is small (2,200 and 1,375 characters) [D] and would compete with JARVIS memory. Ignore it.

**Security**

- Its own policy says: "The only security boundary against an adversarial LLM is the operating system" [D]. Its approval prompts are a convenience, not a control. The sandbox result above confirms it.
- Every caller with the API key is trusted equally [D].
- Four advisories between 19 November and 16 December 2026, three of them high ([list](https://github.com/NousResearch/hermes-agent/security/advisories)) [D]. They concern plugins, the dashboard, Bot Desktop and messaging, which JARVIS does not turn on. CVE-2026-7112 is about the API key check of version 0.8.0; in v1.0.8 a request without the key got 401 [T].

**Integration effort:** M.

---

## C. Obsidian

| Field | Finding |
|---|---|
| Repository | The app is closed source. [obsidian-releases](https://github.com/obsidianmd/obsidian-releases) holds only releases and the plugin directory. [D] |
| License | Proprietary. Read the [license terms](https://obsidian.md/eula) before any business use; they were not reviewed here. |
| Version | Desktop 1.15.1 [D] |
| Maintenance | Active |

| Integration method | Good | Bad | Verdict |
|---|---|---|---|
| Read and write Markdown files | No plugin, works with Obsidian closed, easy to version with git | Core must detect the user's own edits | **Use this** |
| [Obsidian CLI](https://obsidian.md/help/cli) | Official, has history, diff and search | Needs the app running | Optional |
| Local REST API plugin 5.5.2, MIT | HTTPS, conditional writes, MCP | Community plugin. One key opens the whole vault. | Avoid |
| [Obsidian Headless](https://obsidian.md/help/headless) | Sync without a desktop | Open beta, proprietary, needs paid Sync | Only if an always-on server is added |

The MIT [obsidian-skills](https://github.com/obsidianmd/obsidian-skills) pack describes Obsidian's Markdown dialect and can inform the note writer.

**Limitations:** no transactions, no access control per folder, no built-in approval. Core has to supply all three.

**Security:** notes are plain text on disk. A note is also untrusted input, because anything pasted into it reaches a model. The directory lists 11,993 community plugins [D]; each one runs code inside the app [A].

**Integration effort:** S.

---

## D. Perplexity

| Field | Finding |
|---|---|
| Repository | Closed service. Python SDK `perplexityai` 0.51.1, Apache-2.0 [D] |
| Maintenance | Active. Sonar Chat Completions is legacy and moved to the Agent API. [D] |

| API | Price [D] | Use |
|---|---|---|
| Search, `POST /search` | $5 per 1,000 requests, $1 for the fast tier | **MVP.** Raw results; our own model writes the answer. |
| Agent, `POST /v1/agent` | Tokens, plus $2.50 per 1,000 web searches | Deep research later |
| Orchestrator | Published token rates of each vendor | Possible single key for several vendors, later |
| Embeddings `pplx-embed-v1-0.6b` | $0.004 per 1M tokens | Candidate for Phase 5 |

Sources: [pricing](https://docs.perplexity.ai/docs/getting-started/pricing.md), [Agent API](https://docs.perplexity.ai/docs/agent-api/quickstart.md), [changelog](https://docs.perplexity.ai/changelog/changelog.md).

**Limitations [D]**

- **No confidence score is returned.** The spec asks for one, so JARVIS has to compute it and say how.
- The publication date is sometimes missing. Store it as unknown, never as today's date.
- Sign-up credits do not unlock the Agent or Orchestrator APIs.

**Security:** results are web content and can carry prompt injection. Queries leave your machine and are processed in North America; zero data retention is not the default [D].

**Integration effort:** S.

---

## E. Model providers

Prices are US dollars per 1M tokens, input / output.

| Provider | Models | Notes |
|---|---|---|
| Anthropic | Haiku 5.5 0.10 / 0.50 (prompts up to 100K), Sonnet 5.6 2 / 10, Opus 5.6 4 / 20, Fable 5.2 8 / 40 | Price list dated 10 December 2026 |
| [OpenAI](https://developers.openai.com/api/docs/pricing) | gpt-6-luna 0.10 / 0.50, gpt-6.1-terra 1 / 5, gpt-6.2-sol 2 / 10, gpt-6.3-astra 8 / 40 | Read 21 December 2026 |
| [Google](https://ai.google.dev/pricing) | 3.8-flash 0.75 / 3.75, **doubling to 1.50 / 7.50 on 1 January 2027** | From a stored copy of the page. Perplexity already lists newer Gemini 4 models. Recheck before building. |
| LM Studio | Whatever you load | No per-token price. The Mac's memory decides what fits. Qwen3.5 9B answers in 7 to 19 seconds with reasoning off, and runs into the 3-minute limit with it on [T]. Others were not checked. |

**Differences that affect the design [D]**

- Claude Sonnet 5.6 and Opus 5.6 always think, reject sampling settings and forced tool choice, and tie their thinking blocks to the model and conversation. Switching provider in the middle of a turn is therefore unsafe.
- Opus 5.6 and Fable 5.2 need 30-day data retention.
- Google's free tier uses your content to improve its products. Do not send private data through it.
- A Claude subscription is not an API key. Core should use API keys. Third-party agents on subscriptions draw on a separate monthly credit, according to [VentureBeat](https://venturebeat.com/technology/anthropic-reinstates-openclaw-and-third-party-agent-usage-on-claude-subscriptions-with-a-catch) (May 2026).

**Integration effort:** S for each adapter.

---

## Libraries

| Library | Version | License | Decision |
|---|---|---|---|
| FastAPI | 0.168.4 | MIT | Use |
| `anthropic` / `openai` SDKs | 2.24.0 / 3.74.1 | MIT / Apache-2.0 | Use |
| Next.js | 16.5.3 | MIT | Use |
| pgvector | 0.5.1 (Python client) | MIT | Phase 5 |
| Procrastinate | 3.12.0 | MIT | Fallback if the built-in queue is not enough |
| Celery | 5.7.0 | BSD-3 | Not for MVP |
| LiteLLM | 1.114.2 | MIT | **Avoid.** Versions 1.82.7 and 1.82.8 shipped a credential stealer in March 2026 ([Snyk](https://snyk.io/articles/poisoned-security-scanner-backdooring-litellm/)). |
| faster-whisper | 1.2.1 | MIT | Local STT candidate, not used |
| sherpa-onnx | 2.0.4 | Apache-2.0 | Runs the speech model |
| Parakeet TDT 0.6B v3 | int8 | CC-BY-4.0 | Local STT, 25 European languages |
| Pipecat | 1.19.0 | BSD-2 | Streaming voice candidate |
| LiveKit Agents | 1.9.6 | Apache-2.0 | Only if WebRTC rooms are needed |
| Piper | 1.9.2 | **GPL-3.0-or-later** | Do not bundle |
| Kokoro | 0.9.4 | Apache-2.0 | Polish support not checked |
| openWakeWord | 0.6.0 | Check code and models separately | Last release February 2024. Avoid. |
| Expo / React Native | 58.1.4 / 0.89.1 | MIT | Phase 8 |

License fields come from package registries. Confirm each one, including model weights, when it is added.
