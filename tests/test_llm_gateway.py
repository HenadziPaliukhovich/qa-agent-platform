import io
import json

import pytest
import requests
from fastapi.testclient import TestClient

from backend.services.qa_llm_gateway import app as gateway
from backend.services.qa_llm_gateway.prompts import TASKS, build_prompt

client = TestClient(gateway.app)


def streamed_response(status: int, lines: list[str]) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.raw = io.BytesIO("\n".join(lines).encode())
    return response


def ollama_response(status: int = 200, text: str = "") -> requests.Response:
    half = len(text) // 2
    parts = [{"response": text[:half]}, {"response": text[half:]}, {"response": "", "done": True, "done_reason": "stop"}]
    return streamed_response(status, [json.dumps(part) for part in parts])


@pytest.fixture
def ollama(monkeypatch):
    calls = []
    answers = []

    def post(url, json, timeout, stream, headers=None):
        assert stream
        calls.append({"url": url, "headers": headers, **json})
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


def test_answer_schema_of_the_task_type_is_enforced(ollama):
    ollama.answers.append(ollama_response(text='{"summary": "ok"}'))
    generate(task_type="release_readiness")
    call = ollama.calls[0]
    assert call["format"]["properties"]["release_decision"]["enum"] == ["ready", "caution", "not_ready"]
    assert "release_decision" in call["prompt"]
    assert call["options"]["num_ctx"] == gateway.OLLAMA_NUM_CTX


@pytest.mark.parametrize("task_type", TASKS)
def test_every_answer_field_survives_normalization(task_type):
    fields = TASKS[task_type]["schema"]["properties"]
    assert set(fields) <= set(gateway._normalize_payload({"summary": "ok", "readiness_score": 70}, "ollama", "m"))


def test_missing_model_is_explained(ollama):
    ollama.answers.append(ollama_response(404))
    assert "ollama pull mistral" in generate(model_name="mistral").json()["detail"]


def test_models_reports_installed_models(monkeypatch):
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({"models": [{"name": "llama3:latest"}, {"name": "a:1b"}]}).encode()
    monkeypatch.setattr(gateway.requests, "get", lambda url, timeout: response)
    monkeypatch.setattr(gateway, "DEFAULT_OLLAMA_MODEL", "llama3")
    body = client.get("/models").json()
    assert (body["reachable"], body["models"], body["default_model_installed"]) == (True, ["a:1b", "llama3"], True)


def test_models_reports_that_ollama_is_down(monkeypatch):
    def get(url, timeout):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(gateway.requests, "get", get)
    body = client.get("/models").json()
    assert (body["reachable"], body["models"], body["default_model_installed"]) == (False, [], False)


def test_risks_are_asked_with_a_description():
    risk = TASKS["test_plan"]["schema"]["properties"]["risks"]["items"]
    assert risk["required"] == ["title", "severity", "description"]


def test_prompt_of_a_russian_task_ends_in_russian():
    assert "Пиши только по-русски" in build_prompt("test_plan", "TITLE:\nОплата картой").splitlines()[-2]


@pytest.mark.parametrize("text, language", [
    ("Игрок платит картой через PayHub", "Russian"),
    ("Гравець платить карткою і отримує фішки", "Ukrainian"),
    ("Player pays by card", "English"),
    ("Spieler zahlt mit Karte für Chips", "the language of the title and the requirement above"),
])
def test_prompt_names_the_answer_language(text, language):
    prompt = build_prompt("test_plan", f"TITLE:\n{text}\n\nADDITIONAL DOMAIN CONTEXT:\nEnglish rules, правила")
    assert prompt.endswith(f"in {language}.")


def test_a_cancelled_answer_stops_reading_the_model(ollama, monkeypatch):
    read = []

    class Raw(io.BytesIO):
        def stream(self, chunk_size, decode_content):
            for number in range(5):
                read.append(number)
                if number == 1:
                    assert client.get("/progress/task-1").json() == {"words": 1}
                    assert client.post("/cancel/task-1").json() == {"cancelled": True}
                yield json.dumps({"response": "one more"}).encode() + b"\n"

    response = streamed_response(200, [])
    response.raw = Raw()
    ollama.answers.append(response)
    assert generate(task_id="task-1").status_code == 409
    assert len(read) < 5
    assert client.get("/progress/task-1").status_code == 404
    assert client.post("/cancel/task-1").json() == {"cancelled": False}


def openai_response(status: int = 200, text: str = "") -> requests.Response:
    chunks = [{"choices": [{"delta": {"content": text}}]}, {"choices": []}]
    return streamed_response(status, [*(f"data: {json.dumps(chunk)}\n" for chunk in chunks), "data: [DONE]"])


@pytest.fixture
def external(monkeypatch):
    monkeypatch.setattr(gateway, "OPENAI_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setattr(gateway, "OPENAI_API_KEY", "key")
    monkeypatch.setattr(gateway, "OPENAI_MODELS", ["big", "small"])


def test_external_model_is_used_only_when_it_is_chosen(ollama, external):
    ollama.answers.append(openai_response(text='{"summary": "ok"}'))
    body = generate(provider="openai", model_name="small").json()["normalized_output"]
    assert (body["summary"], body["provider"], body["model_name"]) == ("ok", "openai", "small")
    call = ollama.calls[0]
    assert call["url"] == "https://llm.example.com/v1/chat/completions"
    assert call["headers"] == {"Authorization": "Bearer key"}
    assert call["response_format"]["json_schema"]["schema"]["properties"]["summary"]

    ollama.answers[:] = [ollama_response(text='{"summary": "ok"}')]
    generate()
    assert ollama.calls[1]["url"].endswith("/api/generate")


def test_external_service_without_answer_schemas(ollama, external):
    ollama.answers.extend([openai_response(400), openai_response(text='{"summary": "ok"}')])
    assert generate(provider="openai").status_code == 200
    assert "response_format" not in ollama.calls[1]


def test_errors_of_the_external_service_do_not_show_the_key(ollama, external):
    ollama.answers.append(openai_response(401))
    response = generate(provider="openai")
    assert response.status_code == 502
    assert response.json()["detail"] == "llm.example.com refused the API key"


def test_unlisted_external_model_is_rejected(ollama, external):
    assert generate(provider="openai", model_name="other").status_code == 400
    assert ollama.calls == []


def test_a_task_cancelled_before_its_answer_starts_does_not_run(ollama):
    ollama.answers.append(ollama_response(text='{"summary": "ok"}'))
    client.post("/cancel/task-early")
    assert generate(task_id="task-early").status_code == 409
    assert ollama.calls == []
    assert generate(task_id="task-next").status_code == 200
