-- Citations refer to a source by its number within the task: [1] is position 1.
ALTER TABLE sources ADD COLUMN position smallint CHECK (position > 0);
CREATE UNIQUE INDEX ON sources (task_id, position);
