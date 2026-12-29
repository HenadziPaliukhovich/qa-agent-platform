"""Instructions and answer schema of every task type.

The schema is sent to Ollama as `format`, which restricts the answer to this structure.
Field descriptions are also written into the prompt, because the model does not see `format`.
"""
from __future__ import annotations

import re
from typing import Any


def _text(description: str) -> dict[str, Any]:
    # Without a minimum small models leave required texts empty.
    return {"type": "string", "minLength": 10, "description": description}


def _choice(description: str, *values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values), "description": description}


def _number(description: str, **limits: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": 0, **limits, "description": description}


def _object(description: str = "", /, **properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "description": description,
        "properties": properties,
        "required": list(properties),
    }


def _list(description: str, items: dict[str, Any] | None = None, at_least: int = 0, at_most: int = 8) -> dict[str, Any]:
    # The upper limit also stops small models from repeating themselves without end.
    return {
        "type": "array",
        "items": items or {"type": "string", "minLength": 3},
        "minItems": at_least,
        "maxItems": at_most,
        "description": description,
    }


SEVERITIES = ("low", "medium", "high", "critical")
DECISIONS = ("ready", "caution", "not_ready")


def _risks(description: str, at_least: int = 0) -> dict[str, Any]:
    risk = _object(
        title=_text("short name"),
        severity=_choice("severity", *SEVERITIES),
        description=_text("what can go wrong"),
    )
    return _list(description, risk, at_least=at_least, at_most=5)


COMMON_RULES = (
    "Use only facts from the input below. Do not invent business rules, limits, numbers, defects or systems.",
    "Apply the domain knowledge from the input: when it gives a limit, a rule or a name, use the exact value.",
    "Write complete, specific sentences about this feature. Do not write placeholders or generic advice.",
    "Do not repeat the same point in several fields.",
)

# In the language of the answer: small models copy words of the rules into it.
_ANALYSIS_CHECKLIST = {
    "Russian": (
        "Проверь эти пункты и сообщи, что требование оставляет открытым: сообщения об ошибках, повторное или одновременное "
        "действие, обрыв соединения, неверные или неизвестные данные, точные лимиты, отмена, уведомления."
    ),
    "Ukrainian": (
        "Перевір ці пункти й повідом, що вимога лишає відкритим: повідомлення про помилки, повторна або одночасна дія, "
        "обрив з'єднання, неправильні або невідомі дані, точні ліміти, скасування, сповіщення."
    ),
    "English": (
        "Go through these points and report what the requirement leaves open: error messages, a repeated or parallel "
        "action, an interrupted connection, invalid or unknown data, exact limits, cancellation, notifications."
    ),
}

TASKS: dict[str, dict[str, Any]] = {
    "requirements_analysis": {
        "role": "You are a QA lead reviewing a requirement before refinement.",
        "checklist": _ANALYSIS_CHECKLIST,
        "rules": (
            "Look for ambiguity, missing behaviour, missing limits, negative and edge cases.",
            "Every gap and every question is about a different point.",
            "When information is missing, report it as a finding, a gap or a question. Do not fill it with a guess.",
            "Do not report something as missing when the domain knowledge already defines it.",
        ),
        "schema": _object(
            summary=_text("1-3 sentences: what the feature does and how ready the requirement is for testing"),
            requirements_under_test=_list("each separately testable requirement from the input", at_least=1, at_most=10),
            clarity_findings=_list("wording that is vague or cannot be tested, with the reason", at_least=1),
            coverage_gaps=_list("scenarios or rules that the requirement does not describe", at_least=1),
            assumptions=_list("cautious assumptions that follow from the input", at_most=4),
            risks=_risks("risks that follow from the ambiguity or gaps", at_least=1),
            questions_for_refinement=_list("concrete questions to product or engineering", at_least=1),
            suggested_test_areas=_list("areas to test, close to the requirement", at_least=1),
            qa_priority=_choice("priority of testing this feature", "low", "medium", "high"),
            readiness_score=_number(
                "0-100: how ready the requirement is for test design, 100 means no open questions", maximum=100,
            ),
        ),
    },
    "test_case_generation": {
        "role": "You are a QA engineer writing test cases.",
        "rules": (
            "Cover the main flow, negative cases, boundary values and failures. "
            "Every sentence of the requirement and every acceptance criterion needs a test case.",
            "Each test case checks one thing. Titles are unique and say what is checked.",
            "Steps are user actions in order, without their results. Use concrete values. The expected result is observable.",
            "When there is a limit, test the exact limit and the value just above it. "
            "'Up to N' and 'at most N' include N: N is accepted, only more than N is refused.",
        ),
        "schema": _object(
            summary=_text("1-2 sentences: what the test cases cover"),
            test_cases=_list(
                "test cases",
                _object(
                    title=_text("what is checked"),
                    preconditions=_list("state before the first step", at_most=4),
                    steps=_list("user actions", at_least=1, at_most=8),
                    expected_result=_text("observable outcome"),
                    priority=_choice("priority", "low", "medium", "high"),
                    type=_choice("type", "functional", "negative", "boundary", "resilience"),
                ),
                at_least=4,
                at_most=10,
            ),
        ),
    },
    "manual_test_case_review": {
        "role": "You are a QA lead reviewing manual test cases written by a colleague.",
        "rules": (
            "Go through the test cases one by one and name the ID in every issue.",
            "A step such as 'check everything' and an expected result such as 'it works' are clarity issues.",
            "Compare the test cases with the requirement and the domain knowledge to find missing coverage.",
            "Leave a list empty when there is nothing to report in it.",
        ),
        "schema": _object(
            summary=_text("1-3 sentences: overall quality of the test cases"),
            structure_issues=_list("missing steps, combined steps or missing preconditions"),
            clarity_issues=_list("vague steps or expected results"),
            coverage_issues=_list("requirements that no test case checks"),
            duplicates=_list("test cases that check the same thing, both IDs in one entry"),
            missing_negative_cases=_list("negative or edge cases to add"),
            improvement_actions=_list("what the author should change", at_least=1),
            review_score=_choice("verdict", "approved", "needs_improvement", "major_rework"),
        ),
    },
    "test_plan": {
        "role": "You are a QA lead writing a risk-based test plan.",
        "rules": (
            "Respect the platforms, dates, people and environments from the input.",
            "Exit criteria are measurable results of testing: executed test cases, severity of open defects.",
        ),
        "schema": _object(
            summary=_text("2-3 sentences: goal and approach of the testing"),
            scope_in=_list("what is tested", at_least=1),
            scope_out=_list("what the input excludes from testing"),
            test_levels=_list(
                "levels to run", _choice("level", "sanity", "smoke", "minimal_acceptance", "acceptance", "regression"),
                at_least=1, at_most=5,
            ),
            priority_matrix=_list(
                "areas by priority",
                _object(area={"type": "string", "minLength": 3, "description": "area"}, priority=_choice("priority", *SEVERITIES)),
                at_least=1,
            ),
            risks=_risks("product and schedule risks that the plan covers", at_least=1),
            dependencies=_list("systems, teams or deliveries that testing waits for, without dates and staff"),
            env_requirements=_list("environments, devices and builds", at_least=1),
            test_data_needs=_list("accounts and data to prepare", at_least=1),
            entry_criteria=_list("conditions to start testing", at_least=1),
            exit_criteria=_list("conditions to finish testing", at_least=1),
            staffing_notes=_list("who does what and when", at_most=4),
        ),
    },
    "test_report": {
        "role": "You are a QA lead writing a testing report for stakeholders.",
        "rules": (
            "Copy the numbers and defect IDs from the input exactly.",
            "Explain what the open defects mean for the user.",
            "signoff_status is not_ready when a high or critical defect is open.",
            "Leave a list empty when there is nothing to report in it.",
        ),
        "schema": _object(
            summary=_text("2-3 sentences: what was tested and the outcome"),
            tested_scope=_list("areas that were tested"),
            not_tested_scope=_list("areas that were not tested"),
            pass_fail_blocked=_object(
                "number of test cases by result",
                passed=_number("passed"), failed=_number("failed"), blocked=_number("blocked"),
            ),
            key_defects=_list(
                "open defects",
                _object(id={"type": "string", "description": "defect ID from the input"}, severity=_choice("severity", *SEVERITIES), summary=_text("defect")),
            ),
            blockers=_list("what stops testing or the release"),
            risks=_risks("remaining risks"),
            quality_assessment=_text("1-3 sentences: state of the quality"),
            recommendation=_text("1-2 sentences: what to do next"),
            signoff_status=_choice("status", *DECISIONS),
        ),
    },
    "release_readiness": {
        "role": "You are a QA lead making a release readiness decision.",
        "rules": (
            "release_decision is not_ready when a critical or high defect is open, "
            "caution when only smaller issues or gaps remain, and ready otherwise.",
            "Low severity defects normally belong in acceptable_known_issues.",
            "A defect is listed either in must_fix_before_release or in acceptable_known_issues, not in both.",
            "Leave a list empty when there is nothing to report in it.",
        ),
        "schema": _object(
            summary=_text("1-3 sentences: the decision and the main reason"),
            decision_reasoning=_list("facts from the input that led to the decision", at_least=1),
            must_fix_before_release=_list("defects or gaps that block the release"),
            acceptable_known_issues=_list("issues the release can ship with"),
            follow_up_actions=_list("next steps", at_least=1),
            release_decision=_choice("decision", *DECISIONS),
        ),
    },
}

DEFAULT_TASK_TYPE = "test_case_generation"


def get_task(task_type: str | None) -> dict[str, Any]:
    return TASKS.get(task_type or "", TASKS[DEFAULT_TASK_TYPE])


def _describe(schema: dict[str, Any], indent: str = "") -> list[str]:
    lines = []
    for name, field in schema["properties"].items():
        nested = field.get("items", field)
        choices = f" ({', '.join(nested['enum'])})" if "enum" in nested else ""
        kind = "list: " if field["type"] == "array" else ""
        lines.append(f"{indent}- {name}: {kind}{field['description']}{choices}")
        if nested["type"] == "object":
            lines += _describe(nested, indent + "  ")
    return lines


def _answer_language(task_input: str) -> str:
    """Name the language when the letters show it: small models otherwise pick a random one."""
    task_text = task_input.split("ADDITIONAL DOMAIN CONTEXT:")[0].lower()
    cyrillic = len(re.findall("[а-яёіїєґ]", task_text))
    if cyrillic * 2 > len(re.findall("[a-z]", task_text)):
        return "Ukrainian" if re.search("[іїєґ]", task_text) else "Russian"
    if not re.search("[ß-ÿœāăąćčďđēęěğīıłńňőřśşšťūůűźżž]", task_text):
        return "English"
    return "the language of the title and the requirement above"


_LANGUAGE_NOTES = {
    "Russian": ("Пиши только по-русски, без английских слов. На английском остаются только названия систем и идентификаторы.",),
    "Ukrainian": ("Пиши лише українською, без англійських слів. Англійською лишаються тільки назви систем та ідентифікатори.",),
}


def build_prompt(task_type: str | None, task_input: str) -> str:
    task, language = get_task(task_type), _answer_language(task_input)
    checklist = task.get("checklist", {})
    rules = [*task["rules"], *COMMON_RULES, *([checklist.get(language, checklist["English"])] if checklist else [])]
    return "\n".join([
        task["role"],
        "",
        "Rules:",
        *(f"- {rule}" for rule in rules),
        "",
        "Answer with one JSON object with these fields:",
        *_describe(task["schema"]),
        "",
        f"Input: {task_input}",
        "",
        # Small models follow this only at the very end, and best when it is written in the same language.
        *_LANGUAGE_NOTES.get(language, ()),
        f"Write every text of the answer in {language}.",
    ])
