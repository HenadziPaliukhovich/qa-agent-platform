import json
import logging
import os
from typing import Any

import requests

from backend.services.qa_orchestrator.builders import build_task_prompt
from backend.services.qa_orchestrator.utils import get_effective_input_data

logger = logging.getLogger("qa-orchestrator")

LLM_GATEWAY_URL = os.getenv("LLM_GATEWAY_URL", "http://127.0.0.1:8003")
RESULT_SERVICE_URL = os.getenv("RESULT_SERVICE_URL", "http://127.0.0.1:8004")
LLM_GATEWAY_TIMEOUT_SECONDS = float(os.getenv("LLM_GATEWAY_TIMEOUT_SECONDS", "1860"))
RAG_SERVICE_URL = os.getenv("RAG_SERVICE_URL", "http://127.0.0.1:8005")


MAX_QUERY_LENGTH = 2000


def build_retrieval_query(input_data: dict[str, Any]) -> str:
    """Collect the text of the task input, whatever fields this task type has."""
    parts: list[str] = []

    def collect(value: Any) -> None:
        if isinstance(value, str):
            parts.append(value.strip())
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    for key, value in input_data.items():
        if key != "domain_id":
            collect(value)
    return "\n".join(part for part in parts if part)[:MAX_QUERY_LENGTH]


def fetch_shared_knowledge(event: dict, query: str, limit: int) -> list[dict]:
    """Search the documents that belong to no domain."""
    payload = {
        "project_id": event.get("project_id", "default-project"),
        "service_name": get_effective_input_data(event).get("service_name") or event.get("service_name"),
        "query": query,
        "limit": limit,
    }
    try:
        response = requests.post(f"{RAG_SERVICE_URL.rstrip('/')}/api/knowledge/search", json=payload, timeout=20)
        response.raise_for_status()
        return response.json().get("results", [])
    except Exception as exc:
        logger.warning("Knowledge search failed for task %s: %s", event.get("task_id"), exc)
        return []


def _build_fallback_artifact(task_type: str, input_data: dict[str, Any]) -> dict[str, Any]:
    title = input_data.get("title") or input_data.get("story_title") or "Untitled task"
    description = input_data.get("description") or input_data.get("story_description") or ""
    domain_id = input_data.get("domain_id")

    if task_type == "test_case_generation":
        return {
            "summary": f"Fallback test cases for {title}",
            "test_cases": [
                {
                    "id": "TC-001",
                    "title": f"{title}: happy path",
                    "steps": [
                        "Open the flow",
                        "Provide valid input",
                        "Submit the action",
                    ],
                    "expected_result": "Flow completes successfully",
                },
                {
                    "id": "TC-002",
                    "title": f"{title}: validation handling",
                    "steps": [
                        "Open the flow",
                        "Submit invalid or incomplete input",
                    ],
                    "expected_result": "Validation feedback is shown",
                },
                {
                    "id": "TC-003",
                    "title": f"{title}: failure path",
                    "steps": [
                        "Open the flow",
                        "Trigger or simulate provider or service failure",
                    ],
                    "expected_result": "A clear error state is shown and data remains consistent",
                },
            ],
            "risks": [
                "Domain context was limited because the LLM gateway was unavailable.",
                f"Domain binding should be verified for domain_id={domain_id}" if domain_id else "Domain binding was not provided.",
            ],
            "fallback": True,
        }

    return {
        "summary": f"Fallback artifact for {task_type}",
        "details": {
            "title": title,
            "description": description,
            "domain_id": domain_id,
        },
        "fallback": True,
    }


def _describe_gateway_error(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if response is None:
        return str(exc)[:300]
    try:
        detail = response.json().get("detail")
    except Exception:
        detail = response.text
    if isinstance(detail, dict):
        detail = json.dumps(detail)
    return f"HTTP {response.status_code}: {detail}"[:300]


def call_llm_gateway(event: dict, context: list[dict] | None = None) -> dict:
    input_data = get_effective_input_data(event)
    task_type = event.get("task_type", "test_case_generation")
    prompt = build_task_prompt(input_data, event.get("domain") or {}, context or [])

    try:
        response = requests.post(
            f"{LLM_GATEWAY_URL}/generate",
            json={
                "model_profile": event.get("mode", "balanced"),
                "prompt": prompt,
                "task_id": event.get("task_id"),
                "task_type": task_type,
                "provider": event.get("model_provider"),
                "model_name": event.get("model_name"),
            },
            timeout=LLM_GATEWAY_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        reason = _describe_gateway_error(exc)
        logger.warning("LLM gateway call failed for task %s: %s", event.get("task_id"), reason)
        return {
            "raw_output": {
                "fallback": True,
                "task_type": task_type,
                "message": "LLM gateway call failed, produced deterministic fallback artifact.",
            },
            "fallback_reason": f"llm_gateway_error: {reason}",
            "normalized_output": _build_fallback_artifact(task_type, input_data),
        }


def persist_result(task_id: str, artifact: dict) -> None:
    response = requests.post(
        f"{RESULT_SERVICE_URL}/internal/results",
        json={
            "task_id": task_id,
            "state": "completed",
            "result": artifact,
            "error": None,
            "event_type": "qa.agent.task.completed",
        },
        timeout=30,
    )
    response.raise_for_status()


def search_domain_context(domain_id: str, query: str, selected_context_ids: list[str] | None = None, limit: int = 5) -> list[dict]:
    try:
        response = requests.post(
            f"{RAG_SERVICE_URL}/api/domains/context-search",
            json={
                "domain_id": domain_id,
                "query": query,
                "selected_context_ids": selected_context_ids or [],
                "limit": limit,
            },
            timeout=10,
        )
        response.raise_for_status()
        return response.json().get("items", [])
    except Exception as exc:
        logger.warning("Domain context search failed for domain %s: %s", domain_id, exc)
        return []
