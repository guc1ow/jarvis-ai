import threading

import psycopg
import pytest

from jarvis.database import migrate as m


def test_migrating_twice_changes_nothing(owner_dsn, app_password):
    assert m.migrate(owner_dsn, app_password) == []


def test_edited_migration_is_refused(owner_dsn, app_password, tmp_path, monkeypatch):
    (tmp_path / "001_mvp.sql").write_text("SELECT 1")
    monkeypatch.setattr(m, "MIGRATIONS", tmp_path)
    with pytest.raises(RuntimeError, match="changed after"):
        m.migrate(owner_dsn, app_password)


def test_app_role_cannot_rewrite_audit_or_schema(db):
    db.execute("INSERT INTO audit_log (actor, action, decision) VALUES ('system', 't', 'allowed')")
    for stmt in (
        "UPDATE audit_log SET actor = 'x'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
        "ALTER TABLE audit_log DISABLE TRIGGER ALL",
        "DROP TABLE users",
        "SELECT * FROM schema_migrations",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute(stmt)


def test_audit_is_append_only_even_for_the_owner(owner_dsn):
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        for stmt in ("UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute(stmt)


def test_database_rejects_unsafe_rows(db, user_id):
    bad = [
        ("INSERT INTO projects (owner_id, name, vault_folder) VALUES (%s, 'p', '../etc')", (user_id,)),
        (
            "INSERT INTO tasks (user_id, correlation_id, agent, input, budget_microusd, deadline_at, depth)"
            " VALUES (%s, gen_random_uuid(), 'a', '{}', 1, now(), 2)",
            (user_id,),
        ),
        (
            "INSERT INTO memory_items (user_id, scope, title, body, origin, status)"
            " VALUES (%s, 'personal', 't', 'b', 'agent_proposed', 'active')",
            (user_id,),
        ),
    ]
    for stmt, args in bad:
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(stmt, args)


def test_budget_cap_holds_under_parallel_reservations(app_dsn, db, user_id):
    db.execute("INSERT INTO daily_budgets VALUES (%s, current_date, 100)", (user_id,))
    won = []

    def reserve():
        with psycopg.connect(app_dsn, autocommit=True) as conn:
            for _ in range(3):
                won.append(
                    conn.execute(
                        "UPDATE daily_budgets SET reserved_microusd = reserved_microusd + 10"
                        " WHERE spent_microusd + reserved_microusd + 10 <= limit_microusd"
                    ).rowcount
                )

    threads = [threading.Thread(target=reserve) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(won) == 10
