# Agent architecture

Evidence labels are defined in [COMPONENT_AUDIT.md](COMPONENT_AUDIT.md).

## Agents are profiles, not programs

The spec names a Main Agent and seven specialists. Eight separate programs would share almost all their code. One loop with different profiles gives the same behaviour:

```yaml
name: research
prompt: prompts/research.md
model_tier: strong
tools: [web.search, memory.search]     # allowlist, nothing is inherited
max_level: PREPARE
max_steps: 8
timeout_s: 180
budget_usd: 0.15
output_schema: research_result
may_delegate: false
```

| Agent | How it runs | When |
|---|---|---|
| Main | Core loop. Owns the final answer. | MVP |
| Research | Core loop, Perplexity | MVP |
| Hermes task | Hermes in Docker, `web` tools only | MVP slice 5 |
| Coding | Hermes with an isolated workspace | Phase 4 |
| Data Analysis | Hermes with an isolated workspace | Phase 4 |
| Business, Finance Analysis, Personal Assistant | Core loop, profile only | Phase 4 |
| System Monitoring | Ordinary code. A model only explains an alert. | Phase 4 |

The Finance Analysis profile gets data and calculation tools only. There is no order or transfer tool anywhere in the system.

## The main loop

1. Load recent messages and matching memories.
2. Classify the request with fixed rules first, and with the cheap model only when the rules cannot tell.
3. Answer directly, or call a tool, or delegate a bounded task.
4. Check the result against its schema.
5. Write the final answer, keep the sources, and mark anything unverified.

The Main Agent is always the author of the final answer. A specialist's text is input, not a reply to the user.

Direct answers should be the normal case. Each layer of agents adds cost: Hermes and OpenClaw add roughly 10,000 to 11,000 input tokens per call with default tools (estimated from request size) [T].

## Limits, enforced in code

| Limit | Default | On breach |
|---|---|---|
| Delegation depth | 1. A subagent cannot create another. | Refused by the database too [T] |
| Subagents per request | 3 | Refused |
| Tasks running at once | 4 | Queued |
| Steps per task | 12 | Task stops, partial result returned |
| Same tool call with the same arguments | 2 | Loop detected, task stops |
| Task timeout | 3 min interactive, 10 min for Hermes | `timed_out` |
| Task budget | $0.15, or $0.50 for chat and Hermes | Task stops |
| Daily budget | $2 per UTC day, set by the user | Paid calls stop, also with a chosen model. The local model still works. |

The numbers are starting points [A]. Tune them from real use.

Budget is **reserved before** each call, from the prompt size and the output limit, and corrected afterwards. Thirty parallel reservations against a cap for ten gave exactly ten [T]. Core cannot meter calls made inside Hermes, so the vendor-side limit on the Hermes key is the real cap there.

## Task states

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running
  running --> waiting_approval
  waiting_approval --> queued: decided
  running --> queued: retry
  running --> succeeded
  running --> failed
  running --> timed_out
  queued --> cancelled
  waiting_approval --> cancelled
  running --> cancelling
  cancelling --> cancelled
```

- **Lease:** a worker renews its claim. If it dies, the claim expires and the task can be claimed again.
- **Retry:** only for temporary errors and only when no side effect happened. Two attempts at most.
- **Cancel:** the loop checks before each step. For Hermes, Core calls `/stop`. A running answer ended in 0.6 s [T].
- **A write with an unknown result** is never retried. It is checked, or handed to the user.

## Model router

| Tier | Default | For |
|---|---|---|
| cheap | Haiku 5.5 or gpt-6-luna | Classification, titles, summaries, short chat |
| strong | Sonnet 5.6 or gpt-6.2-sol | Normal work, research, tools |
| max | Opus 5.6 | Only when the user picks it |
| local | Model loaded in LM Studio | Private or offline work |

The order of decisions:

1. The user's choice always wins. If that model is down, JARVIS says so and asks; it does not switch silently.
2. Remove models that cannot do the job: tools, images, context size, `local_only`, health, budget.
3. Choose the tier from simple rules.
4. Within the tier, take the cheapest healthy model.
5. Save the reason in `model_calls.route_reason` and show it in the UI.

Model names live in a config file, never in code. Capabilities come from that file, checked against the provider's model list at startup.

**Fallback** happens only between turns, or before the first token arrives. After that, the user sees the partial answer and a retry button. The transcript is stored in a neutral format. Provider-specific blocks are kept separately and replayed only to the same model.

**A learned router is not planned.** There is no data to train one. Log the choices first.

## Bridge to Hermes

| JARVIS | Hermes |
|---|---|
| Start a task | `POST /v1/runs`, with the task ID as `Idempotency-Key` |
| Progress | `GET /v1/runs/{id}/events`, mapped to `task_events` |
| Worker restarted | The same `POST` again. The key returns the same run, so nothing runs twice [T]. `external_ref` keeps the run ID for looking things up. |
| Hermes restarted | The task fails with `hermes_unavailable` or `hermes_lost`. Nothing is sent again by itself, because it may have cost money. |
| Finished | `GET /api/sessions/{id}/messages` gives the raw tool results. Links to pages that are not in them are replaced; with no page at all the task fails with `hermes_no_search`, and an answer from search snippets alone gets a warning. |
| Cancel | `POST /v1/runs/{id}/stop` |
| Hermes asks for approval | The run is stopped and the task fails. In `web` mode it should not happen. |
| Hermes asks a question | The run is stopped and the task fails |
| A tool other than `web_search` and `web_extract` starts | The run is stopped and the task fails |

`scripts/smoke.sh` runs a task, a refused terminal call and a stop against the pinned image, also in CI. It must pass before any upgrade.

Core names the model for each run, with the same rules as for research, among the providers Hermes has a key for. Hermes gets one message, not the chat or the notes. `infrastructure/hermes.yaml` pins the tools, 15 steps and 9 minutes as managed config.

That check exists because Qwen3.5 9B answered one of three test tasks without searching, with prices and three dead links [T]. With the check, five of five tasks searched and every link worked, but two of three price comparisons still had wrong prices, copied wrongly from the snippets [T].

Search and page reading are pinned to one company, Exa. By default Hermes 1.0.8 picked DuckDuckGo through a scraping library, could not open pages with it, and sent failed queries on to other companies [T].

**The address of the local model must be set there.** Without it Hermes 1.0.8 sent a task for the local model to openrouter.ai [T].

Core does not read Hermes files, use its memory, or use its scheduler.

## Result validation

- A profile with an `output_schema` must return valid JSON for it. One repair attempt, then the task fails.
- A research answer must cite source numbers that exist in this task. An unknown number is replaced with "[brak źródła]". This proves that the source exists, not that it supports the claim.
- Without sources there is no research answer: a failed or empty search ends the task with an error.
- Numbers in finance or data answers must come from a tool result.
- "Done" from an agent is not proof. Core checks the effect, for example that the file exists with the expected hash.
