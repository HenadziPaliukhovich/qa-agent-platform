# QA Agent Platform

![QA Agent Smoke](https://github.com/HenadziPaliukhovich/qa-agent-platform/actions/workflows/smoke.yml/badge.svg)

Starter repository scaffold for an event-driven multi-agent QA platform.

## CI

The repository includes a GitHub Actions health workflow at `.github/workflows/smoke.yml` that runs on every push and pull request to `main` and `develop`, and it can also be started manually from the Actions tab with `workflow_dispatch`.

The `unit` job checks for unused imports and runs the unit tests. The `health` job brings up the compose stack with a stub model instead of Ollama (`docker-compose.stub.yml`), seeds the default domain, runs the requirements analysis regression and all six task types, and uploads `openapi.json` and the service logs as an artifact for investigation.

## Unit tests

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```

## Running without Ollama

`docker-compose.stub.yml` replaces Ollama with a stub that returns fixed answers through the same gateway code:

```bash
docker compose -f docker-compose.yml -f docker-compose.stub.yml up -d --build
make seed-domain
bash scripts/test_mvp_v2_chain.sh
```

## Model provider

The LLM gateway supports Ollama only. Set `OLLAMA_URL` to use an instance other than the one on the host (`http://host.docker.internal:11434`). Any other `model_provider` is rejected by the gateway with HTTP 400.

When the gateway fails or the model returns nothing usable, the task still completes, but with a template. Such results have `"fallback": true` and a `fallback_reason`, both in the artifact and in the `qa.agent.task.completed` event.

If a task cannot be queued in Kafka, `POST /api/tasks` returns HTTP 503 and the task is stored as `failed`.

## Working with finished tasks

The same actions are available in the console (`frontend/apps/qa-console/index.html`).

| Request | Purpose |
|---|---|
| `GET /api/tasks` | List tasks, newest first. Filters: `task_type`, `state`, `domain_id`, `fallback=true` or `false`. Paging: `limit` (up to 100) and `offset`; the response contains `total`. |
| `GET /api/tasks/{task_id}/export?format=markdown` | Download the result of a completed task as Markdown. |
| `GET /api/tasks/{task_id}/export?format=csv` | Download generated test cases as CSV. |
| `POST /api/tasks/{task_id}/retry` | Run a failed task, or one with a fallback result, again. This creates a new task with the same request; the response and the created event contain `retry_of`. |

The CSV file is UTF-8 with one row per test case and the columns `ID`, `Title`, `Preconditions`, `Steps`, `Expected Result`, `Priority`, `Type`, `Tags`. Map these columns when you import the file into a test management system. Steps are numbered lines in one cell. A cell that a spreadsheet would run as a formula gets a leading apostrophe.

## Network access

The services have no authentication, so the compose file publishes all ports on `127.0.0.1` only.

## Local smoke suite

Use the local smoke flow for the real end-to-end QA agent check with migrations, orchestrator, LLM gateway, and Ollama-backed task execution.

### Full smoke run

```bash
make smoke-up
make seed-domain
make smoke
make smoke-logs
```

This flow brings up infrastructure and services, applies migrations, seeds an active default domain, runs smoke across 6 task types, and writes the final execution details to `smoke-task.log`.

The seeded default domain is:
- `domain_id=11111111-1111-1111-1111-111111111111`
- `slug=payments`
- `status=active`

### One-task smoke

For a faster local check, run smoke against a single task type.

```bash
make seed-domain
make smoke-one-test-case
make smoke-logs
```

Supported task-type shortcuts are exposed in the `Makefile` for `test_case_generation`, `requirements_analysis`, `manual_test_case_review`, `test_plan`, `test_report`, and `release_readiness`.
