"""Files for other tools: Markdown and CSV."""
import csv
import io
import re

CSV_COLUMNS = ["ID", "Title", "Preconditions", "Steps", "Expected Result", "Priority", "Type", "Tags"]

# A spreadsheet can run a cell that starts with one of these as a formula.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "＝", "＋", "－", "＠")

_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>|#])")

_METADATA_FIELDS = {
    "schema_version",
    "artifact_type",
    "summary",
    "generated_by",
    "fallback",
    "fallback_reason",
    "domain_id",
    "used_context",
    "unverified",
    "test_cases",
    # Calculated from the first readiness score. The console does not show it, so an editor cannot correct it.
    "qa_health",
}
_HEADINGS = {"pass_fail_blocked": "Test results"}


def _csv_cell(value: str) -> str:
    if value.lstrip().startswith(_FORMULA_PREFIXES) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{index}. {item}" for index, item in enumerate(items, start=1))


def _to_csv(columns: list[str], rows: list[list]) -> str:
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(columns)
    writer.writerows([_csv_cell(str(value)) for value in row] for row in rows)
    return output.getvalue()


def test_cases_to_csv(test_cases: list[dict]) -> str:
    """One row per test case, with a header row for column mapping on import."""
    return _to_csv(CSV_COLUMNS, [
        [
            case.get("id", ""),
            case.get("title", ""),
            "\n".join(case.get("preconditions") or []),
            _numbered(case.get("steps") or []),
            case.get("expected_result", ""),
            case.get("priority", ""),
            case.get("type", ""),
            ", ".join(case.get("tags") or []),
        ]
        for case in test_cases
    ])


def _labels(case: dict) -> list[str]:
    """Jira labels have no spaces."""
    return ["-".join(str(label).split()) for label in [case.get("type"), *(case.get("tags") or [])] if label]


def test_cases_to_jira(test_cases: list[dict]) -> str:
    """Jira "Import issues from CSV": one work item per test case, with everything else in the description."""
    rows = []
    for case in test_cases:
        parts = [
            ("Preconditions", "\n".join(f"* {item}" for item in case.get("preconditions") or [])),
            ("Steps", "\n".join(f"# {step}" for step in case.get("steps") or [])),
            ("Expected result", case.get("expected_result", "")),
        ]
        description = "\n\n".join(f"*{name}*\n{text}" for name, text in parts if text)
        # A summary in Jira holds 255 characters in one line.
        summary = " ".join(str(case.get("title", "")).split())[:255]
        rows.append([summary, "Task", str(case.get("priority", "")).capitalize(), description, " ".join(_labels(case))])
    return _to_csv(["Summary", "Issue Type", "Priority", "Description", "Labels"], rows)


def test_cases_to_testrail(test_cases: list[dict]) -> str:
    """TestRail "Import from CSV" with the template "Test Case (Text)"; the names are those of its standard fields."""
    types = {"functional": "Functional", "negative": "Functional", "boundary": "Functional", "resilience": "Destructive"}
    return _to_csv(["Section", "Title", "Type", "Priority", "Preconditions", "Steps", "Expected Result"], [
        [
            "QA Agent",
            " ".join(str(case.get("title", "")).split())[:250],
            types.get(str(case.get("type")), "Other"),
            str(case.get("priority", "")).capitalize(),
            "\n".join(case.get("preconditions") or []),
            _numbered(case.get("steps") or []),
            case.get("expected_result", ""),
        ]
        for case in test_cases
    ])


def test_cases_to_xray(test_cases: list[dict]) -> str:
    """Xray "Test Case Importer": one row per step, the rows of a test case share its number."""
    rows = []
    for number, case in enumerate(test_cases, start=1):
        steps = case.get("steps") or [""]
        for index, step in enumerate(steps):
            head = [
                " ".join(str(case.get("title", "")).split())[:255], "Manual", str(case.get("priority", "")).capitalize(),
                " ".join(_labels(case)), "\n".join(case.get("preconditions") or []),
            ] if index == 0 else [""] * 5
            # The expected result describes the end of the test case.
            rows.append([number, *head, step, "", case.get("expected_result", "") if index == len(steps) - 1 else ""])
    return _to_csv(
        ["Test ID", "Summary", "Test Type", "Priority", "Labels", "Description", "Action", "Data", "Expected Result"], rows,
    )


CSV_EXPORTS = {
    "csv": test_cases_to_csv,
    "jira": test_cases_to_jira,
    "testrail": test_cases_to_testrail,
    "xray": test_cases_to_xray,
}


def _text(value) -> str:
    """Result text comes from a model, so it must not add its own markup."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", " ".join(str(value).split()))


def _heading(field: str) -> str:
    return _HEADINGS.get(field) or field.replace("_", " ").capitalize().replace("Qa ", "QA ")


def _field_lines(value) -> list[str]:
    if isinstance(value, dict):
        if value.get("areas") == []:
            return []
        lines = []
        for key, item in value.items():
            if isinstance(item, list):
                item = ", ".join(str(part) for part in item)
            if item not in (None, ""):
                lines.append(f"- {_heading(key)}: {_text(item)}")
        return lines
    if isinstance(value, list):
        return [f"- {_text(item)}" for item in value]
    return [_text(value)] if value not in (None, "") else []


def _test_case_lines(case: dict) -> list[str]:
    lines = [f"### {_text(case.get('id', ''))}: {_text(case.get('title', ''))}", ""]
    lines.append(f"Priority: {_text(case.get('priority', ''))}. Type: {_text(case.get('type', ''))}.")
    if case.get("objective"):
        lines += ["", f"Objective: {_text(case['objective'])}"]
    if case.get("preconditions"):
        lines += ["", "Preconditions:", "", *_field_lines(case["preconditions"])]
    if case.get("steps"):
        lines += ["", "Steps:", "", _numbered([_text(step) for step in case["steps"]])]
    if case.get("expected_result"):
        lines += ["", f"Expected result: {_text(case['expected_result'])}"]
    return [*lines, ""]


def result_to_markdown(task_id: str, result: dict, title: str = "", domain_name: str = "") -> str:
    generated_by = result.get("generated_by") or {}
    lines = [
        f"# {_heading(str(result.get('artifact_type') or 'result'))}",
        "",
        *([f"- Title: {_text(title)}"] if title else []),
        f"- Task: {_text(task_id)}",
        f"- Generated by: {_text(generated_by.get('provider', 'unknown'))}, "
        f"{_text(generated_by.get('model_name', 'unknown'))}",
    ]
    if domain_name or result.get("domain_id"):
        lines.append(f"- Domain: {_text(domain_name or result['domain_id'])}")
    lines.append("")

    if result.get("fallback"):
        reason = _text(result.get("fallback_reason") or "unknown reason")
        lines += [f"> **Fallback:** the model gave no usable answer, this is a template. Reason: {reason}", ""]

    if result.get("summary"):
        lines += ["## Summary", "", _text(result["summary"]), ""]

    for field, value in result.items():
        if field in _METADATA_FIELDS:
            continue
        field_lines = _field_lines(value)
        if field_lines:
            lines += [f"## {_heading(field)}", "", *field_lines, ""]

    if result.get("test_cases"):
        lines += ["## Test cases", ""]
        for case in result["test_cases"]:
            lines += _test_case_lines(case)

    if result.get("used_context"):
        lines += ["## Used context", ""]
        lines += [f"- {_text(item.get('title') or item.get('context_file_id', ''))}" for item in result["used_context"]]
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
