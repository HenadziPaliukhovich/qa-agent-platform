import json

import pytest
from fastapi.testclient import TestClient

from backend.services.qa_result_service import app as result_service


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(result_service, "get_conn", db)
    return TestClient(result_service.app)


def test_fallback_is_stored_and_reported_in_the_event(client, db):
    response = client.post("/internal/results", json={
        "task_id": "task-1",
        "state": "completed",
        "result": {"artifact_type": "qa_test_plan", "fallback": True, "fallback_reason": "llm_gateway_error: down"},
    })
    assert response.status_code == 200
    content = json.loads(db.executed("insert into results")[0][3])
    event = json.loads(db.executed("insert into task_events")[0][3])
    for stored in (content, event):
        assert stored["fallback"] is True
        assert stored["fallback_reason"] == "llm_gateway_error: down"


def test_failed_task_gets_an_error_artifact(client, db):
    client.post("/internal/results", json={"task_id": "task-1", "state": "failed", "error": "boom"})
    content = json.loads(db.executed("insert into results")[0][3])
    assert (content["artifact_type"], content["error_message"]) == ("qa_error", "boom")


def test_result_of_a_cancelled_task_is_not_stored(client, db):
    db.rowcount = 0
    response = client.post("/internal/results", json={
        "task_id": "task-1", "state": "completed", "result": {"artifact_type": "qa_test_plan"},
    })
    assert response.json()["status"] == "ignored"
    assert db.executed("insert into results") == []


def test_only_the_result_of_a_running_task_is_stored(client, db):
    """A repeated request must not replace the result, which somebody may have edited since then."""
    client.post("/internal/results", json={"task_id": "task-1", "state": "completed", "result": {"artifact_type": "qa_test_plan"}})
    assert db.executed("and state = 'running'")
