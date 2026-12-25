import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend.services.qa_task_api import app as task_api

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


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


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(task_api, "get_conn", db)
    monkeypatch.setattr(task_api, "producer", FakeProducer())
    # Without the context manager the startup handler, which connects to Kafka, does not run.
    return TestClient(task_api.app)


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
    monkeypatch.setattr(task_api, "_fetch_result", lambda task_id: pytest.fail("no HTTP call per task"))
    row = ("task-1", "p", None, "test_plan", "completed", False, "domain_default", [], {}, NOW, NOW, {"summary": "S"})
    db.answer("from tasks t", [row])
    tasks = client.get("/api/tasks").json()["tasks"]
    assert [(task["task_id"], task["result"]["summary"]) for task in tasks] == [("task-1", "S")]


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
