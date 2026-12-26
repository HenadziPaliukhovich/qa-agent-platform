# Known Issues and Fix Log

## Purpose

This file tracks recurring bugs, root causes, fixes, and verification notes so the same mistake is less likely to happen again.

## Issue Log

### 2026-12-26 — problems found in a review of 1.0

- Status: fixed and verified on a running stack.
- Area: `backend/services`, `frontend`, `scripts`, `infra/backup`
- Views of the console drew themselves again on the same element, so the buttons kept the handlers with the old data. Open a view again with `reload()` of `main.js`, never by calling the view.
- Regular expressions and document libraries can need unlimited time or memory for a small file. New readers belong into `documents.py`, which runs in a separate process.
- The state of a task may change only from `running` to a final state; every update of it checks this.
- How to verify: `python -m pytest`, `python -m pytest tests_e2e`, `scripts/test_keep_data.sh`, `scripts/test_restore.sh`.

### 2026-12-26 — problems found while preparing 1.0

- Status: fixed and verified on a running stack.
- Area: `backend/services`, `docker-compose.yml`
- Russian documents were indexed with the English word rules, so "лимитов" did not find "лимит". The configuration `russian` handles both languages, but its stemmer takes "лимит", "кредит" and "депозит" for verbs; `SCORES` in `qa_rag_service/app.py` corrects this.
- A frequent word counted as much as a rare one. Fragments are now ranked by BM25 with the title of the document. With 200 documents that share many words, the right fragment was among the first five for 14 of 20 questions instead of 10, and the first for 13 instead of 7.
- A restart of `qa_llm_gateway` turned the running task into a template, and a restart of the database left it `running` forever. The orchestrator now waits about two minutes for other services and finds unfinished tasks again.
- `/ready` reported a broken queue after some minutes, because `bootstrap_connected()` of the Kafka client is false after it closes the first connection. A new connection is tried now.
- How to verify: `STUB_DELAY=20`, start two tasks, restart one container after another; both tasks end as `completed` without `fallback`.

### 2026-12-26 — problems found with a real model

- Status: fixed and verified with `llama3.2:3b` and `qwen2.5:3b` in Ollama.
- Area: `backend/services`, `backend/shared/normalization.py`, `docker-compose.yml`
- Names were changed: `PayHub` became `Pay Hub`, and some phrases were replaced with others. The text normalization no longer does this.
- Documents were not found: the domain search needed every word of the task in one fragment, and the shared search looked only at the service `qa-platform`. Now any word matches and the best fragments win.
- Only two task types used the domain knowledge, and none used the domain description or profile. Now all six do.
- Short or partly empty answers: Ollama now gets a JSON schema for each task type, with minimum and maximum list sizes.
- The answer had a random language: the prompt now names it at the very end when the letters of the task show it (Russian, Ukrainian, otherwise English for plain Latin letters).
- Answers without a GPU took longer than the timeout of 4 minutes. The limit is now 30 minutes.
- Kafka was reported as unhealthy on a busy computer, because its health check started a JVM. It is now a port check.
- How to verify: `TASK_TIMEOUT_SECONDS=1800 python -m pytest tests_e2e` against the stack from `docker-compose.ollama.yml`.

### 2026-12-25 — every task completed with a fallback artifact

- Status: fixed and runtime-verified with the stub model.
- Area: `backend/services/qa_llm_gateway`, `backend/services/qa_orchestrator`
- Symptom: tasks finished as `completed`, but always contained the deterministic template instead of a model answer.
- Root cause 1: the gateway imported helpers that do not exist in `backend/shared/normalization.py`, so it did not start; `/generate` itself was a placeholder that returned 501.
- Root cause 2: `handlers.py` read `output` from the gateway response, while the contract has `normalized_output`.
- Root cause 3: `RAG_SERVICE_URL` in compose already contained the path that `clients.py` appends, so knowledge search always returned 404.
- Root cause 4: the artifact schemas dropped `fallback`, `domain_id`, and `used_context`, so the problem was not visible in results.
- Fixes applied: the gateway calls Ollama again; the artifact and the completed event carry `fallback` and `fallback_reason`; the smoke scripts fail on fallback artifacts.
- How to verify: `python -m pytest` and `scripts/test_mvp_v2_chain.sh` against the stack from `docker-compose.stub.yml`.

### 2026-06-09 — requirements_analysis enrichment fields lost

- Status: fixed and runtime-verified.
- Area: `backend/services/qa_orchestrator`
- Symptom: `qa_requirement_analysis` returned only `requirements_under_test`, while `summary`, `clarity_findings`, `coverage_gaps`, `assumptions`, `questions_for_refinement`, `suggested_test_areas`, and `risks` stayed empty even after enrichment logic was added.
- Root cause 1: enrichment was applied after `build_structured_result`, but the final artifact was still rebuilt from raw `llm_output`.
- Root cause 2: `build_requirements_analysis_artifact()` always recalculated `requirements_under_test` from the event input instead of respecting enriched `llm_output` values.
- Root cause 3: a circular import between `clients.py` and `builders.py` blocked orchestrator startup during the fix rollout.
- Root cause 4: `QaRequirementAnalysis.risks` expected `List[str]`, but the builder used structured risk normalization and produced dict items.
- Root cause 5: `summary` could still be empty on the final return path, so a deterministic backfill was required in `handle_requirements_analysis()`.
- Fixes applied:
  - In `handlers.py`, enriched fields are copied back into `llm_output` and the artifact is rebuilt.
  - In `builders.py`, `build_requirements_analysis_artifact()` now uses `llm_output["requirements_under_test"]` when present, with fallback to `extract_requirements_under_test(event)`.
  - `get_effective_input_data()` was moved to `backend/services/qa_orchestrator/utils.py` to remove the circular import between `clients.py` and `builders.py`.
  - In `builders.py`, requirements analysis `risks` now use string normalization compatible with `QaRequirementAnalysis`.
  - In `handlers.py`, a final deterministic summary backfill is applied before returning the requirements analysis artifact.
  - `scripts/smoke_requirements_analysis.py` was updated into a regression script that verifies enriched sections, summary presence, and domain-specific scenarios.
- Runtime verification completed:
  - `qa_orchestrator` restarted successfully after the import fix.
  - Regression script `scripts/smoke_requirements_analysis.py` passed for five scenarios: status-code mapping, underspecified requirement, cross-service flow, deposit limits plus bonus, and ambiguous withdrawal flow.
  - Verified outputs now contain non-empty `summary`, `clarity_findings`, `coverage_gaps`, `assumptions`, `questions_for_refinement`, `suggested_test_areas`, and `risks`.

### Usage rule

When a bug is found and investigated, add or update an entry here with:

- symptom,
- actual root cause,
- concrete code fix,
- how to verify.
