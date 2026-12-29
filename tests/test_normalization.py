import pytest

from backend.shared.normalization import extract_json_from_text, normalize_risk_strings, normalize_test_cases, normalize_text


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


def test_normalize_test_cases_keeps_optional_fields():
    case = normalize_test_cases([{
        "title": "Pay", "priority": "Critical", "type": "negative", "preconditions": ["Signed in."],
        "steps": ["Click Pay", "Click Pay"],
    }])[0]
    assert (case["priority"], case["type"], case["preconditions"]) == ("high", "negative", ["Signed in"])
    assert case["steps"] == ["Click Pay", "Click Pay"]


def test_normalize_test_cases_ignores_invalid_priority():
    assert "priority" not in normalize_test_cases([{"title": "Pay", "priority": "P1"}])[0]


@pytest.mark.parametrize("text, expected", [
    ('{"a": ["x", "y', {"a": ["x"]}),
    ('{"cases": [{"title": "One", "steps": ["s1", "s2"]}, {"title": "Tw', {"cases": [{"title": "One", "steps": ["s1", "s2"]}]}),
    ('{"a": "brace } in [ text", "b": [{"c": 1}, {"c"', {"a": "brace } in [ text", "b": [{"c": 1}]}),
])
def test_cut_answer_keeps_the_complete_part(text, expected):
    assert extract_json_from_text(text) == expected


@pytest.mark.parametrize("text", ["PayHub on iPhone and iOS", "Client crashes or data loss", "userId"])
def test_normalize_text_keeps_names_and_meaning(text):
    assert normalize_text(text) == text


def test_test_cases_have_different_ids_and_no_none():
    cases = normalize_test_cases([
        {"title": "One"}, {"title": None}, {"id": "TC-001", "title": "Two", "steps": "Open\nPay", "expected_result": None},
        {"id": None, "title": "Three"}, {"id": "TC-004", "title": "Four"},
    ])
    assert [case["title"] for case in cases] == ["One", "Two", "Three", "Four"]
    assert len({case["id"] for case in cases}) == 4
    assert cases[1]["steps"] == ["Open", "Pay"]
    assert cases[1]["expected_result"] == ""
