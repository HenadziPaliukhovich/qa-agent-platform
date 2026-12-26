#!/usr/bin/env python3
"""Runs the evaluation set against a model and checks the answers with fixed rules, without another model.

    OLLAMA_URL=http://127.0.0.1:11434 python -m evals.run --model llama3.2:3b --out evals/results/llama.json

Every answer goes through the production path: the task prompt, the gateway and the artifact builder.
Only the search is skipped, each case brings its own knowledge. `--check FILE` repeats the checks on saved answers.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

CASES_FILE = Path(__file__).with_name("cases.json")

# Not written by the model, or not part of its text.
SERVICE_FIELDS = {
    "schema_version", "artifact_type", "generated_by", "fallback", "fallback_reason", "domain_id", "used_context",
    "source_context", "suggested_next_prompt", "qa_health", "processing_profile", "requirements_under_test",
}
# Fields with fixed values such as "not_ready"; they are English in every language.
CODE_FIELDS = {
    "id", "priority", "type", "signoff_status", "release_decision", "review_score", "qa_priority", "readiness_score",
    "test_levels", "priority_matrix",
}
PLACEHOLDERS = re.compile(r"\b(TBD|TODO|N/A|lorem|placeholder|not specified in the input|insert \w+ here)\b|\[[^\]]*\]|<[^>]*>", re.I)
NUMBER = re.compile(r"(?<![\w.,-])\d+(?:[.,]\d+)?")
# Defect keys and names such as PAY-812, PayHub, SALE15.
NAME = re.compile(r"\b(?:[A-Z]{2,}-\d+|[A-Z][a-z]+[A-Z]\w*|[A-Z]{3,}\d+)\b")
COMMON_NAMES = {"JavaScript", "MacOS", "PayPal", "MasterCard", "WiFi", "UTF8", "SHA256"}


def texts(value, skip=frozenset()) -> list[str]:
    if isinstance(value, dict):
        return [text for key, item in value.items() if key not in skip for text in texts(item, skip)]
    if isinstance(value, list):
        return [text for item in value for text in texts(item, skip)]
    return [str(value)] if value not in (None, "", []) else []


def numbers(text: str) -> set[float]:
    return {float(match.replace(",", ".")) for match in NUMBER.findall(text)}


def allowed_numbers(source: str) -> set[float]:
    """Numbers of the input, their neighbours for boundary values, and small counts."""
    entered = numbers(source)
    allowed = {float(count) for count in range(4)} | {24.0, 59.0}
    for number in entered:
        allowed |= {round(number + step, 2) for step in (0, 1, -1, 0.01, -0.01, 0.1, -0.1)}
    # Sums and differences: "128 executed", "12 left".
    allowed |= {round(a + b, 2) for a in entered for b in entered} | {round(abs(a - b), 2) for a in entered for b in entered}
    allowed.add(round(sum(entered), 2))
    return allowed


def check(case: dict, artifact: dict) -> dict[str, dict]:
    """Return {check name: {"score": 0..1, "detail": what is wrong}}."""
    source = "\n".join(texts([case["input"], case["domain"], case["knowledge"]]))
    if isinstance(case["input"].get("observed_results"), dict):
        source += f"\n{sum(case['input']['observed_results'].values())}"
    content = {key: value for key, value in artifact.items() if key not in SERVICE_FIELDS}
    everything = "\n".join(texts(content))
    prose = "\n".join(texts(content, CODE_FIELDS))
    result: dict[str, dict] = {}

    def add(name: str, problems: list, score: float | None = None) -> None:
        result[name] = {"score": (0.0 if problems else 1.0) if score is None else round(score, 2), "detail": problems}

    if artifact.get("fallback"):
        reason = [artifact.get("fallback_reason")]
        return {name: {"score": 0.0, "detail": reason} for name in ("schema", "language", "numbers", "names", "coverage", "text", "facts")}

    from backend.services.qa_llm_gateway.prompts import TASKS

    schema = TASKS[case["task_type"]]["schema"]["properties"]
    required = [name for name, field in schema.items() if field["type"] == "string" or field.get("minItems")]
    problems = [f"empty: {name}" for name in required if not artifact.get(name)]
    for test_case in artifact.get("test_cases") or []:
        problems += [f"{test_case['id']}: no {name}" for name in ("title", "steps", "expected_result") if not test_case.get(name)]
    add("schema", problems)

    cyrillic, latin = len(re.findall("[а-яё]", prose, re.I)), len(re.findall("[a-z]", prose, re.I))
    share = cyrillic / max(1, cyrillic + latin)
    # Product names stay in Latin letters in a Russian answer.
    in_language = share > 0.75 if case["language"] == "ru" else share < 0.01
    # English words in a Russian text, except those of the input.
    foreign = {
        word for word in re.findall(r"[a-z]{4,}", prose.lower()) if word not in source.lower()
    } if case["language"] == "ru" else set()
    other_letters = re.findall(r"[\u3040-\u9fff\u0600-\u06ff]", prose)
    problems = [f"English words: {', '.join(sorted(foreign))}"] if foreign else []
    if not in_language or other_letters:
        problems.append(f"{share:.0%} Cyrillic, {len(other_letters)} letters of other scripts")
    add("language", problems)

    if case["task_type"] == "test_case_generation":
        # Steps may use any test data; what the product does must come from the input.
        claims = "\n".join([artifact["summary"], *(f"{item['title']}\n{item['expected_result']}" for item in artifact["test_cases"])])
    else:
        claims = prose
    known_names = COMMON_NAMES | {name for name in NAME.findall(source)}
    without_names = NAME.sub(" ", re.sub(r"\bTC-\d+", " ", claims))
    add("numbers", sorted(numbers(without_names) - allowed_numbers(source)))
    invented = {name for name in NAME.findall(prose) if name not in known_names and name.lower() not in source.lower()}
    add("names", sorted(name for name in invented if not re.fullmatch(r"TC-\d+", name)))

    missing = [pattern for pattern in case["cover"] if not re.search(pattern, everything, re.I)]
    add("coverage", missing, 1 - len(missing) / len(case["cover"]))

    lines = [" ".join(text.lower().split()) for text in texts(content, CODE_FIELDS | {"steps", "preconditions", "expected_result"})]
    problems = [f"placeholder: {match.group(0)}" for match in PLACEHOLDERS.finditer(prose)]
    problems += sorted({f"repeated: {line[:80]}" for line in lines if len(line) > 12 and lines.count(line) > 1})
    add("text", problems)

    problems = []
    for name, value in case.get("equal", {}).items():
        problems += [] if artifact.get(name) == value else [f"{name} is {artifact.get(name)}"]
    for name, values in case.get("equal_any", {}).items():
        problems += [] if artifact.get(name) in values else [f"{name} is {artifact.get(name)}"]
    for name, value in case.get("not_equal", {}).items():
        problems += [] if artifact.get(name) != value else [f"{name} is {value}"]
    problems += [f"{name} is empty" for name in case.get("filled", []) if not artifact.get(name)]
    for name, pattern in case.get("field_cover", {}).items():
        problems += [] if re.search(pattern, "\n".join(texts(artifact.get(name))), re.I) else [f"{name} has no {pattern}"]
    if any(key in case for key in ("equal", "equal_any", "not_equal", "filled", "field_cover")):
        add("facts", problems)
    return result


def answer(case: dict, model: str, provider: str) -> dict:
    from backend.services.qa_llm_gateway import app as gateway
    from backend.services.qa_orchestrator import handlers
    from backend.services.qa_orchestrator.builders import build_task_prompt

    event = {
        "task_id": f"eval-{case['id']}", "task_type": case["task_type"], "model_provider": provider,
        "model_name": model, "input": case["input"], "domain": case["domain"],
    }
    prompt = build_task_prompt(case["input"], case["domain"], case["knowledge"])
    try:
        response = gateway.generate(gateway.GenerateRequest(
            task_type=case["task_type"], prompt=prompt, provider=provider, model_name=model,
        )).model_dump()
    except gateway.HTTPException as error:
        response = {"normalized_output": {}, "fallback_reason": str(error.detail)}
    return handlers._build_handler_result(event, response)["artifact"]


def print_summary(runs: list[dict]) -> None:
    names = ["schema", "language", "numbers", "names", "coverage", "text", "facts"]
    print(f"\n{'case':26}" + "".join(f"{name:>10}" for name in names) + f"{'seconds':>9}")
    for run in runs:
        cells = [f"{run['checks'][name]['score']:.2f}" if name in run["checks"] else "-" for name in names]
        print(f"{run['case']:26}" + "".join(f"{cell:>10}" for cell in cells) + f"{run['seconds']:9.0f}")
    means = []
    for name in names:
        scores = [run["checks"][name]["score"] for run in runs if name in run["checks"]]
        means.append(f"{sum(scores) / len(scores):.2f}" if scores else "-")
    print(f"{'mean':26}" + "".join(f"{mean:>10}" for mean in means) + f"{sum(run['seconds'] for run in runs) / len(runs):9.0f}")
    every = [item["score"] for run in runs for item in run["checks"].values()]
    print(f"\nTotal: {sum(every) / len(every):.3f} over {len(every)} checks in {len(runs)} answers")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default="llama3.2:3b")
    parser.add_argument("--provider", default="ollama")
    parser.add_argument("--case", action="append", help="run only the cases whose id contains this text")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--out", type=Path, help="save answers and checks as JSON")
    parser.add_argument("--check", type=Path, help="check the saved answers of this file, without a model")
    parser.add_argument("--fail-under", type=float, default=0, help="exit with an error when the total is lower")
    args = parser.parse_args()

    cases = {case["id"]: case for case in json.loads(CASES_FILE.read_text(encoding="utf-8"))}
    runs = []
    if args.check:
        runs = json.loads(args.check.read_text(encoding="utf-8"))["runs"]
        for run in runs:
            run["checks"] = check(cases[run["case"]], run["artifact"])
    else:
        chosen = [case for name, case in cases.items() if not args.case or any(part in name for part in args.case)]
        for case in chosen * args.repeat:
            started = time.monotonic()
            artifact = answer(case, args.model, args.provider)
            run = {"case": case["id"], "seconds": round(time.monotonic() - started, 1), "artifact": artifact}
            run["checks"] = check(case, artifact)
            runs.append(run)
            failed = {name: item["detail"] for name, item in run["checks"].items() if item["detail"]}
            print(f"{case['id']}: {run['seconds']} s {json.dumps(failed, ensure_ascii=False)}", flush=True)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps({"model": args.model, "runs": runs}, ensure_ascii=False, indent=1), encoding="utf-8")
    print_summary(runs)
    every = [item["score"] for run in runs for item in run["checks"].values()]
    if sum(every) / len(every) < args.fail_under:
        sys.exit(1)


if __name__ == "__main__":
    main()
