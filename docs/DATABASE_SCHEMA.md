# Database schema

Evidence labels are defined in [COMPONENT_AUDIT.md](COMPONENT_AUDIT.md).

Both scripts below were loaded into PostgreSQL 16.15 on 2026-12-21, with pg_trgm, unaccent and pgvector [T]. Before the build, choose the current supported PostgreSQL version and run the checks again.

## Who owns what

| Data | Owner | Copy |
|---|---|---|
| Text of an approved note | The Obsidian vault | `memory_items.body`, for search |
| Status, approval, sources, revisions | PostgreSQL | A short header in the note |
| Tasks, cost, audit | PostgreSQL | None |
| Chat | PostgreSQL | None |

The four memory types in the spec:

| Type | Where |
|---|---|
| Short-term | `messages`, `conversations.summary` |
| Long-term, approved by the user | `memory_items` with scope `personal` |
| Project | `memory_items` with scope `project` |
| Operational | `tasks`, `task_events` |

```mermaid
erDiagram
  users ||--o{ projects : owns
  users ||--o{ conversations : has
  projects ||--o{ conversations : groups
  conversations ||--o{ messages : contains
  conversations ||--o{ tasks : starts
  tasks ||--o{ task_events : logs
  tasks ||--o{ approvals : requests
  tasks ||--o{ model_calls : spends
  tasks ||--o{ sources : finds
  projects ||--o{ memory_items : isolates
  memory_items ||--o{ memory_revisions : keeps
  memory_items ||--o{ memory_sources : cites
  sources ||--o{ memory_sources : supports
  memory_items ||--o{ memory_conflicts : disputes
```

## Vault rules

```
JARVIS-VAULT/
├── 01-Projects/<project>/   notes from chats in that project
├── 02-Knowledge/            personal notes
├── 03-Research/             personal notes that cite web sources
└── .trash/                  notes deleted in JARVIS
```

A folder appears with its first note. The user may move notes anywhere in the vault. More folders come with the features that need them.

Each note written by JARVIS starts with:

```yaml
---
jarvis_id: 6f1d...
approved_at: 2026-12-21T20:15:00+00:00
project: "Example"
tags: ["example"]
---
```

Then come the title as a heading, the text, and the cited sources with their dates, marked as unverified. Version, scope and status stay in Postgres only.

**Writing a note**

1. Check the approved payload against the hash that the user approved.
2. Look for a file with this `jarvis_id`. If there is one, an earlier try wrote it and only the record is missing.
3. Create a new file. The call fails if the name is taken, and then the next free name is used. Nothing is ever replaced.
4. Insert `memory_items`, close the approval and write the audit entry in one transaction.

Files and Postgres cannot share one transaction. If the process dies between steps 3 and 4, the next try finds the file in step 2. If the folder is unavailable, the approval stays `approved` and is tried again.

The planned git history of the vault was dropped: JARVIS never changes a file, and `memory_revisions` keeps the text before each edit by the user.

**When the user edits a note in Obsidian,** the worker finds the new hash, saves the old text as a revision and accepts the edit. It waits until the file has been quiet for 10 seconds, so a revision is a finished edit and not each keystroke. A renamed or moved file is found by its `jarvis_id`. The user's own edit needs no approval. Editing the `jarvis_id` or approval fields does not grant anything, because Postgres decides. Tags are not read back yet.

**When the file is gone,** the memory gets `missing_since` and is not used until the file returns. It is not deleted, because the folder could just be disconnected.

**When a new fact disagrees with an old one,** both are kept. The approval card lists similar notes and the user decides. Finding contradictions, with a `memory_conflicts` row for each, is planned.

## MVP migration

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- unaccent() is only STABLE; an index needs an IMMUTABLE wrapper with a fixed dictionary.
CREATE FUNCTION f_unaccent(text) RETURNS text
  LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
  AS $$ SELECT public.unaccent('public.unaccent'::regdictionary, $1) $$;

CREATE TABLE users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  login         text NOT NULL UNIQUE,
  password_hash text NOT NULL,                       -- argon2id
  role          text NOT NULL DEFAULT 'viewer' CHECK (role IN ('owner','member','viewer')),
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE auth_sessions (
  token_sha256 bytea PRIMARY KEY,                    -- the raw token is never stored
  user_id      uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  client_label text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  revoked_at   timestamptz
);

CREATE TABLE projects (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id     uuid NOT NULL REFERENCES users,
  name         text NOT NULL,
  vault_folder text NOT NULL,                        -- relative, e.g. 01-Projects/jarvis
  archived_at  timestamptz,
  UNIQUE (owner_id, name),
  CHECK (vault_folder !~ '(^/|\.\.)')
);

CREATE TABLE conversations (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    uuid NOT NULL REFERENCES users,
  project_id uuid REFERENCES projects,               -- NULL = no project
  title      text,
  summary    text,                                   -- rolling short-term memory
  summary_upto_message bigint,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES conversations ON DELETE CASCADE,
  role            text NOT NULL CHECK (role IN ('user','assistant','tool')),
  content         jsonb NOT NULL,                    -- provider-neutral blocks
  provider_state  jsonb,                             -- opaque, replayed only to the same provider+model
  input_mode      text NOT NULL DEFAULT 'text' CHECK (input_mode IN ('text','voice')),
  complete        boolean NOT NULL DEFAULT true,     -- false = interrupted
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON messages (conversation_id, id);

-- The task ledger is also the queue (FOR UPDATE SKIP LOCKED).
CREATE TABLE tasks (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  parent_id        uuid REFERENCES tasks,
  user_id          uuid NOT NULL REFERENCES users,
  project_id       uuid REFERENCES projects,
  conversation_id  uuid REFERENCES conversations ON DELETE SET NULL,
  correlation_id   uuid NOT NULL,
  idempotency_key  text,
  agent            text NOT NULL,                    -- profile name: main, research, hermes ...
  input            jsonb NOT NULL,
  result           jsonb,
  error            jsonb,
  status           text NOT NULL DEFAULT 'queued' CHECK (status IN
    ('queued','running','waiting_approval','cancelling','succeeded','failed','cancelled','timed_out')),
  depth            smallint NOT NULL DEFAULT 0 CHECK (depth BETWEEN 0 AND 1),
  attempt          smallint NOT NULL DEFAULT 0,
  max_attempts     smallint NOT NULL DEFAULT 2,
  max_steps        smallint NOT NULL DEFAULT 12,
  budget_microusd  bigint NOT NULL CHECK (budget_microusd > 0),
  spent_microusd   bigint NOT NULL DEFAULT 0,
  external_ref     text,                             -- e.g. Hermes run id
  run_after        timestamptz NOT NULL DEFAULT now(),
  lease_until      timestamptz,
  deadline_at      timestamptz NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  finished_at      timestamptz,
  UNIQUE (user_id, idempotency_key)
);
CREATE INDEX tasks_queue ON tasks (run_after) WHERE status = 'queued';
CREATE INDEX tasks_lease ON tasks (lease_until) WHERE status = 'running';

CREATE TABLE task_events (                           -- also the SSE replay log
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task_id    uuid NOT NULL REFERENCES tasks ON DELETE CASCADE,
  type       text NOT NULL,
  data       jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON task_events (task_id, id);

CREATE TABLE approvals (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id        uuid NOT NULL REFERENCES tasks,
  action         text NOT NULL,                      -- e.g. vault.write_note
  target         text NOT NULL,
  payload        jsonb NOT NULL,                     -- exactly what will be executed
  payload_sha256 bytea NOT NULL,
  preview        text NOT NULL,                      -- built by Core code, not by the model
  status         text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','approved','rejected','expired','executed','failed')),
  created_at     timestamptz NOT NULL DEFAULT now(),
  expires_at     timestamptz NOT NULL,
  decided_by     uuid REFERENCES users,
  decided_at     timestamptz,
  executed_at    timestamptz,
  CHECK (status IN ('pending','expired') OR (decided_by IS NOT NULL AND decided_at IS NOT NULL))
);
CREATE INDEX ON approvals (created_at) WHERE status = 'pending';

CREATE TABLE daily_budgets (
  user_id           uuid NOT NULL REFERENCES users,
  day               date NOT NULL,
  limit_microusd    bigint NOT NULL,
  reserved_microusd bigint NOT NULL DEFAULT 0 CHECK (reserved_microusd >= 0),
  spent_microusd    bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, day)
);

CREATE TABLE model_calls (                           -- LLM, search, STT and TTS calls
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task_id           uuid REFERENCES tasks ON DELETE SET NULL,
  correlation_id    uuid NOT NULL,
  provider          text NOT NULL,
  model             text NOT NULL,
  purpose           text NOT NULL,
  route_reason      text NOT NULL,                   -- user_override, tier:cheap, fallback:rate_limited ...
  input_tokens      integer,
  cached_tokens     integer,
  output_tokens     integer,
  other_units       jsonb,                           -- searches, audio seconds, characters
  cost_microusd     bigint,                          -- NULL = price unknown, never 0
  price_version     text,
  first_token_ms    integer,
  total_ms          integer,
  outcome           text NOT NULL,                   -- ok, rate_limited, refused, timeout ...
  created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON model_calls (created_at);

CREATE TABLE sources (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id             uuid REFERENCES tasks ON DELETE SET NULL,
  project_id          uuid REFERENCES projects,
  provider            text NOT NULL,
  query               text NOT NULL,
  url                 text NOT NULL,
  title               text NOT NULL,
  published_on        date,                          -- NULL when the provider gives none
  retrieved_at        timestamptz NOT NULL,
  excerpt             text NOT NULL,
  excerpt_sha256      bytea NOT NULL,
  verification_status text NOT NULL DEFAULT 'unverified'
    CHECK (verification_status IN ('unverified','corroborated','conflicting','user_confirmed','rejected')),
  confidence          text CHECK (confidence IN ('low','medium','high')),
  confidence_basis    text,
  CHECK ((confidence IS NULL) = (confidence_basis IS NULL))
);

CREATE TABLE memory_items (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       uuid NOT NULL REFERENCES users,
  scope         text NOT NULL CHECK (scope IN ('personal','project')),
  project_id    uuid REFERENCES projects,
  title         text NOT NULL,
  body          text NOT NULL,
  tags          text[] NOT NULL DEFAULT '{}',
  origin        text NOT NULL CHECK (origin IN ('user_stated','agent_proposed','vault_edit')),
  status        text NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed','active','superseded','rejected')),
  version       integer NOT NULL DEFAULT 1,
  vault_path    text UNIQUE,                         -- mirrors the note; Obsidian holds the text
  vault_sha256  bytea,                               -- file hash at the last sync
  approved_by   uuid REFERENCES users,
  approved_at   timestamptz,
  superseded_by uuid REFERENCES memory_items ON DELETE SET NULL,
  expires_at    timestamptz,                         -- retention
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  search_tsv    tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('simple', f_unaccent(title)), 'A') ||
    setweight(to_tsvector('simple', f_unaccent(body)), 'B')) STORED,
  CHECK ((scope = 'project') = (project_id IS NOT NULL)),
  CHECK (status NOT IN ('active','superseded') OR (approved_by IS NOT NULL AND approved_at IS NOT NULL))
);
CREATE INDEX ON memory_items USING gin (search_tsv);
CREATE INDEX ON memory_items USING gin (f_unaccent(lower(title || ' ' || body)) gin_trgm_ops);
CREATE INDEX ON memory_items (user_id, scope, project_id) WHERE status = 'active';

CREATE TABLE memory_sources (
  memory_id  uuid NOT NULL REFERENCES memory_items ON DELETE CASCADE,
  source_id  uuid REFERENCES sources,
  message_id bigint REFERENCES messages ON DELETE SET NULL,
  note       text
);
CREATE INDEX ON memory_sources (memory_id);

CREATE TABLE memory_revisions (
  memory_id  uuid NOT NULL REFERENCES memory_items ON DELETE CASCADE,
  version    integer NOT NULL,
  title      text NOT NULL,
  body       text NOT NULL,
  changed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (memory_id, version)
);

CREATE FUNCTION keep_memory_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.title, NEW.body) IS DISTINCT FROM (OLD.title, OLD.body) THEN
    INSERT INTO memory_revisions (memory_id, version, title, body)
      VALUES (OLD.id, OLD.version, OLD.title, OLD.body);
    NEW.version := OLD.version + 1;
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER memory_revision BEFORE UPDATE ON memory_items
  FOR EACH ROW EXECUTE FUNCTION keep_memory_revision();

CREATE TABLE memory_conflicts (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  existing_id uuid NOT NULL REFERENCES memory_items ON DELETE CASCADE,
  proposed_id uuid NOT NULL REFERENCES memory_items ON DELETE CASCADE,
  reason      text NOT NULL,
  resolution  text CHECK (resolution IN ('keep_existing','replace','keep_both')),
  resolved_by uuid REFERENCES users,
  resolved_at timestamptz,
  CHECK ((resolution IS NULL) = (resolved_by IS NULL)),
  UNIQUE (existing_id, proposed_id)
);

CREATE TABLE audit_log (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at             timestamptz NOT NULL DEFAULT now(),
  actor          text NOT NULL,                      -- user:<id>, agent:<profile>, system
  action         text NOT NULL,
  target         text,
  decision       text NOT NULL CHECK (decision IN ('allowed','denied','approved','rejected','executed','failed')),
  correlation_id uuid,
  detail         jsonb NOT NULL DEFAULT '{}'         -- ids and hashes, no secrets, no note bodies
);
CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS
  $$ BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE TABLE worker_heartbeats (                     -- read by /health/ready
  worker  text PRIMARY KEY,
  seen_at timestamptz NOT NULL DEFAULT now()
);
```

## Migration 002: chat

Built in slice 1, see [002_chat.sql](../backend/jarvis/database/migrations/002_chat.sql).

| Change | Why |
|---|---|
| `messages.task_id`, unique | A retry after a crash replaces the answer instead of adding a second one |
| `tasks.reserved_microusd`, `reserved_day` | A crashed task gives its reservation back, also after midnight |
| Unique index `one_active_chat` | One running answer per conversation |
| `provider_status` | The worker reports which models work. The API has no keys. |
| `settings` | The daily limit per user |

## Migration 003: research

`sources.position`, unique within a task, is the number in a citation: `[1]` is position 1. Deleting a conversation also deletes its sources, unless a memory rests on them.

## Migration 004: memory

| Change | Why |
|---|---|
| `memory_items.missing_since` | A note without its file is not used, and not lost |
| `vault_path` is checked at commit | Two notes can swap names in one sync |
| `updated_at` follows the text only | Moving a file does not make a note newer |

A deleted memory has the status `rejected` for the few seconds until the worker has moved its file. Then the row is removed.

## Later migrations

```sql
-- Phase 5: semantic search
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE memory_embeddings (
  memory_id uuid NOT NULL REFERENCES memory_items ON DELETE CASCADE,
  chunk_no  integer NOT NULL,
  model     text NOT NULL,                           -- never compare vectors across models
  body_sha256 bytea NOT NULL,                        -- stale when it differs from the item
  embedding vector(1024) NOT NULL,
  PRIMARY KEY (memory_id, chunk_no, model)
);
-- Phase 7: integrations and schedules
CREATE TABLE integrations (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       uuid NOT NULL REFERENCES users,
  kind          text NOT NULL,
  status        text NOT NULL CHECK (status IN ('disabled','read_only','read_write','error')),
  granted       text[] NOT NULL DEFAULT '{}',        -- action names from the connector manifest
  secret_ciphertext bytea,                           -- encrypted by Core; the key is not in this DB
  secret_key_id text,
  last_ok_at    timestamptz,
  UNIQUE (user_id, kind)
);
CREATE TABLE schedules (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     uuid NOT NULL REFERENCES users,
  cron        text NOT NULL,
  timezone    text NOT NULL,
  agent       text NOT NULL,
  input       jsonb NOT NULL,
  budget_microusd bigint NOT NULL,
  enabled     boolean NOT NULL DEFAULT false,
  next_run_at timestamptz
);
```

The vector size of 1024 matches Perplexity's `pplx-embed-v1-0.6b` [D]. Fix it only when the embedding model is chosen. A vector index is not needed for a few thousand notes [A].

## Key queries

Claim a task. This replaces Redis and Celery:

```sql
UPDATE tasks SET status = 'running', attempt = attempt + 1, lease_until = now() + interval '60 s'
WHERE id = (SELECT id FROM tasks WHERE status = 'queued' AND run_after <= now()
            ORDER BY run_after FOR UPDATE SKIP LOCKED LIMIT 1)
RETURNING id;
```

Reserve budget. No row returned means the limit is reached:

```sql
UPDATE daily_budgets SET reserved_microusd = reserved_microusd + :amount
WHERE user_id = :user AND day = :day
  AND spent_microusd + reserved_microusd + :amount <= limit_microusd
RETURNING 1;
```

Use an approval once, and only for the approved payload:

```sql
UPDATE approvals SET status = 'executed', executed_at = now()
WHERE id = :id AND status = 'approved' AND expires_at > now() AND payload_sha256 = :hash
RETURNING 1;
```

This commits before the action runs, so `executed` means "used up". If the action then fails, the status becomes `failed` and a new approval is needed.

Search memory in one project:

```sql
SELECT id, title FROM memory_items, websearch_to_tsquery('simple', f_unaccent(:q)) t
WHERE user_id = :user AND status = 'active'
  AND (expires_at IS NULL OR expires_at > now())
  AND (scope = 'personal' OR project_id = :project)
  AND (search_tsv @@ t
       OR word_similarity(f_unaccent(lower(:q)), f_unaccent(lower(title || ' ' || body))) >= 0.5)
ORDER BY ts_rank(search_tsv, t)
       + word_similarity(f_unaccent(lower(:q)), f_unaccent(lower(title || ' ' || body))) DESC
LIMIT 8;
```

Built in slice 3 in a simpler form, in [notes.py](../backend/jarvis/core/memory/notes.py): each word of the last two questions is compared on its own, without common words, so a long question still finds a short note.

This form favours correctness over speed. With tens of thousands of notes, switch to the `<%` operator so the trigram index is used.

PostgreSQL 16 had no Polish text configuration in the test system [T], so the `simple` one is used and trigrams handle word endings.

## Checks that were run [T]

| Check | Result |
|---|---|
| 20 tasks, 30 claims from 8 parallel workers | 20 unique, none claimed twice |
| 30 parallel budget reservations, room for 10 | Exactly 10 accepted |
| Approval with a changed payload | Not executed |
| 6 parallel uses of one approval | 1 executed |
| Active memory without a user approval | Refused by the database |
| Delegation depth 2, or a vault folder with `..` | Refused by the database |
| Search from project A | Did not return project B's memory |
| Unapproved proposal in search | Not returned |
| `kawy` finds "kawa/kawę"; `zolty kubek` finds "żółty kubek" | Yes |
| `napój` finds the coffee note | **No.** Synonyms need embeddings. |
| Update of a memory | Old version kept |
| Update, delete or truncate of the audit log | Refused |
| Deleting a memory | Its embeddings are removed too |

These cover the rules in the schema with a handful of rows. They say nothing about speed at scale. The queue, the retry path and the vault writer have their own tests in `backend/tests`.

## Retention

| Data | Default |
|---|---|
| Messages, tasks | Until the user deletes them. `tasks.input` stores the message ID, not a second copy of the text. |
| `text.delta` events | Removed when the task ends |
| `model_calls` | 12 months, then daily totals |
| Audit log | 24 months. Removal is a separate admin job. |
| Rejected and expired proposals | Until the chat is deleted. Removal after 30 days is planned. |
| Memory with `expires_at` | Hidden from search when due, then the user is asked |
| Raw audio | Not stored |
