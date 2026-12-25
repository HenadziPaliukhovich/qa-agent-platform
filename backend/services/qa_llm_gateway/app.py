from __future__ import annotations

import logging
import os
from typing import Any, Dict

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
import requests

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
DEFAULT_OLLAMA_MODEL = os.getenv("DEFAULT_OLLAMA_MODEL", "llama3")
OLLAMA_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "240"))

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


def _build_prompt(req: GenerateRequest) -> str:
    task_type = req.task_type or "test_case_generation"

    if task_type == "requirements_analysis":
        return (
            "You are a QA Lead reviewing a feature before refinement.\n"
            "Your job is to identify ambiguity, missing behavior, missing mappings, edge cases, "
            "and questions that product/engineering must clarify before implementation.\n"
            "Stay strictly and literally grounded in the provided requirement text.\n"
            "Do NOT invent business impact, data loss, crashes, account lockout, security issues, "
            "or any other dramatic consequences unless the requirement explicitly suggests them.\n"
            "Do NOT infer backend mechanics, synchronization models, account state models, or "
            "infrastructure (e.g. linked account data stores, progress sync flows, background jobs) "
            "from words like 'restore', 'linked', 'sync', 'reinstall', or 'failure'.\n"
            "Treat such words as high-level intent only, not as a specification of how the system works.\n"
            "If important behavior is not specified, surface it as clarity_findings, coverage_gaps, "
            "or questions_for_refinement instead of adding speculative details.\n"
            "For assumptions, include only assumptions that are truly necessary and strongly implied "
            "by the text. If the requirement is short or underspecified, prefer leaving assumptions "
            "empty and asking refinement questions instead.\n"
            "For risks, focus on ambiguous or inconsistent implementation behavior, not imagined "
            "business damage or data loss. Use severity carefully: low for minor clarity issues, "
            "medium for realistic implementation inconsistency, high only for major likely "
            "delivery/testability problems explicitly implied by the requirement.\n"
            "For questions_for_refinement, ask concrete questions about expected behavior, per-case "
            "handling, retryability, recoverability, ownership, fallback behavior, and platform scope.\n"
            "For suggested_test_areas, stay very close to the stated requirement and its immediate "
            "edge cases. Do not introduce new flows, entities, or scenarios that are not present in "
            "the input.\n"
            "If the requirement is short or underspecified, prefer concise refinement questions and "
            "coverage gaps instead of speculative detail.\n"
            "Return ONLY valid JSON. No markdown. No explanations.\n"
            "Required JSON format:\n"
            "{\n"
            '  "summary": "short summary",\n'
            '  "clarity_findings": ["..."],\n'
            '  "coverage_gaps": ["..."],\n'
            '  "assumptions": ["..."],\n'
            '  "risks": [{"title":"...","severity":"low|medium|high|critical","description":"..."}],\n'
            '  "questions_for_refinement": ["..."],\n'
            '  "suggested_test_areas": ["..."],\n'
            '  "qa_priority": "low|medium|high"\n'
            "}\n\n"
            f"Input: {req.prompt}"
        )

    if task_type == "manual_test_case_review":
        return (
            "You are a QA Lead reviewing manual test cases.\n"
            "Return ONLY valid JSON. No markdown. No explanations.\n"
            "Required JSON format:\n"
            "{\n"
            '  "summary": "short summary",\n'
            '  "structure_issues": ["..."],\n'
            '  "clarity_issues": ["..."],\n'
            '  "coverage_issues": ["..."],\n'
            '  "duplicates": ["..."],\n'
            '  "missing_negative_cases": ["..."],\n'
            '  "improvement_actions": ["..."],\n'
            '  "review_score": "approved|needs_improvement|major_rework"\n'
            "}\n\n"
            f"Input: {req.prompt}"
        )

    if task_type == "test_plan":
        return (
            "You are a QA Lead building a risk-based test plan.\n"
            "Return ONLY valid JSON. No markdown. No explanations.\n"
            "Required JSON format:\n"
            "{\n"
            '  "summary": "short summary",\n'
            '  "scope_in": ["..."],\n'
            '  "scope_out": ["..."],\n'
            '  "test_levels": ["sanity","smoke","minimal_acceptance","acceptance"],\n'
            '  "priority_matrix": [{"area":"...","priority":"critical|high|medium|low"}],\n'
            '  "dependencies": ["..."],\n'
            '  "env_requirements": ["..."],\n'
            '  "test_data_needs": ["..."],\n'
            '  "entry_criteria": ["..."],\n'
            '  "exit_criteria": ["..."],\n'
            '  "staffing_notes": ["..."]\n'
            "}\n\n"
            f"Input: {req.prompt}"
        )

    if task_type == "test_report":
        return (
            "You are a QA Lead writing a testing report.\n"
            "Return ONLY valid JSON. No markdown. No explanations.\n"
            "Required JSON format:\n"
            "{\n"
            '  "summary": "short summary",\n'
            '  "tested_scope": ["..."],\n'
            '  "not_tested_scope": ["..."],\n'
            '  "pass_fail_blocked": {"passed":0,"failed":0,"blocked":0},\n'
            '  "key_defects": [{"id":"...","severity":"...","summary":"..."}],\n'
            '  "blockers": ["..."],\n'
            '  "risks": ["..."],\n'
            '  "quality_assessment": "...",\n'
            '  "recommendation": "...",\n'
            '  "signoff_status": "ready|caution|not_ready"\n'
            "}\n\n"
            f"Input: {req.prompt}"
        )

    if task_type == "release_readiness":
        return (
            "You are a QA Lead making a release readiness decision.\n"
            "Return ONLY valid JSON. No markdown. No explanations.\n"
            "Required JSON format:\n"
            "{\n"
            '  "summary": "short summary",\n'
            '  "release_decision": "ready|caution|not_ready",\n'
            '  "decision_reasoning": ["..."],\n'
            '  "must_fix_before_release": ["..."],\n'
            '  "acceptable_known_issues": ["..."],\n'
            '  "follow_up_actions": ["..."]\n'
            "}\n\n"
            f"Input: {req.prompt}"
        )

    # Default: generic test_case_generation-style prompt
    return (
        "You are a QA engineer generating test cases.\n"
        "Return ONLY valid JSON. No markdown. No explanations.\n"
        "Required JSON format:\n"
        "{\n"
        '  "summary": "short summary",\n'
        '  "test_cases": [\n'
        '    {\n'
        '      "title": "test case title",\n'
        '      "preconditions": ["..."],\n'
        '      "steps": ["step 1", "step 2", "step 3"],\n'
        '      "expected_result": "expected outcome",\n'
        '      "priority": "low|medium|high",\n'
        '      "type": "functional|negative|boundary|resilience"\n'
        '    }\n'
        '  ],\n'
        '  "qa_priority": "low|medium|high"\n'
        "}\n\n"
        f"Input: {req.prompt}"
    )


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
    normalized["provider"] = provider
    normalized["model_name"] = model_name
    return normalized


def _call_ollama(prompt: str, model_name: str) -> str:
    def _do_call() -> requests.Response:
        response = requests.post(
            f"{OLLAMA_URL.rstrip('/')}/api/generate",
            json={"model": model_name, "prompt": prompt, "stream": False, "format": "json"},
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
        raise HTTPException(status_code=502, detail=f"Ollama request failed: {exc.last_error}") from exc
    except requests.Timeout as exc:
        raise HTTPException(status_code=504, detail=f"Ollama timed out: {exc}") from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Ollama request failed: {exc}") from exc

    return str(body.get("response") or "") if isinstance(body, dict) else ""


app = FastAPI(title="qa-llm-gateway")


@app.get("/health")
def health():
    return {"status": "ok", "service": "qa-llm-gateway", "ollama_circuit": OLLAMA_BREAKER.state}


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
    text = _call_ollama(_build_prompt(req), model_name)
    payload = extract_json_from_text(text)
    if not isinstance(payload, dict):
        logger.warning("Model %s returned no JSON object: %.200s", model_name, text)
        raise HTTPException(status_code=502, detail="Model response is not a JSON object")

    return GenerateResponse(
        raw_output=payload,
        normalized_output=_normalize_payload(payload, provider, model_name),
    )
