import json

import pytest
import requests
from fastapi.testclient import TestClient

from backend.services.qa_llm_gateway import app as gateway

client = TestClient(gateway.app)


def ollama_response(status: int = 200, text: str = "") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps({"response": text}).encode()
    return response


@pytest.fixture
def ollama(monkeypatch):
    calls = []
    answers = []

    def post(url, json, timeout):
        calls.append({"url": url, **json})
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(gateway.requests, "post", post)
    post.calls, post.answers = calls, answers
    return post


def generate(**fields):
    return client.post("/generate", json={"prompt": "Login", **fields})


def test_health():
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["ollama_circuit"] == "CLOSED"


def test_generate_normalizes_test_cases(ollama):
    ollama.answers.append(ollama_response(text=json.dumps({
        "summary": " Two  cases ",
        "test_cases": [{"title": "Valid login", "steps": ["Open page"], "expected_result": "Dashboard"}, "Bad password"],
    })))

    response = generate(provider="ollama", model_name="mistral")

    assert response.status_code == 200
    output = response.json()["normalized_output"]
    assert output["summary"] == "Two cases"
    assert [case["title"] for case in output["test_cases"]] == ["Valid login", "Bad password"]
    assert (output["provider"], output["model_name"]) == ("ollama", "mistral")
    assert ollama.calls[0]["model"] == "mistral"
    assert ollama.calls[0]["url"].endswith("/api/generate")
    assert "Input: Login" in ollama.calls[0]["prompt"]


def test_generate_uses_default_provider_and_model(ollama):
    ollama.answers.append(ollama_response(text='{"summary": "ok"}'))
    assert generate().status_code == 200
    assert ollama.calls[0]["model"] == gateway.DEFAULT_OLLAMA_MODEL


def test_generate_renders_objects_as_text(ollama):
    ollama.answers.append(ollama_response(text=json.dumps({
        "priority_matrix": [{"area": "checkout", "priority": "high"}, "search"],
        "key_defects": [{"id": "BUG-1", "severity": "critical", "summary": "Crash"}, {"severity": "low"}],
        "pass_fail_blocked": {"passed": "8", "failed": None, "blocked": "many"},
    })))
    output = generate(task_type="test_report").json()["normalized_output"]
    assert output["priority_matrix"] == ["checkout (high)", "search"]
    assert output["key_defects"] == ["BUG-1 Crash (critical)"]
    assert output["pass_fail_blocked"] == {"passed": 8, "failed": 0, "blocked": 0}


@pytest.mark.parametrize("provider", ["openai", "stub", "unknown"])
def test_unsupported_provider_is_rejected(ollama, provider):
    response = generate(provider=provider)
    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "unsupported_provider"
    assert ollama.calls == []


@pytest.mark.parametrize("text", ["", "Sorry, I cannot help", '["a list"]', "{}", '{"unrelated": 1}'])
def test_unusable_model_output_is_an_error(ollama, text):
    ollama.answers.append(ollama_response(text=text))
    assert generate().status_code == 502


def test_server_error_is_retried(ollama):
    ollama.answers.extend([ollama_response(503), ollama_response(text='{"summary": "ok"}')])
    assert generate().status_code == 200
    assert len(ollama.calls) == 2


def test_missing_model_is_not_retried(ollama):
    ollama.answers.append(ollama_response(404))
    response = generate()
    assert response.status_code == 502
    assert "404" in response.json()["detail"]
    assert len(ollama.calls) == 1


def test_timeout_is_not_retried(ollama):
    ollama.answers.append(requests.ReadTimeout("slow"))
    assert generate().status_code == 504
    assert len(ollama.calls) == 1


def test_circuit_opens_after_repeated_failures(ollama):
    ollama.answers.append(requests.ConnectionError("down"))
    assert generate().status_code == 502
    assert generate().status_code == 503
    assert len(ollama.calls) == 3
