"""Apply migrations as the database owner, then give the app role only what it needs."""

import hashlib
import os
from pathlib import Path

import psycopg
from psycopg import sql

from jarvis.database import conninfo

MIGRATIONS = Path(__file__).parent / "migrations"
APP_ROLE = "jarvis_app"


def migrate(dsn: str, app_password: str) -> list[str]:
    applied = []
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(724001)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations"
            " (name text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = dict(conn.execute("SELECT name, sha256 FROM schema_migrations").fetchall())
        for path in sorted(MIGRATIONS.glob("*.sql")):
            body = path.read_bytes()
            digest = hashlib.sha256(body).hexdigest()
            if path.name in done:
                if done[path.name] != digest:
                    raise RuntimeError(f"{path.name} changed after it was applied. Add a new migration instead.")
                continue
            conn.execute(body)
            conn.execute("INSERT INTO schema_migrations (name, sha256) VALUES (%s, %s)", (path.name, digest))
            applied.append(path.name)

        role = sql.Identifier(APP_ROLE)
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,)).fetchone():
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(role))
        conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(role, sql.Literal(app_password)))
        for grant in (
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}",
            "REVOKE ALL ON schema_migrations FROM {}",
            "REVOKE UPDATE, DELETE ON audit_log FROM {}",
        ):
            conn.execute(sql.SQL(grant).format(role))
    return applied


if __name__ == "__main__":
    names = migrate(conninfo(), Path(os.environ["APP_DB_PASSWORD_FILE"]).read_text().strip())
    print("applied:", ", ".join(names) or "nothing new")
