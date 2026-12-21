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
