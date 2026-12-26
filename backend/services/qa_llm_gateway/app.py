from __future__ import annotations

from collections import deque
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Iterator
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
import requests

from backend.services.qa_llm_gateway.prompts import build_prompt, get_task
from backend.shared.logs import AccessLogMiddleware
from backend.shared.normalization import (
    extract_json_from_text,
    normalize_risks,
    normalize_test_cases,
    normalize_text,
    normalize_text_list,
)
from backend.shared.resilience import (
    OLLAMA_BREAKER,
    CircuitOpenError,
    MaxRetriesExceeded,
    retry_with_backoff,
)

logger = logging.getLogger("qa-llm-gateway")

DEFAULT_PROVIDER = os.getenv("DEFAULT_PROVIDER", "ollama")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
DEFAULT_OLLAMA_MODEL = os.getenv("DEFAULT_OLLAMA_MODEL") or "llama3.2:3b"
# A long answer of a local model without a GPU takes many minutes.
OLLAMA_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "1800"))
# Ollama silently cuts a prompt that does not fit, and its own default can be too small for the domain context.
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
OLLAMA_NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "3000"))

# An optional service with an OpenAI-compatible API. Task texts leave this computer only when it is configured
# and a user picks one of its models.
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "").strip().rstrip("/")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODELS = [name.strip() for name in os.getenv("OPENAI_MODELS", "").split(",") if name.strip()]

TEXT_LIST_FIELDS = (
    "requirements_under_test",
    "clarity_findings",
    "coverage_gaps",
    "assumptions",
    "questions_for_refinement",
    "suggested_test_areas",
    "structure_issues",
    "clarity_issues",
    "coverage_issues",
    "duplicates",
    "missing_negative_cases",
    "improvement_actions",
    "scope_in",
    "scope_out",
    "test_levels",
    "dependencies",
    "env_requirements",
    "test_data_needs",
    "entry_criteria",
    "exit_criteria",
    "staffing_notes",
    "tested_scope",
    "not_tested_scope",
    "blockers",
    "decision_reasoning",
    "must_fix_before_release",
    "acceptable_known_issues",
    "follow_up_actions",
)
TEXT_FIELDS = (
    "qa_priority",
    "review_score",
    "quality_assessment",
    "recommendation",
    "signoff_status",
    "release_decision",
)


class GenerateRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    task_type: str = Field(default="test_case_generation")
    prompt: str
    task_id: str | None = None
    model_profile: str | None = None
    provider: str | None = None
    model_name: str | None = None


class GenerateResponse(BaseModel):
    raw_output: Dict[str, Any]
    normalized_output: Dict[str, Any]


def _flatten_objects(items: Any, name_key: str, level_key: str) -> list[str]:
    """Render objects such as {"area": ..., "priority": ...} as 'area (priority)' strings."""
    if not isinstance(items, list):
        return []
    result: list[Any] = []
    for item in items:
        if isinstance(item, dict):
            name = " ".join(str(item[key]) for key in ("id", name_key) if item.get(key))
            if not name:
                continue
            item = f"{name} ({item[level_key]})" if item.get(level_key) else name
        result.append(item)
    return normalize_text_list(result)


def _normalize_counts(value: Any) -> dict[str, int]:
    counts = value if isinstance(value, dict) else {}
    result = {}
    for key in ("passed", "failed", "blocked"):
        try:
            result[key] = max(0, int(counts.get(key) or 0))
        except (TypeError, ValueError):
            result[key] = 0
    return result


def _normalize_payload(payload: dict, provider: str, model_name: str) -> dict:
    normalized: dict[str, Any] = {"summary": normalize_text(payload.get("summary") or "")}
    for field in TEXT_LIST_FIELDS:
        normalized[field] = normalize_text_list(payload.get(field))
    for field in TEXT_FIELDS:
        normalized[field] = normalize_text(payload.get(field) or "")
    normalized["risks"] = normalize_risks(payload.get("risks"))
    normalized["priority_matrix"] = _flatten_objects(payload.get("priority_matrix"), "area", "priority")
    normalized["key_defects"] = _flatten_objects(payload.get("key_defects"), "summary", "severity")
    normalized["test_cases"] = normalize_test_cases(payload.get("test_cases"))

    if not any(normalized.values()):
        raise HTTPException(status_code=502, detail="Model response has none of the expected fields")

    normalized["pass_fail_blocked"] = _normalize_counts(payload.get("pass_fail_blocked"))
    score = payload.get("readiness_score")
    if isinstance(score, (int, float)) and not isinstance(score, bool):
        normalized["readiness_score"] = max(0, min(100, int(score)))
    normalized["provider"] = provider
    normalized["model_name"] = model_name
    return normalized


class Cancelled(Exception):
    pass


class Generation:
    """A running answer: how much is written and whether somebody stopped it."""

    def __init__(self) -> None:
        self.words = 0
        self.cancelled = threading.Event()
        self.deadline = time.monotonic() + OLLAMA_TIMEOUT_SECONDS

    def read(self, response: requests.Response) -> Iterator[bytes]:
        """Lines of a streamed answer. Closing the connection makes the model stop."""
        with response:
            for line in response.iter_lines():
                if self.cancelled.is_set():
                    raise Cancelled
                if time.monotonic() > self.deadline:
                    raise requests.Timeout(f"no complete answer in {OLLAMA_TIMEOUT_SECONDS:.0f} seconds")
                if line:
                    yield line


_generations: dict[str, Generation] = {}
# Tasks that were cancelled before their answer started. A task is never run again under the same ID after that.
_cancelled_early: deque[str] = deque(maxlen=1000)


def _describe_http_error(error: Exception, model_name: str) -> str:
    response = getattr(error, "response", None)
    if response is None:
        return f"Ollama is not reachable at {OLLAMA_URL}: {error}"
    if response.status_code == 404:
        return f"Model '{model_name}' is not installed in Ollama (HTTP 404). Run: ollama pull {model_name}"
    try:
        message = response.json().get("error") or response.reason
    except (ValueError, AttributeError):
        message = response.reason
    return f"Ollama request failed: HTTP {response.status_code}: {message}"


def _call_ollama(prompt: str, model_name: str, answer_schema: dict, generation: Generation) -> str:
    def _do_call() -> requests.Response:
        response = requests.post(
            f"{OLLAMA_URL.rstrip('/')}/api/generate",
            json={
                "model": model_name,
                "prompt": prompt,
                "stream": True,
                "think": False,
                "format": answer_schema,
                "options": {
                    "temperature": 0.2,
                    "num_ctx": OLLAMA_NUM_CTX,
                    "num_predict": OLLAMA_NUM_PREDICT,
                },
            },
            timeout=OLLAMA_TIMEOUT_SECONDS,
            stream=True,
        )
        response.raise_for_status()
        return response

    try:
        response = retry_with_backoff(
            _do_call,
            retries=3,
            max_delay=10.0,
            breaker=OLLAMA_BREAKER,
            # A read timeout is not retried: it would outlast the caller's own timeout.
            retryable_exceptions=(requests.ConnectionError, requests.HTTPError),
        )
        text, last = [], {}
        for line in generation.read(response):
            last = json.loads(line)
            if last.get("error"):
                raise HTTPException(status_code=502, detail=f"Ollama stopped with an error: {last['error']}")
            text.append(last.get("response") or "")
            generation.words += text[-1].count(" ")
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"Ollama sent a damaged answer: {exc}") from exc
    except CircuitOpenError as exc:
        raise HTTPException(status_code=503, detail=f"Ollama is unavailable: {exc}") from exc
    except MaxRetriesExceeded as exc:
        raise HTTPException(status_code=502, detail=_describe_http_error(exc.last_error, model_name)) from exc
    except requests.Timeout as exc:
        raise HTTPException(status_code=504, detail=f"Ollama timed out: {exc}") from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Ollama request failed: {exc}") from exc

    if last.get("done_reason") == "length":
        logger.warning("Answer of model %s was cut at the length limit", model_name)
    logger.info("Model answered", extra={
        "model": model_name, "prompt_tokens": last.get("prompt_eval_count"), "answer_tokens": last.get("eval_count"),
        "seconds": round((last.get("total_duration") or 0) / 1e9),
    })
    return "".join(text)


def _call_openai(prompt: str, model_name: str, answer_schema: dict, generation: Generation) -> str:
    host = urlsplit(OPENAI_BASE_URL).netloc
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": answer_schema}},
    }

    def _do_call() -> requests.Response:
        response = requests.post(
            f"{OPENAI_BASE_URL}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}"} if OPENAI_API_KEY else {},
            timeout=OLLAMA_TIMEOUT_SECONDS,
            stream=True,
        )
        if response.status_code == 400 and "response_format" in payload:
            # Not every service can restrict the answer to a schema; the prompt describes the fields too.
            logger.info("%s refused the answer schema, trying without it", host)
            payload.pop("response_format")
            return _do_call()
        response.raise_for_status()
        return response

    try:
        response = retry_with_backoff(
            _do_call, retries=3, max_delay=10.0, retryable_exceptions=(requests.ConnectionError, requests.HTTPError),
        )
        text = []
        for line in generation.read(response):
            data = line.removeprefix(b"data:").strip()
            if not line.startswith(b"data:") or data == b"[DONE]":
                continue
            choices = json.loads(data).get("choices") or [{}]
            text.append((choices[0].get("delta") or {}).get("content") or "")
            generation.words += text[-1].count(" ")
    except MaxRetriesExceeded as exc:
        status = getattr(getattr(exc.last_error, "response", None), "status_code", None)
        reason = {401: "refused the API key", 403: "refused the API key", 404: f"does not know the model '{model_name}'",
                  429: "refused because of its usage limits"}.get(status, f"failed: {status or 'not reachable'}")
        raise HTTPException(status_code=502, detail=f"{host} {reason}") from exc
    except requests.Timeout as exc:
        raise HTTPException(status_code=504, detail=f"{host} did not answer in time") from exc
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"The answer of {host} was interrupted") from exc
    return "".join(text)


def _providers() -> list[str]:
    return ["ollama", *(["openai"] if OPENAI_BASE_URL and OPENAI_MODELS else [])]


app = FastAPI(title="qa-llm-gateway")
app.add_middleware(AccessLogMiddleware)


@app.get("/health")
def health():
    return {"status": "ok", "service": "qa-llm-gateway", "ollama_circuit": OLLAMA_BREAKER.state}


@app.get("/models")
def list_models():
    """Tell the console whether Ollama runs and which models it has."""
    status = {"reachable": False, "ollama_url": OLLAMA_URL, "default_model": DEFAULT_OLLAMA_MODEL, "models": []}
    try:
        response = requests.get(f"{OLLAMA_URL.rstrip('/')}/api/tags", timeout=5)
        response.raise_for_status()
        # Ollama reports "llama3" as "llama3:latest"; both names work.
        status["models"] = sorted(item["name"].removesuffix(":latest") for item in response.json()["models"])
        status["reachable"] = True
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("Ollama is not reachable at %s: %s", OLLAMA_URL, exc)
    status["external"] = (
        {"host": urlsplit(OPENAI_BASE_URL).netloc, "models": OPENAI_MODELS} if "openai" in _providers() else None
    )
    status["default_model_installed"] = DEFAULT_OLLAMA_MODEL.removesuffix(":latest") in status["models"]
    return status


@app.get("/progress/{task_id}")
def progress(task_id: str):
    generation = _generations.get(task_id)
    if not generation:
        raise HTTPException(status_code=404, detail="This task is not running")
    return {"words": generation.words}


@app.post("/cancel/{task_id}")
def cancel(task_id: str):
    """Stop a running answer. It ends with the next word of the model."""
    generation = _generations.get(task_id)
    if generation:
        generation.cancelled.set()
    else:
        _cancelled_early.append(task_id)
    return {"cancelled": generation is not None}


@app.post("/generate", response_model=GenerateResponse)
def generate(req: GenerateRequest) -> GenerateResponse:
    provider = (req.provider or DEFAULT_PROVIDER).strip().lower()
    if provider not in _providers():
        raise HTTPException(
            status_code=400,
            detail={
                "error": "unsupported_provider",
                "provider": provider,
                "supported_providers": _providers(),
            },
        )

    if provider == "openai":
        model_name = req.model_name or OPENAI_MODELS[0]
        if model_name not in OPENAI_MODELS:
            raise HTTPException(status_code=400, detail=f"The model '{model_name}' is not in OPENAI_MODELS")
        call = _call_openai
    else:
        model_name = req.model_name or DEFAULT_OLLAMA_MODEL
        call = _call_ollama

    generation, task_id = Generation(), req.task_id or ""
    if task_id:
        if task_id in _cancelled_early:
            raise HTTPException(status_code=409, detail="The task was cancelled")
        # After a restart of the orchestrator the first answer to the same task has no reader any more.
        if task_id in _generations:
            _generations[task_id].cancelled.set()
        _generations[task_id] = generation
    try:
        text = call(build_prompt(req.task_type, req.prompt), model_name, get_task(req.task_type)["schema"], generation)
    except Cancelled as exc:
        raise HTTPException(status_code=409, detail="The task was cancelled") from exc
    finally:
        if _generations.get(task_id) is generation:
            del _generations[task_id]
    payload = extract_json_from_text(text)
    if not isinstance(payload, dict):
        logger.warning("Model %s returned no JSON object but %s characters of text", model_name, len(text))
        raise HTTPException(status_code=502, detail="Model response is not a JSON object")

    return GenerateResponse(
        raw_output=payload,
        normalized_output=_normalize_payload(payload, provider, model_name),
    )
