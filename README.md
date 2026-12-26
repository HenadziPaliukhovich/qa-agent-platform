# QA Agent Platform

![QA Agent Smoke](https://github.com/HenadziPaliukhovich/qa-agent-platform/actions/workflows/smoke.yml/badge.svg)

A QA assistant that runs on your computer. You describe a task in the console, a local model (Ollama) answers with the knowledge of your product, and you read, download or continue with the result. Nothing is sent to an external AI service.

| Task | You enter | You get |
|---|---|---|
| Requirements analysis | Requirement, acceptance criteria | Unclear wording, gaps, risks, questions, test areas |
| Test cases | Requirement, acceptance criteria | Test cases with steps and expected results, also as CSV |
| Test case review | Existing test cases | Structure and clarity issues, duplicates, missing cases |
| Test plan | Scope, platforms, people and dates | Scope, priorities, environments, entry and exit criteria |
| Test report | Tested areas, numbers, defects | Report with an assessment and a sign-off status |
| Release readiness | Release scope, numbers, defects | Decision with reasons, what to fix first |

## Quick start

You need Docker with Compose v2, about 8 GB of memory for Docker and 15 GB of disk space.

```bash
git clone https://github.com/HenadziPaliukhovich/qa-agent-platform.git
cd qa-agent-platform
docker compose -f docker-compose.yml -f docker-compose.ollama.yml up -d --build
```

Open <http://127.0.0.1:8001>. The first start downloads the model `llama3.2:3b` (2 GB). Until it is ready, the console shows a message at the top.

In the console:

1. Create a domain, a product area such as "Payments".
2. Add its knowledge: rules, limits, specifications. Paste the text or load a text file. A document can belong to one domain or to all domains.
3. Choose the task type, fill in the form and run the task. The page shows the progress. You can close it, the result stays in the task list.
4. Read the result and the documents it used, download it as Markdown or CSV, or continue: an analysis leads to test cases, test cases to a review, a report to a release decision.

Stop with `./scripts/stop-all.sh`. Domains, documents, tasks and models are kept.

### Speed and choice of the model

Without a GPU, one answer of the default model takes several minutes, and longer on a busy computer. Tasks run one after another.

**Mac:** a container cannot use the GPU. The Ollama application is much faster:

```bash
ollama pull llama3.2:3b
docker compose up -d --build
```

Without `docker-compose.ollama.yml` the stack uses Ollama on your computer. `./scripts/start-all.sh` makes this choice for you. On Linux, Ollama on the host must listen for containers (`OLLAMA_HOST=0.0.0.0`), so the container is simpler.

**Another model:** larger models give better answers. Every installed model can be chosen in the console. To change the default one:

```bash
OLLAMA_MODEL=qwen2.5:3b docker compose -f docker-compose.yml -f docker-compose.ollama.yml up -d
```

The answer of a small model is a draft: check it before you use it. For requirements in Russian, `qwen2.5:3b` wrote cleaner text than the default model in our runs; its license does not allow commercial use.

If the model does not appear, see `docker compose -f docker-compose.yml -f docker-compose.ollama.yml logs ollama_pull`.

### Settings

Set these variables in the shell or in a `.env` file next to `docker-compose.yml`.

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_MODEL` | `llama3.2:3b` | Default model |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Another Ollama instance, used without `docker-compose.ollama.yml` |
| `OLLAMA_NUM_CTX` | `8192` | Context size in tokens. More knowledge per task needs more memory. |
| `CONSOLE_PORT` | `8001` | Port of the console and the API |
| `ORCHESTRATOR_PORT`, `LLM_GATEWAY_PORT`, `RESULT_SERVICE_PORT`, `RAG_SERVICE_PORT`, `POSTGRES_PORT`, `REDIS_PORT`, `KAFKA_PORT`, `ZOOKEEPER_PORT` | 8002, 8003, 8004, 8005, 5432, 6379, 9092, 2181 | Change one when the port is taken |

### Update from a version without the `postgres_data` volume

Earlier versions kept the database in an unnamed volume. Before the first `docker compose up` after the update, run `./scripts/keep-postgres-data.sh`, or start with `./scripts/start-all.sh`, which does it for you. The old volume is not deleted.

## CI

The repository includes a GitHub Actions health workflow at `.github/workflows/smoke.yml` that runs on every push and pull request to `main` and `develop`, and it can also be started manually from the Actions tab with `workflow_dispatch`.

The `unit` job checks for unused imports and runs the unit tests. The `health` job brings up the compose stack with a stub model instead of Ollama (`docker-compose.stub.yml`), seeds the default domain, runs the requirements analysis regression, all six task types and the user journey in a browser (`tests_e2e`), and uploads `openapi.json` and the service logs as an artifact for investigation. The `real-model` job repeats the task types and the journey with Ollama and the default model. It runs only when the workflow is started manually.

## Unit tests

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```

## Browser test

The test goes through the whole journey in a running stack:

```bash
pip install -r requirements-e2e.txt
playwright install chromium
python -m pytest tests_e2e
```

With a real model, allow more time per task: `TASK_TIMEOUT_SECONDS=1200 python -m pytest tests_e2e`.

## Running without Ollama

`docker-compose.stub.yml` replaces Ollama with a stub that returns fixed answers through the same gateway code:

```bash
docker compose -f docker-compose.yml -f docker-compose.stub.yml up -d --build
make seed-domain
bash scripts/test_mvp_v2_chain.sh
```

## Model answers

The LLM gateway supports Ollama only. Any other `model_provider` is rejected with HTTP 400. Each task type has its own instructions and a JSON schema that Ollama enforces (`backend/services/qa_llm_gateway/prompts.py`). `GET /api/models` tells whether Ollama runs and which models it has. A task without `model_name` uses the default model.

The prompt contains the domain description, its instructions for the model and the best matching fragments of its documents, then of the documents for all domains. The result lists them in `used_context`. In a test report, the numbers, tested areas and defects are the ones you enter, not the ones the model writes. An open defect with the word `high`, `critical` or `blocker` always gives the status `not_ready`.

When the gateway fails or the model returns nothing usable, the task still completes, but with a template. Such results have `"fallback": true` and a `fallback_reason`, both in the artifact and in the `qa.agent.task.completed` event.

If a task cannot be queued in Kafka, `POST /api/tasks` returns HTTP 503 and the task is stored as `failed`.

## Working with finished tasks

The same actions are available in the console.

| Request | Purpose |
|---|---|
| `GET /api/tasks` | List tasks, newest first. Filters: `task_type`, `state`, `domain_id`, `fallback=true` or `false`. Paging: `limit` (up to 100) and `offset`; the response contains `total`. |
| `GET /api/tasks/{task_id}/export?format=markdown` | Download the result of a completed task as Markdown. |
| `GET /api/tasks/{task_id}/export?format=csv` | Download generated test cases as CSV. |
| `POST /api/tasks/{task_id}/retry` | Run a failed task, or one with a fallback result, again. This creates a new task with the same request, or with another model when `model_name` is given; the response and the created event contain `retry_of`. |

The CSV file is UTF-8 with one row per test case and the columns `ID`, `Title`, `Preconditions`, `Steps`, `Expected Result`, `Priority`, `Type`, `Tags`. Map these columns when you import the file into a test management system. Steps are numbered lines in one cell. A cell that a spreadsheet would run as a formula gets a leading apostrophe.

## Network access

The services have no authentication, so the compose file publishes all ports on `127.0.0.1` only. The console uses only the address it is served from, and no service accepts requests from pages of other sites.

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
