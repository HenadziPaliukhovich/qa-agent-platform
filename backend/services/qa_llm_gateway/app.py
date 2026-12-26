from __future__ import annotations

import logging
import os
from typing import Any, Dict

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
import requests

from backend.services.qa_llm_gateway.prompts import build_prompt, get_task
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

SUPPORTED_PROVIDERS = ("ollama",)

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


def _call_ollama(prompt: str, model_name: str, answer_schema: dict) -> str:
    def _do_call() -> requests.Response:
        response = requests.post(
            f"{OLLAMA_URL.rstrip('/')}/api/generate",
            json={
                "model": model_name,
                "prompt": prompt,
                "stream": False,
                "think": False,
                "format": answer_schema,
                "options": {
                    "temperature": 0.2,
                    "num_ctx": OLLAMA_NUM_CTX,
                    "num_predict": OLLAMA_NUM_PREDICT,
                },
            },
            timeout=OLLAMA_TIMEOUT_SECONDS,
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
        body = response.json()
    except CircuitOpenError as exc:
        raise HTTPException(status_code=503, detail=f"Ollama is unavailable: {exc}") from exc
    except MaxRetriesExceeded as exc:
        raise HTTPException(status_code=502, detail=_describe_http_error(exc.last_error, model_name)) from exc
    except requests.Timeout as exc:
        raise HTTPException(status_code=504, detail=f"Ollama timed out: {exc}") from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Ollama request failed: {exc}") from exc

    if not isinstance(body, dict):
        return ""
    if body.get("done_reason") == "length":
        logger.warning("Answer of model %s was cut at the length limit", model_name)
    return str(body.get("response") or "")


app = FastAPI(title="qa-llm-gateway")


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
    status["default_model_installed"] = DEFAULT_OLLAMA_MODEL.removesuffix(":latest") in status["models"]
    return status


@app.post("/generate", response_model=GenerateResponse)
def generate(req: GenerateRequest) -> GenerateResponse:
    provider = (req.provider or DEFAULT_PROVIDER).strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "unsupported_provider",
                "provider": provider,
                "supported_providers": list(SUPPORTED_PROVIDERS),
            },
        )

    model_name = req.model_name or DEFAULT_OLLAMA_MODEL
    text = _call_ollama(build_prompt(req.task_type, req.prompt), model_name, get_task(req.task_type)["schema"])
    payload = extract_json_from_text(text)
    if not isinstance(payload, dict):
        logger.warning("Model %s returned no JSON object: %.200s", model_name, text)
        raise HTTPException(status_code=502, detail="Model response is not a JSON object")

    return GenerateResponse(
        raw_output=payload,
        normalized_output=_normalize_payload(payload, provider, model_name),
    )
