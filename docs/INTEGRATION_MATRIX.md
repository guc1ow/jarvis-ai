# Integration matrix

Evidence labels are defined in [COMPONENT_AUDIT.md](COMPONENT_AUDIT.md).

## Core components

| Component | Method chosen | Auth | Core may | Core must not | Errors to handle | Phase |
|---|---|---|---|---|---|---|
| Hermes | HTTP `/v1/runs` with SSE | Bearer key, private Docker network | Start, watch and stop a run | Share its data folder, mount the vault, rely on its approvals | 401, 429, lost stream, restart in mid-run | MVP slice 5 |
| Obsidian | Files in one vault folder | File permissions | Read, propose, write after approval | Overwrite a file whose hash changed, touch `.obsidian` | Changed file, missing folder, disk full | MVP slice 3 |
| Perplexity | `POST /search` | API key | Search, store sources | Turn a result into memory without approval | 401, 402, 429, timeout, no date | MVP slice 2 |
| Anthropic | Messages API through the SDK | API key | Stream, call tools | Replay thinking blocks to another model | 429, overload, `refusal`, schema failure | MVP slice 1 |
| OpenAI, LM Studio | OpenAI-compatible API | API key / local | Stream, call tools if the model supports it | Assume a local model can call tools | Server not running, model not loaded | MVP slice 1 |
| STT and TTS | HTTP, provider chosen by test | API key | Transcribe, speak | Keep raw audio | Empty audio, wrong language, timeout | MVP slice 4 |
| Gemini | Native or through Perplexity's Orchestrator | API key | Stream | Use the free tier for private data | 429, changed model names | 3 |
| OpenClaw | WebSocket protocol v4, paired device | Ed25519 device token, narrow scopes | Send and receive channel messages | Use the shared HTTP token | Protocol mismatch, expired pairing | 7 |

## Application registry

None of these is in the MVP. The action lists below are a proposal. Vendor auth and limits were **not** audited and must be read in the official docs when the connector is built.

| Integration | Auth (to confirm) | First, read-only | Later, with approval | Never | Priority |
|---|---|---|---|---|---|
| GitHub | GitHub App or fine-grained token, chosen repos only | Repos, issues, PRs, CI status | Create an issue, a branch or a draft PR | Merge, delete, change settings | 1 |
| Google Calendar | OAuth, read-only scope first | Events, free time | Create or move an event | Delete in bulk | 2 |
| Gmail | OAuth. Restricted scopes may need Google verification. | Search and read selected threads | Create a draft, send one approved message | Bulk send, delete | 3 |
| Shopify | Custom app token with read scopes | Orders, products, stock | Edit a product | Refunds, payouts, payments | 4 |
| Discord | Bot token. Consider OpenClaw's channel instead. | Chosen channels | Post an approved message | Act as the user's own account | 5 |
| TradingView | Inbound webhook with a secret in the body | Receive an alert | Nothing | **Place a trade** | 6 |
| Local files | Folders the user chose | List, read | Write a new file | Delete, or leave the chosen folders | 7 |

GitHub comes first because it is the most useful for development, and a mistake on a draft PR is easy to undo.

## Connector manifest

Every connector declares this before it can be enabled. Core refuses any action that is not listed.

```yaml
kind: github
auth: { type: github_app, secret_ref: github_app_key }
actions:
  - name: github.list_issues
    level: READ
    timeout_s: 15
  - name: github.create_draft_pr
    level: APPROVE
    timeout_s: 30
    idempotent: false      # on timeout: check the remote state, never retry blindly
rate_limit: { requests_per_minute: 30 }
retry: { on: [429, 502, 503], max: 2, respect_retry_after: true }
audit: { log: [action, target, result_id], never_log: [token, body] }
allowed_hosts: [api.github.com]
```

## Rules for all connectors

1. Start read-only. Each write action is switched on separately.
2. The token has the smallest scope the vendor offers.
3. Everything a connector returns is untrusted text.
4. A write that times out is treated as "unknown". Core checks the remote state before it does anything else.
5. Disabling a connector deletes its stored secret and tells the user where to revoke it at the vendor.
