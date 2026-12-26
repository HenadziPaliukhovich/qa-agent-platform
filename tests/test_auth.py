import pytest
from fastapi.testclient import TestClient

from backend.services.qa_task_api import app as task_api
from backend.services.qa_task_api import auth, limits, reset_password

PASSWORD = "correct horse 42"
MEMBER = {
    "user_id": "user-2", "username": "bob", "display_name": "Bob", "role": "member", "must_change_password": False,
    "csrf_token": "csrf", "token_hash": "hash",
}


@pytest.fixture
def anonymous(db, monkeypatch):
    monkeypatch.setattr(task_api, "get_conn", db)
    monkeypatch.setattr(auth.db, "get_conn", db)
    return TestClient(task_api.app)


@pytest.fixture
def sign_in(anonymous, monkeypatch):
    def as_user(**fields):
        monkeypatch.setattr(auth, "_find_session", lambda token: {**MEMBER, **fields})
        anonymous.cookies.set(auth.SESSION_COOKIE, "session")
        anonymous.headers["X-CSRF-Token"] = "csrf"
        return anonymous
    return as_user


def code(response):
    return response.json()["detail"]["error"]["code"]


def log_in(client, db, failures=(0, 0, 0), password=PASSWORD):
    db.answer("from login_failures", [failures])
    db.answer("insert into login_failures", [(1,)])
    db.answer("password_hash from users", [("user-1", "ann", "Ann", "lead", False, auth.hash_password(PASSWORD))])
    return client.post("/api/auth/login", json={"username": "Ann", "password": password})


def test_password_hashes_are_salted():
    first, second = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
    assert first != second and PASSWORD not in first
    assert auth.verify_password(PASSWORD, first)
    assert not auth.verify_password(PASSWORD + " ", first)
    assert not auth.verify_password(PASSWORD, "damaged")


def test_login_starts_a_session(anonymous, db):
    response = log_in(anonymous, db)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    token = response.cookies[auth.SESSION_COOKIE]
    stored = db.executed("insert into sessions")[0]
    assert token not in stored and auth._hash_token(token) == stored[0]
    assert response.json()["csrf_token"] == stored[2]
    assert db.executed("delete from login_failures")


def test_wrong_password_stays_counted(anonymous, db):
    response = log_in(anonymous, db, password="wrong")
    assert (response.status_code, code(response)) == (401, "invalid_credentials")
    assert db.executed("insert into login_failures") and not db.executed("delete from login_failures")


def test_unknown_user_gets_the_same_answer(anonymous, db):
    db.answer("from login_failures", [(0, 0, 0)])
    db.answer("insert into login_failures", [(1,)])
    response = anonymous.post("/api/auth/login", json={"username": "nobody", "password": PASSWORD})
    assert (response.status_code, code(response)) == (401, "invalid_credentials")


@pytest.mark.parametrize("failures", [
    (auth.MAX_FAILURES, 10, 10), (0, auth.MAX_FAILURES_PER_ADDRESS, 0), (0, 0, auth.MAX_FAILURES_PER_USER),
])
def test_login_is_throttled_even_with_the_right_password(anonymous, db, failures):
    response = log_in(anonymous, db, failures)
    assert (response.status_code, code(response)) == (429, "too_many_attempts")
    assert not db.executed("insert into sessions")


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/tasks"), ("POST", "/api/tasks"), ("GET", "/api/domains"), ("GET", "/api/knowledge/documents"),
    ("GET", "/api/tasks/task-1/events"), ("GET", "/api/tasks/task-1/export"), ("GET", "/api/users"), ("GET", "/api/models"),
    ("GET", "/openapi.json"), ("GET", "/docs"),
])
def test_everything_needs_a_login(anonymous, method, path):
    assert anonymous.request(method, path).status_code == 401


def test_every_api_route_is_covered_by_the_middleware():
    public = {"/", "/health", "/ready", "/static"}
    paths = {route.path for route in task_api.app.routes if hasattr(route, "path")} - public
    assert all(path.startswith(("/api/", "/openapi.json", "/docs", "/redoc")) for path in paths), paths


def test_changes_need_the_csrf_token_and_the_same_origin(sign_in):
    client = sign_in()
    task = {"task_type": "test_plan", "input": {"title": "T"}}
    assert code(client.post("/api/tasks", json=task, headers={"X-CSRF-Token": "other"})) == "csrf_token_invalid"
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
        assert code(client.post("/api/tasks", json=task, headers=headers)) == "foreign_origin"


def test_login_from_another_site_is_refused(anonymous):
    response = anonymous.post(
        "/api/auth/login", json={"username": "a", "password": "b"}, headers={"Origin": "https://evil.example"},
    )
    assert code(response) == "foreign_origin"


def test_temporary_password_must_be_changed_first(sign_in):
    client = sign_in(must_change_password=True)
    assert code(client.get("/api/tasks")) == "password_change_required"
    assert client.get("/api/auth/me").json()["user"]["must_change_password"] is True


@pytest.mark.parametrize("password", ["short", "aaaaaaaaaaaa", "bob-the-tester"])
def test_weak_password_is_refused(sign_in, db, password):
    db.answer("from login_failures", [(0, 0, 0)])
    db.answer("insert into login_failures", [(1,)])
    db.answer("select password_hash", [(auth.hash_password(PASSWORD),)])
    response = sign_in().post("/api/auth/password", json={"current_password": PASSWORD, "new_password": password})
    assert code(response) == "weak_password"
    assert not db.executed("update users")


def test_password_change_ends_other_sessions(sign_in, db):
    db.answer("from login_failures", [(0, 0, 0)])
    db.answer("insert into login_failures", [(1,)])
    db.answer("select password_hash", [(auth.hash_password(PASSWORD),)])
    response = sign_in().post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "another-long-one"})
    assert response.status_code == 200
    assert db.executed("delete from sessions where user_id") == [("user-2",)]
    assert auth.verify_password("another-long-one", db.executed("update users set password_hash")[0][0])


@pytest.mark.parametrize("method, path, body", [
    ("GET", "/api/users", None), ("POST", "/api/users", {"username": "eve"}), ("PATCH", "/api/users/user-1", {"role": "lead"}),
    ("POST", "/api/users/user-1/reset-password", None), ("POST", "/api/tasks/task-1/approval", {"version": 1}),
])
def test_members_cannot_do_the_work_of_a_lead(sign_in, method, path, body):
    response = sign_in().request(method, path, json=body)
    assert (response.status_code, code(response)) == (403, "lead_required")


def test_lead_cannot_lock_themselves_out(sign_in):
    client = sign_in(role="lead", user_id="user-1")
    for change in ({"role": "member"}, {"active": False}):
        assert code(client.patch("/api/users/user-1", json=change)) == "own_access"


def test_first_user_is_created_once(db, monkeypatch):
    monkeypatch.setattr(auth.db, "get_conn", db)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    db.answer("select count(*) from users", [(0,)], [(1,)])
    auth.create_first_user()
    auth.create_first_user()
    created = db.executed("insert into users")
    assert len(created) == 1 and created[0][4] == "lead" and PASSWORD not in created[0]


def test_large_requests_are_refused(sign_in):
    response = sign_in().post("/api/tasks", content=b"{" + b" " * limits.MAX_JSON_BYTES + b"}")
    assert (response.status_code, code(response)) == (413, "too_large")


def test_security_headers(anonymous):
    for path in ("/", "/api/tasks", "/static/app.css"):
        headers = anonymous.get(path).headers
        assert "script-src 'self'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
    assert anonymous.get("/api/tasks").headers["cache-control"] == "no-store"


def test_operator_can_let_a_lead_in_again(db, monkeypatch):
    monkeypatch.setattr(reset_password.db, "get_conn", db)
    assert reset_password.reset("nobody") is None
    db.answer("update users", [("user-1",)])
    password = reset_password.reset("Ann")
    assert auth.verify_password(password, db.executed("update users")[-1][0])
    assert db.executed("delete from sessions") == [("user-1",)]
