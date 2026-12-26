import json

from evals.run import CASES_FILE, check

CASE = {
    "task_type": "test_plan", "language": "en", "domain": {},
    "input": {"title": "Daily limit through PayHub", "requirement_text": "The limit is 500 EUR."},
    "knowledge": [], "cover": ["limit", "refund"],
}


def scores(**artifact):
    return {name: item["score"] for name, item in check(CASE, artifact).items()}


def test_good_and_bad_answers_are_told_apart():
    good = scores(summary="The limit of 500 EUR and the refund are tested through PayHub, also with 501 EUR.")
    assert [good[name] for name in ("language", "numbers", "names", "coverage", "text")] == [1, 1, 1, 1, 1]
    bad = scores(summary="Лимит 750 EUR работает через CardWorld", risks=["The same long line"] * 2, scope=["TBD"])
    assert [bad[name] for name in ("schema", "language", "numbers", "names", "coverage", "text")] == [0] * 6


def test_a_template_scores_nothing():
    assert set(scores(fallback=True, fallback_reason="down").values()) == {0}


def test_cases_cover_every_task_type_in_two_languages():
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert len({case["id"] for case in cases}) == len(cases)
    assert len({case["task_type"] for case in cases}) == 6
    assert {case["language"] for case in cases} == {"en", "ru"}
