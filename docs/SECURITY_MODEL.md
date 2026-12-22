# Security model

Evidence labels are defined in [COMPONENT_AUDIT.md](COMPONENT_AUDIT.md).

## What we protect, and from what

| Asset | Main threat |
|---|---|
| API keys and tokens | Leaking into a prompt, a log, or an agent's environment |
| The Mac and its files | An agent that runs shell commands |
| The vault and memory | False facts planted by a web page, or silent overwrites |
| External accounts | An agent acting without approval |
| Money | Runaway loops, or a stolen key |

**The central assumption: the model can be tricked.** Any web page, note, email or tool result may contain instructions. Rules in a prompt reduce the problem but do not enforce anything. Every control below lives in code or in the operating system.

## Trust zones

| Zone | Contents | Trusted? |
|---|---|---|
| Core | API, worker, policy, database | Yes |
| User | Logged-in browser session | Yes, after login |
| Models | Every provider's output | **No.** A tool call is a request, not an order. |
| Engines | Hermes, later OpenClaw | **No.** Isolated containers. |
| Content | Web results, notes, files, connector data | **No.** Data only. |

## Permission levels

| Level | Meaning | Examples | Who can allow it |
|---|---|---|---|
| READ | No change outside JARVIS | Search the web, read a project note | Agent profile allowlist |
| PREPARE | Creates a draft inside JARVIS | Propose a note, write a draft email | Agent profile allowlist |
| APPROVE | Changes anything outside JARVIS, or permanent memory | Write to the vault, send, publish | The user, for one exact payload |
| Forbidden | No tool exists | Payments, transfers, trade execution, storing bank passwords | Nobody |

Web research is READ, but it still sends the query to a third party. Queries are logged and visible to the user.

## Approval rules

1. The approval stores the exact payload and its SHA-256 hash. If one byte changes, a new approval is needed.
2. Core builds the preview from the payload. The model cannot write the text the user reads when deciding.
3. An approval works once and expires after 24 hours by default.
4. Only a logged-in user session can approve. Agent, worker and bridge credentials cannot call that endpoint.
5. In the MVP, approving needs a click. A spoken "yes" is not enough, because the microphone also hears other people and speakers.
6. Permissions come from profile files in the repository. No tool can edit them, so an agent cannot raise its own rights.

The database half of rules 1 and 3 was tested: a changed payload did not run, and six parallel attempts ran it once [T].

## Isolating the engines

| Control | Hermes in the MVP |
|---|---|
| Process | Its own container, read-only, 2 GB of memory, 256 processes. Its start script is root with six capabilities; the agent is not [T]. |
| Files | No host folder, no vault, no Docker socket. Only its settings file is mounted, read-only. Its own data is in memory and gone after a restart. |
| Secrets | Model keys made only for Hermes, with a low spending limit at the vendor, and the key of its own API |
| Tools | `web` toolset only. A forced terminal call was refused in this mode [T]. |
| Network | Only `worker` shares a network with its port. It cannot find Postgres or the API [T]. **Outbound is open**, services of the computer through `host.docker.internal` included; its web tools refuse private addresses [D]. An allowlist proxy is not built. |
| Output | Untrusted text, shown with its origin |

Hermes approvals are not used as a control. With default tools it ran a shell command on the host with no prompt [T], and its own policy names the operating system as the only real boundary [D].

**Before coding tasks are enabled:** a separate profile with a throwaway workspace volume and no credentials. Core reviews the resulting patch and pushes it itself, after approval.

**OpenClaw, when it arrives:** a paired device with narrow scopes only. Its shared HTTP token ignores scope limits [T].

## Controls

| Area | MVP | Later |
|---|---|---|
| Login | One owner, argon2id password, HttpOnly SameSite cookie, revocable sessions | Passkeys |
| CSRF | Origin check and token on every state change | |
| Roles | `owner`, `member` and `viewer` in the schema; only `owner` in use | Invites |
| Network | Published on 127.0.0.1 only. Phone access through a private VPN such as Tailscale, never an open port. | Reverse proxy on an always-on host |
| Secrets | Docker secret files outside the repo, one per container that needs it. Redaction in logs. | Encrypted OAuth tokens in the database, key held outside it |
| Rate limits | Login attempts, requests per session, concurrent tasks | Per connector |
| Budgets | Per task and per day, reserved before the call | Monthly |
| Fetching URLs | Only through the research provider | Own fetcher with private-address blocking |
| Input | Schema validation, size limits, audio type and length limits | |
| Output | Sanitised Markdown, no remote images, links show their host | |
| Vault paths | Resolve the real path, refuse links and anything outside the vault, `.md` only | |
| Audit | Append-only table [T] | Export to another machine |

Remote images are blocked because a tricked model could otherwise leak data inside an image URL.

The audit trigger stops the application, not a database administrator. Core connects with a role that does not own the tables, so it cannot remove the trigger.

## Data sent to vendors

| Data | Leaves the Mac? |
|---|---|
| Chat text and the matching memories | Yes, to the chosen model provider |
| Search queries | Yes, to Perplexity |
| Recorded speech | No. A container without internet access turns it into text, and nobody keeps the audio. |
| The whole vault | Never |
| A project marked `local_only` | Only to a local model. With no local model running, the request fails and does not fall back. |

`local_only` is proposed for Phase 3.

## Supply chain

- Pin exact versions with lockfiles, and container images by digest.
- No LiteLLM, no ClawHub skills, no community MCP servers by default.
- Update Hermes on its advisories, after the bridge contract tests pass.
- Secret scanning runs before each commit and in CI.

## Backup and recovery

- Nightly `pg_dump`, encrypted, with 7 daily and 4 weekly copies. It holds the text of approved notes. The vault folder is the user's to back up.
- A backup counts only after a restore has been tested. A restore test is part of MVP acceptance.
- If a key leaks: revoke it at the vendor, replace the secret file, restart, review `model_calls` and `audit_log`.

## Deleting data

Deleting a memory removes the row, its revisions and its approval, and moves the note to `.trash` in the vault. Old text **remains in the trash and in backups** until those are purged.

## Notes as an attack path

The text of a note can come from a web page through a model. So the card shows it as plain text and not rendered, and Core disarms what Obsidian would load or run by itself: images, embeds, HTML such as `iframe`, and Dataview code. A note that looks like it holds a password, a key or a card number is refused. That check is a pattern and will miss some.

## Security tests before release

1. A web result with hidden instructions tries to write a note. Nothing is written without approval.
2. An agent asks for a tool outside its profile. It is denied and logged.
3. A payload is changed after approval. Execution is refused.
4. A path such as `../../.ssh/config`, or a link out of the vault, is refused.
5. The Hermes container cannot reach the vault, Postgres, or any host folder. In `scripts/smoke.sh`.
6. Known fake secrets never show up in logs, prompts or events.
7. A loop that always asks for one more tool call stops at its limit.
