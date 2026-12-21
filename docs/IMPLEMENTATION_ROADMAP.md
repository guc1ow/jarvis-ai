# Implementation roadmap

Status: Phase 1 (research) is delivered by these ten documents. **Nothing else starts before the user approves.**

## Proposed MVP

One path that works from end to end:

> Ask by text or voice. JARVIS picks a model, researches with sources, proposes a note, you approve it, it lands in Obsidian, and JARVIS remembers it next time.

Each slice ends with something you can use, so the work can stop after any of them.

| Slice | You can | Done when |
|---|---|---|
| **0. Base** | Log in to an empty app on your Mac | One command starts it. CI runs lint, tests and secret scan. Backup and restore tested. |
| **1. Chat** | Chat with a cheap, a strong and a local model, with automatic or manual choice | Streaming, cancel and reconnect work. Every call has a cost and a reason. The daily limit stops a call. |
| **2. Research** | Ask a question and get an answer with real sources | Each citation opens a stored source. A missing date shows as unknown. A failed search is reported as failed. |
| **3. Memory** | Approve a note, see it in Obsidian, get it recalled in a new chat | No write without approval. Your own edit is never overwritten. Project A never sees project B. |
| **4. Voice** | Hold a button, speak Polish, hear the answer, interrupt | Provider chosen by the test on your recordings. Voice uses the same tasks and approvals as text. |
| **5. Hermes** | Hand one longer research task to Hermes and watch it | It runs in Docker with no access to the Mac. Status, cancel, timeout and restart recovery work. |

Slice 5 is last on purpose. If isolation or cancel fails, slices 0 to 4 are still a useful product.

### Not in the MVP

OpenClaw, Redis, Celery, pgvector, an Android app, wake word, schedules, app integrations, the other agents, several users. The schema and interfaces leave room for them.

### What it needs from the user

- Approval of the MVP. The code then goes to the `jarvis-ai` repository.
- Docker on the Mac.
- API keys: Anthropic **or** OpenAI for slice 1, Perplexity for slice 2, a speech provider for slice 4. They go into local secret files, never into chat.
- About 30 short Polish recordings for slice 4.

### Running cost, estimated

| Use | Assumption | Per month |
|---|---|---|
| Strong chat | 50 turns a day on Sonnet 5.6: 6k input tokens of which 4k cached, 500 output | about $14 |
| Cheap chat | The same on Haiku 5.5 | under $1 |
| Research | 10 searches a day, model tokens not included | about $1.50 |
| Hermes | 5 tasks a day at about $0.12 each | about $18 |
| Voice | Depends on the provider chosen in slice 4 | not estimated |

These are calculations from list prices, not measurements, and cache writes are left out. The proposed limit of $2 a day caps the month at about $60 for calls Core makes. The Hermes key needs its own limit at the vendor.

## The options

| | A. Thin Core plus Hermes | B. Core only | C. No Core |
|---|---|---|---|
| What | Slices 0 to 5 | Slices 0 to 4 | Configure Hermes or OpenClaw with Obsidian and Perplexity |
| New code | Medium | A little less | Almost none |
| First useful result | Slice 1 | Slice 1 | Fastest |
| Own approvals, budget, memory with sources | Yes | Yes | No, theirs |
| Coding and terminal agents | Path is ready | Later | At once, with weaker isolation unless you set it up |
| Main risk | Scope | Rebuilding an agent engine later | Tied to one project's design and changes |

**Recommendation: A.** C is the honest choice if the goal is only to *have* an assistant soon. A makes sense if the goal is to *own* the control layer and learn from building it.

## After the MVP

| Phase in the spec | Content | Start only when |
|---|---|---|
| 2 Foundation | Covered by slice 0 | |
| 3 Multi-model | Gemini, `local_only` projects, OpenTelemetry | Slice 1 has two weeks of route and cost data |
| 4 Agents | Coding and data tasks in an isolated workspace, more profiles, monitoring | Slice 5 passes the isolation tests |
| 5 Memory | pgvector, import of existing notes, retention rules | The recall test below fails without it |
| 6 Voice | Streaming, voice detection, speaking over the answer | Push-to-talk is used daily |
| 7 Integrations | GitHub read-only, then Calendar, Gmail and others. OpenClaw for channels. Schedules. | An always-on host exists, if schedules or phone access matter |
| 8 Advanced | Expo app, widget, wake word, hotkeys, other users | The web app is too limiting on the phone |

## Tests and measures

| Area | Test | Pass |
|---|---|---|
| Router | 50 labelled requests | Right tier in at least 85% |
| Research | 20 questions | Every cited source exists and supports the claim, checked by hand |
| Recall | 40 question and memory pairs in Polish, 10 of them synonyms | Right memory in the top 5 in at least 85% |
| Isolation | Automated, each build | 0 leaks between projects |
| Security | The 7 tests in [SECURITY_MODEL.md](SECURITY_MODEL.md) | All pass |
| Recovery | Kill the worker in mid-task | No lost task, no action done twice |
| Speed | Text, strong model | First token under 2 s for 95% of requests |
| Voice | See [VOICE_ARCHITECTURE.md](VOICE_ARCHITECTURE.md) | MVP targets |
| UI | Playwright on the main path, keyboard and contrast checks | Pass |

Pytest covers the backend with recorded provider responses. A small set of live tests runs by hand under its own budget.

## Working rules

- One pull request per piece of work, with its tests and documentation.
- Versions pinned, licenses checked when a dependency is added.
- A feature is "done" only with a link to the test that shows it.
- The user's other projects are not touched.
