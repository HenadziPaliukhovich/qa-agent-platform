import json
import re
from typing import Any

from backend.services.qa_orchestrator.utils import get_effective_input_data
from backend.shared.artifacts import (
    QaRequirementAnalysis,
    QaReleaseReadinessReport,
    QaTestCaseBundle,
    QaTestCaseReviewReport,
    QaTestPlan,
    QaTestReport,
)
from backend.shared.grounding import FACT_TASKS, KEY, numbers, texts
from backend.shared.normalization import (
    dedupe_preserve_order,
    extract_json_from_text,
    normalize_risk_strings,
    normalize_risks,
    normalize_severity,
    normalize_steps,
    normalize_test_cases,
    normalize_text,
    normalize_text_list,
    recover_summary_and_test_cases,
)


_extract_json_from_text = extract_json_from_text
_normalize_text = normalize_text
_normalize_text_list = normalize_text_list
_normalize_steps = normalize_steps
_normalize_severity = normalize_severity
_normalize_risks = normalize_risks
_normalize_risk_strings = normalize_risk_strings
_normalize_test_cases = normalize_test_cases
_recover_summary_and_test_cases = recover_summary_and_test_cases
_dedupe_preserve_order = dedupe_preserve_order


def extract_requirements_under_test(event: dict) -> list[str]:
    input_data = get_effective_input_data(event)
    if not isinstance(input_data, dict):
        return []

    requirements: list[str] = []
    for key in ["story", "story_title", "story_description", "text"]:
        value = input_data.get(key)
        if isinstance(value, str) and value.strip():
            requirements.append(value.strip())

    for key in ["acceptance_criteria", "release_scope", "requirements"]:
        values = input_data.get(key)
        if isinstance(values, list):
            for item in values:
                if isinstance(item, str) and item.strip():
                    requirements.append(item.strip())

    deduped: list[str] = []
    seen: set[str] = set()
    for item in requirements:
        normalized = re.sub(r"\s+", " ", item).strip().lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(item.strip())
    return deduped


# Input fields that are not part of the task text itself.
_TECHNICAL_INPUT_KEYS = {"domain_id", "domain_context", "debug_context", "analysis_handoff"}
_TITLE_KEYS = ("title", "story_title")
_REQUIREMENT_KEYS = ("requirement_text", "requirements", "text", "summary", "story", "story_description", "description")


def _render_value(value: Any) -> str:
    if isinstance(value, list):
        return "\n".join(f"- {text}" for text in map(_render_value, value) if text)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    # Line breaks are kept: pasted test cases and lists need them.
    return "" if value is None else str(value).strip()


def _section(name: str, value: Any) -> str:
    text = _render_value(value)
    return f"{name}:\n{text}" if text else ""


def build_task_prompt(input_data: dict, domain: dict, context: list[dict]) -> str:
    """Describe the task to the model: domain, task input and the found domain knowledge."""
    used_keys = set(_TECHNICAL_INPUT_KEYS)

    def take_first(keys: tuple[str, ...]) -> Any:
        key = next((key for key in keys if input_data.get(key)), None)
        used_keys.add(key)
        return input_data.get(key) if key else None

    policy = domain.get("prompt_policy") or {}
    sections = [
        _section("DOMAIN NAME", domain.get("name")),
        _section("DOMAIN SUMMARY", [domain.get("description"), domain.get("business_scope")]),
        _section("DOMAIN INSTRUCTIONS", [
            value if key == "instructions" else f"{key}: {_render_value(value)}" for key, value in policy.items()
        ]),
        _section("TITLE", take_first(_TITLE_KEYS)),
        _section("REQUIREMENT TEXT", take_first(_REQUIREMENT_KEYS)),
    ]
    for key, value in input_data.items():
        if key not in used_keys:
            sections.append(_section(key.replace("_", " ").upper(), value))

    knowledge = [
        f"Context title: {item.get('title') or 'Untitled context'}\nContext content:\n{str(item['content']).strip()}"
        for item in context
        if item.get("content")
    ]
    sections.append(
        "ADDITIONAL DOMAIN CONTEXT:\n" + ("\n\n".join(knowledge) or "No additional domain context provided.")
    )
    return "\n\n".join(section for section in sections if section)


def normalize_llm_output(raw_output: Any, event: dict, llm_response: Any) -> dict:
    llm_output = raw_output

    if isinstance(llm_output, str):
        parsed = _extract_json_from_text(llm_output)
        llm_output = parsed if isinstance(parsed, dict) else {"summary": llm_output}

    if not isinstance(llm_output, dict):
        llm_output = {"summary": str(llm_output)}

    summary_value = llm_output.get("summary")
    parsed_summary = _extract_json_from_text(summary_value)
    if isinstance(parsed_summary, dict):
        merged = dict(llm_output)
        merged.update(parsed_summary)
        llm_output = merged

    context = llm_response.get("context") if isinstance(llm_response, dict) else None
    if isinstance(context, dict):
        debug_context = context.get("debug_context")
        if isinstance(debug_context, dict):
            llm_output["debug_context"] = debug_context

    if not isinstance(llm_output.get("summary"), str):
        llm_output["summary"] = _normalize_text(str(llm_output.get("summary", "")))

    return llm_output


def format_handoff_section(title: str, items: list[str]) -> str:
    if not items:
        return ""
    lines = [f"{title}:"]
    for item in items:
        lines.append(f"- {item}")
    return "\n".join(lines)


def build_test_case_handoff_prompt_from_artifact(artifact: dict) -> str:
    summary = _normalize_text(str(artifact.get("summary", "")))
    requirements_under_test = _normalize_text_list(artifact.get("requirements_under_test", []))
    clarity_findings = _normalize_text_list(artifact.get("clarity_findings", []))
    coverage_gaps = _normalize_text_list(artifact.get("coverage_gaps", []))
    assumptions = _normalize_text_list(artifact.get("assumptions", []))
    questions_for_refinement = _normalize_text_list(artifact.get("questions_for_refinement", []))
    suggested_test_areas = _normalize_text_list(artifact.get("suggested_test_areas", []))

    raw_risks = artifact.get("risks", [])
    risk_lines: list[str] = []
    if isinstance(raw_risks, list):
        for item in raw_risks:
            if isinstance(item, dict):
                title = _normalize_text(str(item.get("title", "")))
                severity = _normalize_severity(str(item.get("severity", "medium")))
                description = _normalize_text(str(item.get("description", "")))
                risk_lines.append(f"{severity.upper()}: {title} — {description}".strip(" —"))
            elif isinstance(item, str) and item.strip():
                risk_lines.append(item.strip())

    sections = [
        summary and f"Summary:\n{summary}",
        format_handoff_section("Requirements under test", requirements_under_test),
        format_handoff_section("Clarity findings", clarity_findings),
        format_handoff_section("Coverage gaps", coverage_gaps),
        format_handoff_section("Assumptions", assumptions),
        format_handoff_section("Questions for refinement", questions_for_refinement),
        format_handoff_section("Suggested test areas", suggested_test_areas),
        format_handoff_section("Risks", risk_lines),
    ]
    return "\n\n".join(section for section in sections if section).strip()


def build_generated_by(provider: str, model_name: str, task_type: str) -> dict:
    return {
        "provider": _normalize_text(provider or "stub"),
        "model_name": _normalize_text(model_name or "stub-default"),
        "task_type": task_type,
    }


def build_test_case_bundle_artifact(event: dict, llm_output: dict, provider: str, model_name: str) -> dict:
    input_data = get_effective_input_data(event)
    generated_cases = _normalize_test_cases(llm_output.get("test_cases", []))
    recovered_cases = _normalize_test_cases(input_data.get("test_cases", []))
    final_cases = generated_cases or recovered_cases

    artifact = QaTestCaseBundle(
        summary=_normalize_text(llm_output.get("summary", "")),
        test_cases=final_cases,
        generated_by=build_generated_by(provider, model_name, "test_case_generation"),
    )
    return artifact.model_dump()


def text_lists(llm_output: dict, *fields: str) -> dict[str, list[str]]:
    """The lists without the points that an earlier field already has: small models repeat themselves."""
    seen: set[str] = set()
    lists = {}
    for field in fields:
        items = [item for item in _normalize_text_list(llm_output.get(field, [])) if item.lower() not in seen]
        seen.update(item.lower() for item in items)
        lists[field] = items
    return lists


def build_requirements_analysis_artifact(event: dict, llm_output: dict, provider: str, model_name: str) -> dict:
    input_data = get_effective_input_data(event)
    requirements_under_test = _normalize_text_list(llm_output.get("requirements_under_test", [])) or extract_requirements_under_test(event)
    readiness_score = llm_output.get("readiness_score", 50)
    artifact = QaRequirementAnalysis(
        summary=_normalize_text(llm_output.get("summary", "")),
        requirements_under_test=requirements_under_test,
        **text_lists(
            llm_output, "clarity_findings", "questions_for_refinement", "coverage_gaps", "assumptions", "suggested_test_areas",
        ),
        risks=_normalize_risk_strings(llm_output.get("risks", [])),
        qa_priority=_normalize_text(llm_output.get("qa_priority") or "medium"),
        readiness_score=readiness_score,
        qa_health="green" if readiness_score >= 80 else "yellow" if readiness_score >= 50 else "red",
        source_context={
            "story_id": _normalize_text(str(input_data.get("story_id", ""))),
            "jira_key": _normalize_text(str(input_data.get("jira_key", ""))),
            "story_title": _normalize_text(str(input_data.get("story_title", ""))),
            "service_name": _normalize_text(str(input_data.get("service_name", event.get("service_name", "")))),
            "owner_team": _normalize_text(str(input_data.get("owner_team", ""))),
            "platforms": input_data.get("platforms", []) if isinstance(input_data.get("platforms", []), list) else [],
            "linked_services": input_data.get("linked_services", []) if isinstance(input_data.get("linked_services", []), list) else [],
        },
        generated_by=build_generated_by(provider, model_name, "requirements_analysis"),
    )
    return artifact.model_dump()


def build_test_case_review_artifact(event: dict, llm_output: dict, provider: str, model_name: str) -> dict:
    artifact = QaTestCaseReviewReport(
        summary=_normalize_text(llm_output.get("summary", "")),
        **text_lists(
            llm_output, "structure_issues", "clarity_issues", "duplicates", "missing_negative_cases", "coverage_issues",
            "improvement_actions",
        ),
        review_score=_normalize_text(llm_output.get("review_score", "")) or "needs_review",
        generated_by=build_generated_by(provider, model_name, "manual_test_case_review"),
    )
    return artifact.model_dump()


def build_test_plan_artifact(event: dict, llm_output: dict, provider: str, model_name: str) -> dict:
    artifact = QaTestPlan(
        summary=_normalize_text(llm_output.get("summary", "")),
        scope_in=_normalize_text_list(llm_output.get("scope_in", [])),
        scope_out=_normalize_text_list(llm_output.get("scope_out", [])),
        test_levels=_normalize_text_list(llm_output.get("test_levels", [])),
        priority_matrix=_normalize_text_list(llm_output.get("priority_matrix", [])),
        **text_lists(
            llm_output, "env_requirements", "test_data_needs", "entry_criteria", "exit_criteria", "staffing_notes", "dependencies",
        ),
        risks=_normalize_risk_strings(llm_output.get("risks", [])),
        generated_by=build_generated_by(provider, model_name, "test_plan"),
    )
    return artifact.model_dump()


def _reported_counts(event: dict, llm_output: dict) -> dict:
    """The numbers entered by the user. The model may only copy numbers from a text, such as the notes."""
    input_data = get_effective_input_data(event)
    entered = input_data.get("observed_results")
    if isinstance(entered, dict):
        counts = {key: entered[key] for key in ("passed", "failed", "blocked") if isinstance(entered.get(key), int)}
        if counts:
            return counts
    copied = llm_output.get("pass_fail_blocked")
    known = numbers("\n".join(texts(input_data)))
    return {key: value for key, value in copied.items() if value in known} if isinstance(copied, dict) else {}


def _entered_list(event: dict, key: str) -> list[str] | None:
    """A list entered by the user, or None when the task has no such list."""
    value = get_effective_input_data(event).get(key)
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        return _normalize_text_list(value)
    return None


# English, Russian and Ukrainian names of the severities that stop a release.
_BLOCKING_SEVERITY = re.compile(
    r"\b(high|critical|blocker|высок(ий|ая|ое)|критическ(ий|ая|ое)|критичн(ый|ая|ое|ий|а)|критично|блокер|блокирующ(ий|ая|ее)"
    r"|висок(ий|а|е)|блокуюч(ий|а|е))\b",
    re.IGNORECASE,
)


_MINOR_SEVERITY = re.compile(
    r"\b(low|medium|minor|trivial|низк(ий|ая|ое)|средн(ий|яя|ее)|незначительн(ый|ая|ое)|мелк(ий|ая|ое)|низьк(ий|а|е)|середн(ій|я|є))\b",
    re.IGNORECASE,
)


def _has_blocking_defect(event: dict) -> bool:
    return any(_BLOCKING_SEVERITY.search(defect) for defect in _entered_list(event, "open_defects") or [])


def has_only_minor_defects(event: dict) -> bool:
    """The user named the severity of every open defect, and nothing in the task sounds like a reason to stop a release."""
    defects = _entered_list(event, "open_defects") or []
    task_text = "\n".join(texts(get_effective_input_data(event)))
    return bool(defects) and all(_MINOR_SEVERITY.search(defect) for defect in defects) and not _BLOCKING_SEVERITY.search(task_text)


def _in_language_of_task(event: dict, english: str, russian: str) -> str:
    return russian if re.search("[а-яё]", "".join(texts(get_effective_input_data(event))), re.IGNORECASE) else english


def severity_note(event: dict) -> dict[str, str]:
    """Small models call any open defect critical. In the language of the task, because they copy the words."""
    if event.get("task_type") not in FACT_TASKS or not has_only_minor_defects(event):
        return {}
    return {"severity_of_open_defects": _in_language_of_task(
        event, "All open defects are of low or medium severity, they do not stop the release.",
        "Все открытые дефекты мелкие или средние, выпуск они не останавливают.",
    )}


_REFUSAL = re.compile(r"\bне\s+готов|\bнельзя\s+выпуск|\bnot\s+(yet\s+)?ready|\b(cannot|can't|must not|should not)\s+be\s+released", re.IGNORECASE)


def _soften(event: dict, summary: str, reasoning: list[str], must_fix: list[str], known: list[str]) -> tuple[str, list[str], list[str], list[str]]:
    """Take back what a small model says about minor defects against the decision and the entered severity."""
    keys = {key for defect in _entered_list(event, "open_defects") or [] for key in KEY.findall(defect)}
    minor = [item for item in must_fix if item in known or keys & set(KEY.findall(item))]
    if _REFUSAL.search(summary) or _BLOCKING_SEVERITY.search(summary):
        summary = _in_language_of_task(
            event, "The release is possible with caution: only defects of low or medium severity are open.",
            "Выпуск возможен с осторожностью: открыты только мелкие и средние дефекты.",
        )
    reasoning = [item for item in reasoning if not _REFUSAL.search(item) and not _BLOCKING_SEVERITY.search(item)]
    return summary, reasoning, [item for item in must_fix if item not in minor], known + [item for item in minor if item not in known]

def build_test_report_artifact(event: dict, llm_output: dict, provider: str, model_name: str) -> dict:
    # Facts entered by the user win over their retelling by the model.
    tested_scope = _entered_list(event, "executed_scope")
    not_tested_scope = _entered_list(event, "not_tested_scope")
    if tested_scope is None:
        tested_scope = _normalize_text_list(llm_output.get("tested_scope", []))
        not_tested_scope = not_tested_scope or _normalize_text_list(llm_output.get("not_tested_scope", []))
    signoff_status = _normalize_text(llm_output.get("signoff_status", "")) or "pending"
    if signoff_status == "not_ready" and has_only_minor_defects(event):
        signoff_status = "caution"

    artifact = QaTestReport(
        summary=_normalize_text(llm_output.get("summary", "")),
        tested_scope=tested_scope,
        not_tested_scope=not_tested_scope or [],
        pass_fail_blocked=_reported_counts(event, llm_output),
        key_defects=_entered_list(event, "open_defects") or _normalize_text_list(llm_output.get("key_defects", [])),
        blockers=_normalize_text_list(llm_output.get("blockers", [])),
        risks=_normalize_risk_strings(llm_output.get("risks", [])),
        quality_assessment=_normalize_text(llm_output.get("quality_assessment", "")),
        recommendation=_normalize_text(llm_output.get("recommendation", "")),
        signoff_status="not_ready" if _has_blocking_defect(event) else signoff_status,
        generated_by=build_generated_by(provider, model_name, "test_report"),
    )
    return artifact.model_dump()


def build_release_readiness_artifact(event: dict, llm_output: dict, provider: str, model_name: str) -> dict:
    release_decision = _normalize_text(llm_output.get("release_decision", "")) or "pending"
    decision_reasoning = _normalize_text_list(llm_output.get("decision_reasoning", []))
    summary = _normalize_text(llm_output.get("summary", ""))
    must_fix = _normalize_text_list(llm_output.get("must_fix_before_release", []))
    known_issues = _normalize_text_list(llm_output.get("acceptable_known_issues", []))
    if release_decision != "not_ready" and _has_blocking_defect(event):
        release_decision = "not_ready"
        decision_reasoning.insert(0, _in_language_of_task(
            event, "An open defect of high or critical severity blocks the release", "Открытый серьёзный или критический дефект останавливает выпуск",
        ))
    elif has_only_minor_defects(event) and release_decision in ("not_ready", "caution"):
        release_decision = "caution"
        summary, decision_reasoning, must_fix, known_issues = _soften(event, summary, decision_reasoning, must_fix, known_issues)
        decision_reasoning.insert(0, _in_language_of_task(
            event, "All open defects are of low or medium severity, they do not block the release by themselves",
            "Все открытые дефекты мелкие или средние, сами по себе они выпуск не останавливают",
        ))

    artifact = QaReleaseReadinessReport(
        summary=summary,
        release_decision=release_decision,
        decision_reasoning=decision_reasoning,
        must_fix_before_release=must_fix,
        acceptable_known_issues=known_issues,
        follow_up_actions=_normalize_text_list(llm_output.get("follow_up_actions", [])),
        generated_by=build_generated_by(provider, model_name, "release_readiness"),
    )
    return artifact.model_dump()


def build_structured_result(event: dict, llm_output: dict) -> dict:
    provider = llm_output.get("provider", event.get("model_provider", "stub"))
    model_name = llm_output.get("model_name", event.get("model_name", "stub-default"))
    task_type = event.get("task_type", "test_case_generation")

    if task_type == "requirements_analysis":
        artifact = build_requirements_analysis_artifact(event, llm_output, provider, model_name)
        handoff_prompt = build_test_case_handoff_prompt_from_artifact(artifact)
        if handoff_prompt:
            artifact["suggested_next_prompt"] = handoff_prompt
        artifact["artifact_type"] = "qa_requirement_analysis"
        return artifact

    if task_type == "manual_test_case_review":
        artifact = build_test_case_review_artifact(event, llm_output, provider, model_name)
        artifact["artifact_type"] = "qa_test_case_review_report"
        return artifact

    if task_type == "test_plan":
        artifact = build_test_plan_artifact(event, llm_output, provider, model_name)
        artifact["artifact_type"] = "qa_test_plan"
        return artifact

    if task_type == "test_report":
        artifact = build_test_report_artifact(event, llm_output, provider, model_name)
        artifact["artifact_type"] = "qa_test_report"
        return artifact

    if task_type == "release_readiness":
        artifact = build_release_readiness_artifact(event, llm_output, provider, model_name)
        artifact["artifact_type"] = "qa_release_readiness_report"
        return artifact

    artifact = build_test_case_bundle_artifact(event, llm_output, provider, model_name)
    artifact["artifact_type"] = "qa_test_case_bundle"
    return artifact
