-- Set while the note's file cannot be found. The memory is kept but not used, because the file may come back:
-- it was renamed, the user is restoring it, or the wrong folder is connected.
ALTER TABLE memory_items ADD COLUMN missing_since timestamptz;

-- Checked at commit, so two notes can swap names in one sync.
ALTER TABLE memory_items DROP CONSTRAINT memory_items_vault_path_key;
ALTER TABLE memory_items ADD CONSTRAINT memory_items_vault_path_key UNIQUE (vault_path) DEFERRABLE INITIALLY DEFERRED;

-- updated_at now follows the text only. Moving a file does not make its note newer.
CREATE OR REPLACE FUNCTION keep_memory_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.title, NEW.body) IS DISTINCT FROM (OLD.title, OLD.body) THEN
    INSERT INTO memory_revisions (memory_id, version, title, body)
      VALUES (OLD.id, OLD.version, OLD.title, OLD.body);
    NEW.version := OLD.version + 1;
    NEW.updated_at := now();
  END IF;
  RETURN NEW;
END $$;
