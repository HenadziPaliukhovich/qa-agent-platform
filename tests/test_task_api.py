import json
from datetime import datetime, timezone

import psycopg
import pytest
import requests
from fastapi.testclient import TestClient

from backend.services.qa_task_api import app as task_api
from backend.services.qa_task_api import auth

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def task_row(state, result=None):
    head = ("task-1", "p", None, "test_plan", state, False, "domain_default", [], {}, NOW, NOW, result)
    return head + (None,) * (len(task_api.TASK_COLUMNS) - len(head))


class FakeProducer:
    def __init__(self, error=None):
        self.error = error
        self.sent = []

    def send(self, topic, key, value):
        self.sent.append((topic, key, value))
        return self

    def get(self, timeout):
        if self.error:
            raise self.error


USER = {
    "user_id": "user-1", "username": "ann", "display_name": "Ann", "role": "lead", "must_change_password": False,
    "csrf_token": "csrf", "token_hash": "hash",
}


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(task_api, "get_conn", db)
    monkeypatch.setattr(auth, "_find_session", lambda token: dict(USER) if token == "session" else None)
    monkeypatch.setattr(task_api, "producer", FakeProducer())
    # Without the context manager the startup handler, which connects to Kafka, does not run.
    return TestClient(task_api.app, cookies={auth.SESSION_COOKIE: "session"}, headers={"X-CSRF-Token": "csrf"})


def create(client, **fields):
    return client.post("/api/tasks", json={"task_type": "test_plan", "input": {"title": "T"}, **fields})


def test_create_task_queues_event(client, db):
    response = create(client)
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    topic, key, event = task_api.producer.sent[0]
    assert (topic, key, event["task_id"]) == ("qa.agent.task.created", task_id, task_id)
    assert db.executed("insert into tasks")[0][0] == task_id
    assert db.executed("set state = 'failed'") == []


def assert_not_queued(response, db):
    assert response.status_code == 503
    error = response.json()["detail"]["error"]
    assert error["code"] == "task_queue_unavailable"
    task_id = error["details"]["task_id"]
    assert db.executed("set state = 'failed'") == [(task_id,)]
    assert db.executed("insert into task_events")[-1][1:3] == (task_id, "qa.agent.task.failed")


def test_send_failure_fails_the_task(client, db):
    task_api.producer.error = TimeoutError("no ack")
    assert_not_queued(create(client), db)


def test_missing_producer_fails_the_task(client, db, monkeypatch):
    monkeypatch.setattr(task_api, "producer", None)
    monkeypatch.setattr(task_api, "_create_producer", lambda: None)
    assert_not_queued(create(client), db)


def test_unsupported_task_type(client):
    assert create(client, task_type="nope").status_code == 400


def test_unknown_domain(client, db):
    response = create(client, domain_id="missing")
    assert response.status_code == 404
    assert db.executed("insert into tasks") == []


def test_list_tasks_reads_results_in_one_query(client, db, monkeypatch):
    db.answer("select count(*)", [(7,)])
    monkeypatch.setattr(task_api, "_fetch_result", lambda task_id: pytest.fail("no HTTP call per task"))
    row = task_row("completed", {"summary": "S"})
    db.answer("from tasks t", [row])
    body = client.get("/api/tasks").json()
    assert [(task["task_id"], task["result"]["summary"]) for task in body["tasks"]] == [("task-1", "S")]
    assert (body["total"], body["limit"], body["offset"]) == (7, 20, 0)


@pytest.mark.parametrize("state", ["completed", "failed"])
def test_event_stream_ends_after_terminal_state(client, db, state):
    db.answer("select state from tasks", [("running",)], [(state,)])
    db.answer(
        "from task_events",
        [("evt-1", "qa.agent.task.status", {"state": "running"}, NOW)],
        [("evt-2", f"qa.agent.task.{state}", {"state": state}, NOW)],
    )
    db.answer("select 1 from tasks", [(1,)])

    body = client.get("/api/tasks/task-1/events").text

    data = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert [item["state"] for item in data] == ["running", state]


def test_event_stream_of_unknown_task(client):
    assert client.get("/api/tasks/missing/events").status_code == 404


def test_list_tasks_filters_and_pages(client, db):
    db.answer("select count(*)", [(0,)])
    response = client.get("/api/tasks", params={
        "task_type": "test_plan", "state": "completed", "domain_id": "d'1", "fallback": "true", "limit": 500, "offset": 40,
    })
    assert response.status_code == 200
    count_params, page_params = db.executed("where t.task_type = %s and t.state = %s and t.domain_id = %s and coalesce")
    assert count_params == ["test_plan", "completed", "d'1", True]
    assert page_params == [*count_params, 100, 40]


def test_list_tasks_rejects_negative_offset(client):
    assert client.get("/api/tasks?offset=-1").status_code == 422


BUNDLE = {"artifact_type": "qa_test_case_bundle", "summary": "S", "test_cases": [{"id": "TC-1", "title": "=Pay"}]}
REQUEST = {"task_type": "test_plan", "domain_id": None, "input": {"title": "T"}, "model_name": "mistral"}


def stored_task(db, state="completed", result=None):
    db.answer("select t.state, t.input_json, r.content_json", [(state, REQUEST, result)])


@pytest.mark.parametrize("query, content_type, extension, text", [
    ("", "text/markdown", "md", "# QA test case bundle"),
    ("?format=csv", "text/csv", "csv", '"TC-1","\'=Pay"'),
])
def test_export(client, db, query, content_type, extension, text):
    stored_task(db, result=BUNDLE)
    response = client.get(f"/api/tasks/task-1/export{query}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)
    assert response.headers["content-disposition"] == f'attachment; filename="task-1.{extension}"'
    assert text in response.text


def test_csv_for_a_spreadsheet_names_its_encoding(client, db):
    stored_task(db, result=BUNDLE)
    assert client.get("/api/tasks/task-1/export?format=csv").content.startswith("\ufeff".encode())
    assert client.get("/api/tasks/task-1/export?format=jira").content.startswith(b'"Summary"')


def test_markdown_names_the_task_and_the_domain(client, db):
    stored_task(db, result={**BUNDLE, "domain_id": "dom-1"})
    db.answer("select name from domains", [("Платежи",)])
    assert "- Title: T\n- Task: task-1\n" in (text := client.get("/api/tasks/task-1/export").text)
    assert "- Domain: Платежи\n" in text


def test_csv_export_needs_test_cases(client, db):
    stored_task(db, result={"artifact_type": "qa_test_plan"})
    assert client.get("/api/tasks/task-1/export?format=csv").status_code == 400


@pytest.mark.parametrize("state, result", [("running", None), ("failed", {"artifact_type": "qa_error"})])
def test_export_of_unfinished_task(client, db, state, result):
    stored_task(db, state, result)
    assert client.get("/api/tasks/task-1/export").status_code == 409


def test_export_of_unknown_task_or_format(client):
    assert client.get("/api/tasks/missing/export").status_code == 404
    assert client.get("/api/tasks/task-1/export?format=pdf").status_code == 422


@pytest.mark.parametrize("state, result", [("failed", None), ("completed", {"fallback": True})])
def test_retry_creates_a_new_task_with_the_same_request(client, db, state, result):
    stored_task(db, state, result)
    body = client.post("/api/tasks/task-1/retry").json()
    assert body["retry_of"] == "task-1"
    assert body["task_id"] != "task-1"
    event = task_api.producer.sent[0][2]
    assert (event["task_id"], event["retry_of"]) == (body["task_id"], "task-1")
    assert (event["task_type"], event["model_name"], event["input"]) == ("test_plan", "mistral", {"title": "T"})


@pytest.mark.parametrize("state, result", [("running", None), ("completed", {"fallback": False})])
def test_retry_of_other_tasks_is_rejected(client, db, state, result):
    stored_task(db, state, result)
    assert client.post("/api/tasks/task-1/retry").status_code == 409
    assert task_api.producer.sent == []


def test_retry_of_unknown_task(client):
    assert client.post("/api/tasks/missing/retry").status_code == 404


def test_retry_with_another_model(client, db):
    stored_task(db, "failed")
    client.post("/api/tasks/task-1/retry?model_name=qwen")
    assert task_api.producer.sent[0][2]["model_name"] == "qwen"


def test_event_describes_the_domain(client, db):
    db.answer("from domains", [("dom-1", "Payments", "payments", "Chips", "active", [], NOW, NOW)])
    db.answer("from domain_profiles", [("Card purchases", {"instructions": "x"}, {"max_chunks": 3})])
    assert create(client, domain_id="dom-1").status_code == 200
    assert task_api.producer.sent[0][2]["domain"] == {
        "name": "Payments",
        "description": "Chips",
        "business_scope": "Card purchases",
        "prompt_policy": {"instructions": "x"},
        "retrieval_policy": {"max_chunks": 3},
    }


def test_failed_task_explains_the_error(client, db, monkeypatch):
    monkeypatch.setattr(task_api, "_fetch_result", lambda task_id: None)
    db.answer("payload->>'error'", [("no space",)])
    db.answer("from tasks", [task_row("failed")])
    assert client.get("/api/tasks/task-1").json()["error"] == "no space"


def test_console_is_served_without_access_for_other_sites(client):
    response = client.get("/", headers={"Origin": "http://example.com"})
    assert "QA Agent" in response.text
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("method, path, target", [
    ("GET", "/api/models", "http://127.0.0.1:8003/models"),
    ("POST", "/api/domains/d%201/context-files", "http://127.0.0.1:8005/api/domains/d%201/context-files"),
    ("DELETE", "/api/knowledge/documents/doc-1", "http://127.0.0.1:8005/api/knowledge/documents/doc-1"),
])
def test_console_requests_are_forwarded(client, monkeypatch, method, path, target):
    calls = []

    def forward(method, url, params, data, headers, timeout):
        assert headers["X-User-Id"] == "user-1"
        calls.append((method, url, list(params), data))
        response = requests.Response()
        response.status_code = 404
        response._content = b'{"detail": "nothing"}'
        return response

    monkeypatch.setattr(task_api.requests, "request", forward)
    response = client.request(method, f"{path}?q=a", content=b"{}")
    assert (response.status_code, response.json()) == (404, {"detail": "nothing"})
    assert calls == [(method, target, [("q", "a")], b"{}")]


def test_forwarding_to_a_stopped_service(client, monkeypatch):
    def forward(*args, **kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(task_api.requests, "request", forward)
    response = client.get("/api/knowledge/documents")
    assert response.status_code == 502
    assert response.json()["detail"]["error"]["code"] == "service_unavailable"


def test_ready_tells_what_is_missing(client, monkeypatch):
    monkeypatch.setattr(task_api, "queue_answers", lambda: True)
    assert client.get("/ready").json() == {"status": "ready", "problems": []}

    def no_database():
        raise OSError("refused")

    monkeypatch.setattr(task_api, "get_conn", no_database)
    monkeypatch.setattr(task_api, "queue_answers", lambda: False)
    response = client.get("/ready")
    assert (response.status_code, response.json()["problems"]) == (503, ["database", "queue"])


def test_result_fields_come_in_reading_order(client, db):
    # The order in which jsonb returns them.
    stored = {"risks": [], "scope_in": ["Shop"], "scope_out": [], "exit_criteria": ["Done"], "artifact_type": "qa_test_plan", "summary": "S"}
    db.answer("from tasks t", [task_row("completed", stored)])
    fields = list(client.get("/api/tasks/task-1").json()["result"])
    assert fields == ["artifact_type", "summary", "scope_in", "scope_out", "exit_criteria", "risks"]


def test_task_with_a_long_domain_description_is_refused(client, db):
    db.answer("from domains", [("dom-1", "Payments", "payments", "Chips", "active", [], NOW, NOW)])
    db.answer("from domain_profiles", [("Rules " * 5000, {}, {})])
    response = create(client, domain_id="dom-1")
    assert response.status_code == 413
    assert "description of the domain" in response.json()["detail"]["error"]["message"]
    assert db.executed("insert into tasks") == [] and task_api.producer.sent == []


def test_a_retry_keeps_the_changed_story(client, db):
    assert client.patch("/api/tasks/task-1", json={"story": " PAY-2  Refund "}).json()["story"] == "PAY-2 Refund"
    assert db.executed("jsonb_set(input_json, '{story}'") == [("PAY-2 Refund", "PAY-2 Refund", "task-1")]


def test_text_that_the_database_refuses_is_explained(client, monkeypatch):
    def refuse():
        raise psycopg.DataError("PostgreSQL text fields cannot contain NUL (0x00) bytes")

    monkeypatch.setattr(task_api, "get_conn", refuse)
    response = client.get("/api/tasks?q=%00")
    assert (response.status_code, response.json()["detail"]["error"]["code"]) == (400, "invalid_text")


@pytest.mark.parametrize("empty", [{}, {"title": "  ", "criteria": ["", " "]}, {"domain_id": "d1", "observed_results": {}}])
def test_a_task_without_text_is_refused(client, db, empty):
    response = create(client, input=empty)
    assert (response.status_code, response.json()["detail"]["error"]["code"]) == (422, "input_empty")
    assert task_api.producer.sent == []


def test_an_error_in_an_edited_result_names_its_field():
    with pytest.raises(task_api.ValidationError) as raised:
        task_api.ARTIFACT_ADAPTER.validate_python({**BUNDLE, "test_cases": "none"})
    assert [error["loc"] for error in raised.value.errors()] == [("qa_test_case_bundle", "test_cases")]
