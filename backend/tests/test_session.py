from conftest import PASSWORD

URL = "/api/v1/session"


def log_in(client, password=PASSWORD, login="owner"):
    return client.post(URL, json={"login": login, "password": password})


def test_login_then_logout(client, db):
    r = log_in(client)
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get(URL).json()["role"] == "owner"

    token = client.cookies["jarvis_session"]
    assert client.delete(URL, headers={"x-csrf-token": r.json()["csrf_token"]}).status_code == 204
    # The old cookie must be dead on the server, not only removed from the browser.
    assert client.get(URL, headers={"cookie": f"jarvis_session={token}"}).status_code == 401
    assert token.encode() not in db.execute("SELECT token_sha256 FROM auth_sessions").fetchone()[0]


def test_wrong_password_and_unknown_login_look_the_same(client):
    a, b = log_in(client, "nope"), log_in(client, "nope", "ghost")
    assert a.status_code == b.status_code == 401
    assert a.json()["error"]["message"] == b.json()["error"]["message"]


def test_state_change_needs_csrf_token_and_origin(client):
    csrf = log_in(client).json()["csrf_token"]
    assert client.delete(URL).status_code == 403
    assert client.delete(URL, headers={"x-csrf-token": "zażółć".encode()}).status_code == 403
    assert client.delete(URL, headers={"x-csrf-token": csrf, "origin": "https://evil.example"}).status_code == 403
    assert client.get(URL).status_code == 200


def test_login_from_other_origin_is_refused(client):
    r = client.post(URL, json={"login": "owner", "password": PASSWORD}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_expired_session(client, db):
    log_in(client)
    db.execute("UPDATE auth_sessions SET expires_at = now()")
    assert client.get(URL).status_code == 401


def test_too_many_failures(client):
    for _ in range(10):
        assert log_in(client, "nope").status_code == 401
    assert log_in(client).status_code == 429


def test_errors_never_echo_the_password(client):
    r = client.post(URL, json={"login": "", "password": "s3cret-value"})
    assert r.status_code == 422
    assert "s3cret-value" not in r.text
    assert r.json()["error"]["correlation_id"] == r.headers["x-correlation-id"]


def test_attempted_login_is_not_audited_in_clear(client, db):
    log_in(client, "x", "MyPasswordTypedHere")
    assert "MyPassword" not in str(db.execute("SELECT * FROM audit_log").fetchall())


def test_ready_reports_missing_worker(client, db):
    r = client.get("/api/v1/health/ready")
    assert r.status_code == 503
    assert r.json() == {"status": "degraded", "database": True, "worker": False}
    db.execute("INSERT INTO worker_heartbeats (worker) VALUES ('w')")
    assert client.get("/api/v1/health/ready").status_code == 200


def test_unknown_path_uses_the_error_shape(client):
    assert client.get("/api/v1/nope").json()["error"]["code"] == "not_found"
