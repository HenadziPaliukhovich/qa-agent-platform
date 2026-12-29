"""Finds what a model wrote although neither the task nor the documents contain it."""
from __future__ import annotations

import re
from typing import Any

# PAY-812, but not the numbers that the platform gives to test cases.
KEY = re.compile(r"\b(?!TC-\d)[A-Z][A-Z0-9]+-\d+\b")
NUMBER = re.compile(r"(?<![\w.,-])\d+(?:[.,]\d+)?")
# Only these tasks retell facts. A test case or a question may use any example.
FACT_TASKS = {"test_report", "release_readiness"}
PERCENT = re.compile(r"(?<![\w.,-])(\d+(?:[.,]\d+)?)\s?%")
SERVICE_FIELDS = {"schema_version", "artifact_type", "generated_by", "fallback_reason", "domain_id", "used_context", "source_context"}


def texts(value: Any, skip: frozenset | set = frozenset()) -> list[str]:
    if isinstance(value, dict):
        return [text for key, item in value.items() if key not in skip for text in texts(item, skip)]
    if isinstance(value, list):
        return [text for item in value for text in texts(item, skip)]
    return [str(value)] if value not in (None, "", []) else []


def numbers(text: str) -> dict[float, str]:
    return {float(match.replace(",", ".")): match for match in NUMBER.findall(KEY.sub(" ", text))}


def find_unverified(task_type: str, artifact: dict, sources: Any) -> list[str]:
    answer, source = "\n".join(texts(artifact, SERVICE_FIELDS)), "\n".join(texts(sources))
    found = sorted(set(KEY.findall(answer)) - set(KEY.findall(source)))
    if task_type in FACT_TASKS:
        entered = numbers(source)
        # Totals such as "128 executed" and counts such as "2 open defects" are fine.
        known = {*entered, *range(11), 100.0, sum(entered), *(a + b for a in entered for b in entered)}
        found += [text for value, text in sorted(numbers(answer).items()) if value not in known]
    elif task_type == "test_plan":
        # A target such as "95% passed" is a decision of the team. "100%" only means "all".
        entered = {*numbers(source), 100.0}
        found += [f"{text}%" for text in dict.fromkeys(PERCENT.findall(answer)) if float(text.replace(",", ".")) not in entered]
    return found[:20]
