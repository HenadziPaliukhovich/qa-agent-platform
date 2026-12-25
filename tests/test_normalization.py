import pytest

from backend.shared.normalization import extract_json_from_text, normalize_risk_strings, normalize_test_cases


@pytest.mark.parametrize("text", [
    '{"a": [1]}',
    '```json\n{"a": [1]}\n```',
    'Here you go: {"a": [1]} Hope this helps {really}',
    '{"a": [1',
    {"a": [1]},
])
def test_extract_json_from_text(text):
    assert extract_json_from_text(text) == {"a": [1]}


@pytest.mark.parametrize("text", ["", "no json", None, 5])
def test_extract_json_from_text_without_json(text):
    assert extract_json_from_text(text) is None


def test_normalize_test_cases_skips_untitled_and_numbers_the_rest():
    cases = normalize_test_cases(["First", {"steps": ["x"]}, {"title": "Third", "steps": ["Open", "Close"]}])
    assert [(case["id"], case["title"]) for case in cases] == [("TC-001", "First"), ("TC-003", "Third")]


def test_normalize_risk_strings():
    risks = [{"title": "Outage", "severity": "HIGH", "description": "No failover"}, "Plain"]
    assert normalize_risk_strings(risks) == ["Outage (high): No failover", "Plain (medium)"]
