-- One answer per task, so a retry after a crash replaces the text instead of adding a second answer.
ALTER TABLE messages ADD COLUMN task_id uuid UNIQUE REFERENCES tasks ON DELETE SET NULL;

-- What the task holds from the daily budget right now.
ALTER TABLE tasks
  ADD COLUMN reserved_microusd bigint NOT NULL DEFAULT 0 CHECK (reserved_microusd >= 0),
  ADD COLUMN reserved_day date;

-- One running answer per conversation, so messages keep their order.
CREATE UNIQUE INDEX one_active_chat ON tasks (conversation_id)
  WHERE status IN ('queued', 'running', 'waiting_approval', 'cancelling') AND depth = 0;

-- Written by the worker. The API has no provider keys and cannot check for itself.
CREATE TABLE provider_status (
  provider   text PRIMARY KEY,
  state      text NOT NULL,                          -- ok, not_configured, auth, rate_limited, unavailable
  checked_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE settings (
  user_id              uuid PRIMARY KEY REFERENCES users ON DELETE CASCADE,
  daily_limit_microusd bigint NOT NULL DEFAULT 2000000 CHECK (daily_limit_microusd BETWEEN 0 AND 100000000)
);
