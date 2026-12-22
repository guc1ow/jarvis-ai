"""Tests need a real PostgreSQL. TEST_DATABASE_URL must point at a superuser on a throwaway server."""

import os
import secrets

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from jarvis.core.security.passwords import hash_password
from jarvis.database.migrate import migrate

ORIGIN = "http://localhost:3000"
PASSWORD = "correct horse battery"


@pytest.fixture(scope="session")
def server():
    return os.environ["TEST_DATABASE_URL"]


@pytest.fixture(scope="session")
def app_password():
    return secrets.token_hex(8)


@pytest.fixture
def owner_dsn(server, app_password):
    name = f"jarvis_test_{secrets.token_hex(4)}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = make_conninfo(server, dbname=name)
    migrate(dsn, app_password)
    yield dsn
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def app_dsn(owner_dsn, app_password):
    return make_conninfo(owner_dsn, user="jarvis_app", password=app_password)


@pytest.fixture
def db(app_dsn):
    """A connection with the rights the application has."""
    with psycopg.connect(app_dsn, autocommit=True) as conn:
        yield conn


@pytest.fixture
def user_id(db):
    return db.execute(
        "INSERT INTO users (login, password_hash, role) VALUES ('owner', %s, 'owner') RETURNING id",
        (hash_password(PASSWORD),),
    ).fetchone()[0]


@pytest.fixture
def client(app_dsn, app_password, user_id, monkeypatch, tmp_path):
    (tmp_path / "pw").write_text(app_password)
    parts = conninfo_to_dict(app_dsn)
    for key, value in {
        "DB_HOST": parts["host"],
        "DB_PORT": parts.get("port", "5432"),
        "DB_NAME": parts["dbname"],
        "DB_USER": "jarvis_app",
        "DB_PASSWORD_FILE": str(tmp_path / "pw"),
        "PUBLIC_ORIGIN": ORIGIN,
    }.items():
        monkeypatch.setenv(key, str(value))
    from jarvis.api.main import create_app

    with TestClient(create_app(), base_url=ORIGIN, headers={"origin": ORIGIN}) as c:
        yield c


@pytest.fixture
def api(client):
    client.headers["x-csrf-token"] = client.post(
        "/api/v1/session", json={"login": "owner", "password": PASSWORD}
    ).json()["csrf_token"]
    return client


@pytest.fixture
def conversation(api):
    return api.post("/api/v1/conversations").json()["id"]
