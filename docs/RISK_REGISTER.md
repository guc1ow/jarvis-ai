# Risk register

Likelihood (L) and impact (I) run from 1 to 5. Scores are judgement [A]. The evidence is in [COMPONENT_AUDIT.md](COMPONENT_AUDIT.md).

| # | Risk | L | I | Score | Mitigation | Warning sign |
|---|---|---|---|---|---|---|
| 1 | **Scope.** Eight phases for one developer, and most of it already exists in Hermes and OpenClaw. | 5 | 4 | 20 | MVP in slices that each work alone. Every new feature must answer "why not use theirs?" | A slice has no working demo |
| 2 | **Prompt injection** from web pages, notes or mail | 4 | 5 | 20 | Policy in code, approval of exact payloads, no secrets in agents, blocked remote images | Denied tool calls in the audit log |
| 3 | **An agent runs harmful commands on the Mac.** Hermes ran a shell command with no prompt in the test. | 3 | 5 | 15 | Docker, no mounts, `web` tools only | A tool outside the allowlist appears in events |
| 4 | **Breaking changes upstream.** Near-daily OpenClaw releases, frequent Hermes ones. | 5 | 3 | 15 | Pin by digest, contract tests, one narrow bridge per engine | Contract tests fail on a new version |
| 5 | **Runaway cost** from loops or layered agents | 3 | 4 | 12 | Reserved budgets, step limits, limits at each vendor, no automatic use of the top tier | Spend per task rises |
| 6 | **False or stale memory** gives confident wrong answers | 4 | 3 | 12 | User approval, sources, conflict records, dates shown | User often corrects the same fact |
| 7 | **Lost or overwritten notes** when the user and Core edit together | 3 | 4 | 12 | Core only creates new files; edits by the user are kept as revisions | A changed file without a revision |
| 8 | **Mac asleep or short of memory.** OpenClaw alone took 0.9 to 1.2 GB in the test. | 4 | 3 | 12 | Start without OpenClaw, set container limits, decide on an always-on host | Swapping, missed jobs |
| 9 | **Private data at vendors** | 3 | 4 | 12 | Send only matching memories, no Gemini free tier, `local_only` projects | Private text in a request trace |
| 10 | **Supply-chain attack**, as with LiteLLM in March 2026 | 2 | 5 | 10 | Few dependencies, lockfiles, no community skills, waiting a few days before routine updates | Advisory, unexpected package change |
| 11 | **Price, model or policy changes.** Gemini Flash doubles on 1 January 2027. | 5 | 2 | 10 | Models and prices in config with a version, two vendors, neutral transcript | Unknown model error, cost drift |
| 12 | **Leaked API key** | 2 | 5 | 10 | Secret files, one key per use, vendor limits, scanning, log redaction | Use at odd hours |
| 13 | **Android limits** break the "always listening" idea | 5 | 2 | 10 | Do not promise it. Use the open app, a widget or a notification. | |
| 14 | **Weak Polish speech recognition**, above all for names and tech terms | 3 | 3 | 9 | Test on the user's own recordings before choosing | Transcripts often corrected by hand |
| 15 | **Perplexity gives no confidence score**, so ours may look more exact than it is | 4 | 2 | 8 | Three levels with a written reason, no percentages | Users trust "high" that proves wrong |
| 16 | **License problems**: Piper is GPL, Obsidian and Headless are proprietary, model weights vary | 2 | 3 | 6 | Check each license when added, bundle none of these | Plans to sell or share JARVIS |

## Watch first

1, 2 and 3. Risk 1 is controlled by the choice of MVP. Risks 2 and 3 decide the architecture: Core executes, agents only propose.

## What this audit did not check

| Gap | Effect | Closed in |
|---|---|---|
| Hermes inside Docker, and `/stop` | Isolation and cancel are documented, not proven | Slice 5, first task |
| OpenClaw WebSocket pairing with narrow scopes | Safe access is not proven | Before Phase 7 |
| Real models, Perplexity, STT and TTS calls | Quality, delay and true cost are unknown | Slices 1, 2 and 4 |
| The user's Mac: RAM, Docker, LM Studio models | What can run locally is unknown | Slice 0 |
| OAuth rules of Gmail, Shopify and the other apps | Connector effort may be higher | Start of each connector |
| Obsidian license terms, CVE-2026-7112 | Not read | Before business use, and before Hermes is enabled |

## Open questions for the user

1. How much RAM does the Mac have, and is Docker installed?
2. Which API keys exist already: Anthropic, OpenAI, Perplexity?
3. Is there an existing Obsidian vault? The proposal is a new, separate `JARVIS-VAULT`.
4. Is an always-on machine an option later?

None of these blocks the decision on the MVP.
