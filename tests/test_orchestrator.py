import json

import pytest
import requests

from backend.services.qa_orchestrator import app as orchestrator
from backend.services.qa_orchestrator import clients, handlers, runtime
from backend.services.qa_orchestrator.builders import build_task_prompt, text_lists
from backend.services.qa_result_service.app import _validate_artifact
from backend.shared.grounding import find_unverified

ARTIFACT_TYPES = {
    "test_case_generation": "qa_test_case_bundle",
    "requirements_analysis": "qa_requirement_analysis",
    "manual_test_case_review": "qa_test_case_review_report",
    "test_plan": "qa_test_plan",
    "test_report": "qa_test_report",
    "release_readiness": "qa_release_readiness_report",
}


def http_response(status: int, body: dict) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


@pytest.fixture
def services(monkeypatch):
    """Fake HTTP services: answers by URL suffix, records requests."""
    answers = {
        "/generate": (200, {"raw_output": {}, "normalized_output": {}}),
        "/api/knowledge/search": (200, {"results": []}),
        "/api/domains/context-search": (200, {"items": []}),
        "/internal/results": (200, {}),
    }
    calls = {}

    def post(url, json, timeout):
        path = "/" + url.split("/", 3)[3]
        calls[path] = json
        status, body = answers[path]
        return http_response(status, body)

    monkeypatch.setattr(clients.requests, "post", post)
    post.answers, post.calls = answers, calls
    return post


def model_output(services, **output):
    services.answers["/generate"] = (200, {
        "raw_output": output,
        "normalized_output": {"provider": "ollama", "model_name": "llama3", **output},
    })


def make_event(task_type="test_case_generation", **fields):
    return {
        "task_id": "task-1",
        "task_type": task_type,
        "model_provider": "ollama",
        "model_name": "llama3",
        "input": {"title": "Checkout", "requirement_text": "User pays by card"},
        **fields,
    }


def run(event) -> dict:
    """Run the handler and pass its artifact through the result service schema."""
    return _validate_artifact(orchestrator.get_task_handler(event["task_type"])(event)["artifact"])


def test_model_output_reaches_the_artifact(services):
    model_output(services, summary="From the model", test_cases=[{"id": "TC-9", "title": "Pay by card"}])
    artifact = run(make_event())
    assert artifact["summary"] == "From the model"
    assert [case["id"] for case in artifact["test_cases"]] == ["TC-9"]
    assert artifact["generated_by"]["provider"] == "ollama"
    assert artifact["fallback"] is False
    assert services.calls["/generate"]["provider"] == "ollama"


@pytest.mark.parametrize("task_type", ARTIFACT_TYPES)
def test_gateway_failure_is_visible_in_the_stored_artifact(services, task_type):
    services.answers["/generate"] = (400, {"detail": {"error": "unsupported_provider"}})
    artifact = run(make_event(task_type))
    assert artifact["artifact_type"] == ARTIFACT_TYPES[task_type]
    assert artifact["fallback"] is True
    assert "HTTP 400" in artifact["fallback_reason"]
    assert "unsupported_provider" in artifact["fallback_reason"]
    assert artifact["generated_by"]["provider"] == "fallback"


def test_empty_test_cases_are_a_fallback(services):
    model_output(services, summary="Nothing to test")
    artifact = run(make_event())
    assert artifact["fallback"] is True
    assert artifact["fallback_reason"] == "empty_test_cases"
    assert len(artifact["test_cases"]) == 3


def test_empty_report_does_not_claim_passed_tests(services):
    model_output(services, summary="")
    artifact = run(make_event("test_report", input={"executed_tests": ["login", "deposit"]}))
    assert artifact["fallback"] is True
    assert artifact["pass_fail_blocked"] == {"passed": 0, "failed": 0, "blocked": 0}


@pytest.mark.parametrize("task_type", ["requirements_analysis", "test_plan", "test_report"])
def test_risk_severity_is_rendered_once(services, task_type):
    model_output(services, summary="ok", risks=[{"title": "Outage", "severity": "high", "description": "No failover"}])
    assert run(make_event(task_type))["risks"] == ["Outage (high): No failover"]


def test_domain_context_is_used_in_prompt_and_kept_in_artifact(services):
    model_output(services, summary="ok")
    services.answers["/api/domains/context-search"] = (200, {"items": [
        {"context_file_id": "ctx-1", "chunk_id": "c-1", "chunk_index": 0, "title": "Limits", "content": "Five per day"},
    ]})
    artifact = run(make_event("requirements_analysis", domain_id="dom-1"))
    assert "Five per day" in services.calls["/generate"]["prompt"]
    assert artifact["domain_id"] == "dom-1"
    assert artifact["used_context"][0]["context_file_id"] == "ctx-1"


def test_knowledge_search_results_reach_the_prompt(services):
    model_output(services, summary="ok")
    services.answers["/api/knowledge/search"] = (200, {"results": [{"title": "KB", "content": "Refund rules"}]})
    run(make_event("requirements_analysis"))
    assert "Refund rules" in services.calls["/generate"]["prompt"]


def test_prompt_accepts_story_fields():
    prompt = build_task_prompt({"story_title": "Restore", "story_description": "After reinstall"}, {}, [])
    assert "TITLE:\nRestore" in prompt
    assert "REQUIREMENT TEXT:\nAfter reinstall" in prompt


@pytest.fixture
def statuses(monkeypatch):
    published = []
    monkeypatch.setattr(orchestrator.runtime, "claim_task", lambda task_id: task_id == "task-1")
    monkeypatch.setattr(
        orchestrator.runtime, "publish_status", lambda task_id, state, topic, extra: published.append((state, extra))
    )
    return published


def test_completed_event_reports_fallback(services, statuses):
    services.answers["/generate"] = (502, {"detail": "down"})
    orchestrator.process_task_event(make_event())
    state, extra = statuses[-1]
    assert state == "completed"
    assert extra["fallback"] is True
    assert "down" in extra["fallback_reason"]


def test_failure_to_store_the_result_fails_the_task(services, statuses):
    services.answers["/internal/results"] = (500, {})
    orchestrator.process_task_event(make_event())
    assert [state for state, _ in statuses] == ["running", "failed"]


class Message:
    offset = 0

    def __init__(self, value):
        self.value = value


def make_runtime(process):
    return runtime.OrchestratorRuntime(
        kafka_bootstrap_servers="kafka:9092",
        consumer_group="group",
        task_created_topic="created",
        task_status_topic="status",
        database_url="",
        process_task_event=process,
    )


def test_consumer_loop_survives_errors(monkeypatch):
    processed = []

    def process(event):
        processed.append(event["task_id"])
        if event["task_id"] == "bad":
            raise RuntimeError("boom")
        worker.stop_event.set()

    class Consumer(list):
        def close(self):
            pass

    worker = make_runtime(process)
    worker.producer = object()
    attempts = [ConnectionError("no brokers"), Consumer([Message(None), Message({"task_id": "bad"})]), Consumer([Message({"task_id": "good"})])]

    def create_consumer():
        attempt = attempts.pop(0)
        if isinstance(attempt, Exception):
            raise attempt
        return attempt

    recoveries = []
    monkeypatch.setattr(worker, "create_consumer", create_consumer)
    monkeypatch.setattr(worker, "recover_tasks", lambda: recoveries.append(list(processed)))
    monkeypatch.setattr(runtime, "CONSUMER_RETRY_SECONDS", 0)
    worker.consume_loop()
    assert processed == ["bad", "good"]
    # The state of the task "bad" could not be saved, so the database is asked again for unfinished tasks.
    assert recoveries == [[], ["bad"]]


def test_restart_of_the_gateway_costs_no_answer(monkeypatch):
    calls = []

    def post(url, **options):
        calls.append(url)
        if len(calls) < 4:
            raise requests.ConnectionError("refused")
        return http_response(200, {"normalized_output": {"summary": "S"}})

    monkeypatch.setattr(clients.requests, "post", post)
    assert clients.call_llm_gateway(make_event())["normalized_output"] == {"summary": "S"}
    assert len(calls) == 4


def test_a_slow_or_failed_answer_is_not_generated_again(monkeypatch):
    for error in (requests.ReadTimeout("slow"), http_response(504, {"detail": "Ollama timed out"})):
        calls = []

        def post(url, **options):
            calls.append(url)
            if isinstance(error, Exception):
                raise error
            return error

        monkeypatch.setattr(clients.requests, "post", post)
        assert clients.call_llm_gateway(make_event())["normalized_output"]["fallback"] is True
        assert len(calls) == 1


def test_cancelled_task_is_skipped(services, statuses, monkeypatch):
    orchestrator.process_task_event({**make_event(), "task_id": "task-cancelled"})
    assert statuses == []
    assert "/generate" not in services.calls


def test_tasks_left_by_a_crash_are_queued_again(db, monkeypatch):
    worker = make_runtime(lambda event: None)
    worker.get_conn = db
    sent = []

    class Producer:
        def send(self, topic, key, value):
            sent.append((topic, key, value))

        def flush(self):
            pass

    worker.producer = Producer()
    db.answer("attempts >= %s", [("task-stuck",)])
    db.answer("select distinct on", [("task-1", {"task_id": "task-1"})])
    worker.recover_tasks()
    assert ("created", "task-1", {"task_id": "task-1"}) in sent
    assert [(key, value["state"]) for topic, key, value in sent if topic == "qa.agent.task.failed"] == [("task-stuck", "failed")]


def test_state_of_a_cancelled_task_is_not_overwritten(db):
    worker = make_runtime(lambda event: None)
    worker.get_conn = db
    db.rowcount = 0
    worker.publish_status("task-1", "completed", "topic")
    assert db.executed("insert into task_events") == []


def test_best_fragments_of_both_sources_are_used(services):
    model_output(services, summary="ok")
    services.answers["/api/domains/context-search"] = (200, {"items": [
        {"context_file_id": "a", "title": "A", "content": "far", "score": 1.0},
        {"context_file_id": "b", "title": "B", "content": "near", "score": 5.0},
    ]})
    services.answers["/api/knowledge/search"] = (200, {"results": [
        {"document_id": "c", "title": "C", "content": "nearest", "score": 9.0},
    ]})
    artifact = run(make_event("requirements_analysis", domain_id="dom-1"))
    assert [item["context_file_id"] for item in artifact["used_context"]] == ["c", "b", "a"]


def test_knowledge_that_does_not_fit_the_model_is_left_out(services, monkeypatch):
    model_output(services, summary="ok")
    monkeypatch.setattr(handlers, "PROMPT_BUDGET", 400)
    services.answers["/api/domains/context-search"] = (200, {"items": [
        {"context_file_id": name, "title": name, "content": "limit " * 100, "score": 5.0} for name in ("a", "b", "c")
    ]})
    artifact = run(make_event("requirements_analysis", domain_id="dom-1"))
    assert [item["context_file_id"] for item in artifact["used_context"]] == ["a", "b"]


@pytest.mark.parametrize("value, event", [(b'{"a": 1}', {"a": 1}), (b"not json", None), (b"\xff", None), (None, None)])
def test_decode_event(value, event):
    assert runtime._decode_event(value) == event


def test_unknown_task_type_uses_generic_handler():
    assert orchestrator.get_task_handler("something") is handlers.handle_generic_task


@pytest.mark.parametrize("task_type", ARTIFACT_TYPES)
def test_every_task_type_uses_domain_and_shared_knowledge(services, task_type):
    model_output(services, summary="ok", test_cases=[{"title": "Pay"}])
    services.answers["/api/domains/context-search"] = (200, {"items": [
        {"context_file_id": "ctx-1", "chunk_id": "c-1", "chunk_index": 0, "title": "Limits", "content": "Five per day"},
    ]})
    services.answers["/api/knowledge/search"] = (200, {"results": [
        {"document_id": "doc-1", "chunk_id": "c-2", "chunk_index": 1, "title": "Glossary", "content": "Refund rules"},
    ]})
    artifact = run(make_event(task_type, domain_id="dom-1", domain={
        "name": "Payments", "business_scope": "Chip packs", "prompt_policy": {"instructions": "Check both platforms"},
    }))
    prompt = services.calls["/generate"]["prompt"]
    for text in ("Payments", "Chip packs", "Check both platforms", "User pays by card", "Five per day", "Refund rules"):
        assert text in prompt
    assert [item["context_file_id"] for item in artifact["used_context"]] == ["ctx-1", "doc-1"]
    assert artifact["domain_id"] == "dom-1"


def test_knowledge_search_has_no_invented_service_name(services):
    run(make_event())
    assert services.calls["/api/knowledge/search"]["service_name"] is None


def test_manual_selection_excludes_shared_knowledge(services):
    run(make_event(domain_id="dom-1", context_scope="manual_selection", selected_context_ids=["ctx-1"]))
    assert services.calls["/api/domains/context-search"]["selected_context_ids"] == ["ctx-1"]
    assert "/api/knowledge/search" not in services.calls


@pytest.mark.parametrize("value, limit", [(3, 3), (500, 20), ("many", 5), (None, 5)])
def test_retrieval_policy_limits_the_context(services, value, limit):
    run(make_event(domain_id="dom-1", domain={"retrieval_policy": {"max_chunks": value}}))
    assert services.calls["/api/domains/context-search"]["limit"] == limit


def test_entered_test_counts_win_over_the_model(services):
    model_output(services, summary="ok", pass_fail_blocked={"passed": 1, "failed": 9, "blocked": 5})
    artifact = run(make_event("test_report", input={"observed_results": {"passed": 41, "failed": 4}}))
    assert artifact["pass_fail_blocked"] == {"passed": 41, "failed": 4, "blocked": 0}


@pytest.mark.parametrize("score, health", [(85, "green"), (60, "yellow"), (20, "red")])
def test_requirement_readiness_comes_from_the_model(services, score, health):
    model_output(services, summary="ok", readiness_score=score, qa_priority="high")
    artifact = run(make_event("requirements_analysis"))
    assert (artifact["readiness_score"], artifact["qa_health"], artifact["qa_priority"]) == (score, health, "high")


def test_entered_facts_win_over_the_model_in_a_report(services):
    model_output(
        services, summary="ok", tested_scope=["Glossary"], not_tested_scope=["Limits"], key_defects=["Two defects"],
        signoff_status="ready",
    )
    artifact = run(make_event("test_report", input={
        "executed_scope": ["Card purchase"], "open_defects": ["BUG-17 High: double credit"],
    }))
    assert artifact["tested_scope"] == ["Card purchase"]
    assert artifact["not_tested_scope"] == []
    assert artifact["key_defects"] == ["BUG-17 High: double credit"]
    assert artifact["signoff_status"] == "not_ready"


@pytest.mark.parametrize("defect, decision", [("BUG-1 critical: crash", "not_ready"), ("BUG-2 low: typo", "ready")])
def test_open_high_defect_blocks_the_release(services, defect, decision):
    model_output(services, summary="ok", release_decision="ready", decision_reasoning=["All passed"])
    artifact = run(make_event("release_readiness", input={"open_defects": [defect]}))
    assert artifact["release_decision"] == decision
    assert artifact["decision_reasoning"][-1] == "All passed"


def test_failed_model_makes_no_release_decision(services):
    services.answers["/generate"] = (502, {"detail": "down"})
    assert run(make_event("release_readiness"))["release_decision"] == "pending"


def test_a_point_is_reported_in_one_field_only():
    lists = text_lists({"questions": ["Is there a limit?", "Who pays?"], "gaps": ["is there a limit?", "Refund"]}, "questions", "gaps")
    assert lists == {"questions": ["Is there a limit?", "Who pays?"], "gaps": ["Refund"]}


@pytest.mark.parametrize("task_type, answer, unverified", [
    ("release_readiness", "Fix PAY-812 and LOB-78. 118 of 128 tests passed, 97% pass", ["LOB-78", "97"]),
    ("test_case_generation", "TC-001: pay 501 EUR, see PAY-812", []),
    ("test_plan", "90% passing rate, 95 % of P1, 100% executed, 118 tests, 3 days", ["90%", "95%"]),
])
def test_invented_keys_and_numbers_are_named(task_type, answer, unverified):
    sources = [{"open_defects": ["PAY-812 high: credited twice"], "observed_results": {"passed": 118, "failed": 10}}, None]
    assert find_unverified(task_type, {"summary": answer, "fallback_reason": "ABC-1"}, sources) == unverified


def test_tasks_wait_for_a_restart_of_ollama(services, monkeypatch):
    model_output(services, summary="ok")
    states = [False, False, True]
    monkeypatch.setattr(clients.requests, "get", lambda url, timeout: http_response(200, {"reachable": states.pop(0)}))
    assert run(make_event("test_plan"))["fallback"] is False
    assert states == []
    # An external model needs no Ollama.
    assert run(make_event("test_plan", model_provider="openai"))["fallback"] is False


def test_the_pause_of_the_gateway_costs_no_answer(monkeypatch):
    answers = [http_response(503, {"detail": "circuit is open"}), http_response(200, {"normalized_output": {"summary": "S"}})]
    monkeypatch.setattr(clients.requests, "post", lambda url, **options: answers.pop(0))
    monkeypatch.setattr(clients.requests, "get", lambda url, timeout: http_response(200, {"reachable": True}))
    assert clients.call_llm_gateway(make_event())["normalized_output"] == {"summary": "S"}


def test_an_idle_service_looks_for_tasks_that_were_never_queued(monkeypatch):
    worker = make_runtime(lambda event: None)
    monkeypatch.setattr(runtime, "IDLE_CHECK_SECONDS", 0)
    monkeypatch.setattr(worker, "recover_tasks", worker.stop_event.set)
    worker.stop_event.wait = lambda seconds: pytest.fail("no error expected")
    idle = iter(range(100))

    class Consumer:
        def __iter__(self):
            next(idle)
            return iter([])

    worker._consume(Consumer())
    assert worker.stop_event.is_set()


def test_a_stored_result_is_not_turned_into_a_failure(db):
    worker = make_runtime(lambda event: None)
    worker.get_conn = db
    worker.publish_status("task-1", "failed", "topic")
    assert db.executed("state in ('running', %s)") == [("failed", True, "task-1", "failed")]


@pytest.mark.parametrize("defect, status", [
    ("BUG-17 критический: двойное списание", "not_ready"), ("BUG-17 (высокая): двойное списание", "not_ready"),
    ("BUG-17 Блокер", "not_ready"), ("BUG-17 критична: подвійне списання", "not_ready"), ("BUG-17 high: charged twice", "not_ready"),
    ("BUG-21 низкий: иконка", "ready"), ("BUG-22 low: высота кнопки", "ready"),
])
def test_an_open_severe_defect_blocks_the_release_in_any_language(services, defect, status):
    model_output(services, summary="Всё хорошо", signoff_status="ready", release_decision="ready")
    event = {"input": {"title": "Релиз", "open_defects": [defect]}}
    assert run(make_event("test_report", **event))["signoff_status"] == status
    assert run(make_event("release_readiness", **event))["release_decision"] == status


@pytest.mark.parametrize("fields, status", [
    ({"open_defects": ["CAB-41 low: опечатка в подсказке"]}, "caution"),
    ({"open_defects": ["CAB-41 низкий: опечатка", "CAB-42 medium: slow list"]}, "caution"),
    ({"open_defects": ["CAB-41: опечатка в подсказке"]}, "not_ready"),
    ({"open_defects": ["CAB-41 low: опечатка"], "notes": "Есть критический дефект в оплате"}, "not_ready"),
    ({"open_defects": []}, "not_ready"),
])
def test_minor_defects_alone_do_not_stop_the_release(services, fields, status):
    model_output(services, summary="Нельзя", signoff_status="not_ready", release_decision="not_ready")
    event = {"input": {"title": "Релиз", **fields}}
    assert run(make_event("test_report", **event))["signoff_status"] == status
    assert run(make_event("release_readiness", **event))["release_decision"] == status
    told = "SEVERITY OF OPEN DEFECTS" in clients.build_task_prompt({**event["input"], **clients.severity_note(make_event("release_readiness", **event))}, {}, [])
    assert told == (status == "caution")


def test_the_text_does_not_contradict_the_decision_about_minor_defects(services):
    model_output(
        services, summary="Релиз не готов к выпуску", release_decision="caution",
        decision_reasoning=["Есть критический дефект CAB-41", "Прошло 64 теста"],
        must_fix_before_release=["CAB-41: опечатка в подсказке", "Проверить экспорт"], acceptable_known_issues=[],
    )
    event = {"input": {"title": "Релиз", "open_defects": ["CAB-41 low: опечатка в подсказке"]}}
    artifact = run(make_event("release_readiness", **event))
    assert artifact["release_decision"] == "caution"
    assert artifact["summary"].startswith("Выпуск возможен с осторожностью")
    assert artifact["decision_reasoning"] == ["Все открытые дефекты мелкие или средние, сами по себе они выпуск не останавливают", "Прошло 64 теста"]
    assert artifact["must_fix_before_release"] == ["Проверить экспорт"]
    assert artifact["acceptable_known_issues"] == ["CAB-41: опечатка в подсказке"]


@pytest.mark.parametrize("fields, counts", [
    ({"observed_results": {"passed": 10}}, (10, 0, 0)),
    ({"notes": "118 cases passed, 2 failed"}, (118, 2, 0)),
    ({}, (0, 0, 0)),
])
def test_the_model_does_not_add_numbers_to_the_report(services, fields, counts):
    model_output(services, summary="Tested", pass_fail_blocked={"passed": 118, "failed": 2, "blocked": 3})
    result = run(make_event("test_report", input={"title": "Shop", **fields}))["pass_fail_blocked"]
    assert (result["passed"], result["failed"], result["blocked"]) == counts
