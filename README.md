# QA Agent Platform

![QA Agent Smoke](https://github.com/HenadziPaliukhovich/qa-agent-platform/actions/workflows/smoke.yml/badge.svg)

A QA assistant for a QA lead and the team. You describe a task in the console, a model on your own computer (Ollama) answers with the knowledge of your product, and you edit, approve and export the result. Nothing is sent to an external AI service unless you [set one up](#an-external-model).

| Task | You enter | You get |
|---|---|---|
| Requirements analysis | Requirement, acceptance criteria | Unclear wording, gaps, risks, questions, test areas |
| Test cases | Requirement, acceptance criteria | Test cases with steps and expected results, also as CSV |
| Test case review | Existing test cases | Structure and clarity issues, duplicates, missing cases |
| Test plan | Scope, platforms, people and dates | Scope, priorities, environments, entry and exit criteria |
| Test report | Tested areas, numbers, defects | Report with an assessment and a sign-off status |
| Release readiness | Release scope, numbers, defects | Decision with reasons, what to fix first |

## Quick start

You need Docker with Compose 2.24 or newer, about 8 GB of memory for Docker and 15 GB of disk space.

```bash
git clone https://github.com/HenadziPaliukhovich/qa-agent-platform.git
cd qa-agent-platform
./scripts/start-all.sh
```

The script writes random passwords to `.env`, builds and starts everything and waits until it is ready. Open <http://127.0.0.1:8001> and log in as `admin` with `ADMIN_PASSWORD` from `.env`. You choose your own password at the first login.

The first start downloads the model `llama3.2:3b` (2 GB). Until it is ready, the console shows a message at the top.

In the console:

1. **Domains:** create a product area such as "Payments", with instructions for the model if it needs any.
2. **Knowledge:** upload the rules, limits and specifications: PDF, DOCX, XLSX, CSV, HTML, Markdown and other text files up to 25 MB. A document belongs to one domain or to all. When you upload a file with the name of an existing document, the console asks whether to replace it. "Test the search" shows which fragments the model would get for a question.
3. **New task:** choose the type, fill in the form, add a story such as "PAY-120" to keep related tasks together, choose one of the installed models and run it. You can close the page or cancel the task.
4. **Work:** read the result and the documents it used, correct it, approve it. Every change is a new version, and every version can be compared and restored. An approval belongs to one version. Continue from a result: an analysis leads to test cases, test cases to a review, a report to a release decision. "Change input and run again" starts from the same input.
5. **Team** (for leads): add people. Everyone sees all domains, documents and tasks. A lead also approves results, archives domains, deletes any task and manages the team.

Stop with `./scripts/stop-all.sh`, look at the state with `./scripts/status.sh`. Nothing is lost.

### Export

A result can be copied or downloaded as Markdown. Test cases also as CSV, UTF-8 with a header row:

| Export | For | Notes |
|---|---|---|
| CSV for a spreadsheet | Excel, Google Sheets, other tools | One row per test case: `ID`, `Title`, `Preconditions`, `Steps`, `Expected Result`, `Priority`, `Type`, `Tags` |
| CSV for Jira | "Import issues from CSV" | One work item per test case. Change `Issue Type` during the import if your project has a type for test cases |
| CSV for TestRail | "Import from CSV", template "Test Case (Text)" | The columns have the names of the standard fields |
| CSV for Xray | "Test Case Importer" | One row per step, rows with the same `Test ID` are one test |

The columns follow the documentation of these tools; the import itself was not tried in them. The file for a spreadsheet starts with a byte order mark, so that Excel shows all letters correctly. A cell that a spreadsheet would run as a formula gets a leading apostrophe.

### Speed and choice of the model

Without a GPU, one answer of the default model takes several minutes, and longer on a busy computer. Tasks run one after another; the console shows how many are before yours.

**Mac:** a container cannot use the GPU. The Ollama application is much faster. Install it and run `ollama pull llama3.2:3b` before the first `./scripts/start-all.sh`, which then uses it. Later: remove `:docker-compose.ollama.yml` from `COMPOSE_FILE` in `.env` and start again. On Linux, Ollama on the host must listen for containers (`OLLAMA_HOST=0.0.0.0`), so the container is simpler.

**Another model:** larger models give better answers. Install one, and everybody can choose it in the console:

```bash
docker compose exec ollama ollama pull qwen2.5:7b
```

`OLLAMA_MODEL` in `.env` changes the default one. The answer of a small model is a draft: check it before you use it. See [Quality of the answers](#quality-of-the-answers).

If the model does not appear, see `docker compose logs ollama_pull`.

### An external model

Off by default. An operator can add any service with an OpenAI-compatible API, for example a server with a GPU in your network:

```bash
OPENAI_BASE_URL=https://llm.example.com/v1
OPENAI_API_KEY=...
OPENAI_MODELS=model-a,model-b
```

When a user picks one of these models, **the text of the task and the matching fragments of your documents are sent to that address**. The console says so next to the model. Everything else stays on your computer. The service may charge for it.

### For a team: HTTPS

By default only this computer can open the console. On a server with a domain name, add to `.env`:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.ollama.yml:docker-compose.https.yml
DOMAIN=qa.example.com
```

Run `./scripts/start-all.sh`. Caddy gets a certificate and renews it; ports 80 and 443 must be reachable. The database, the queue and the internal services are never published. Do not open the port of the console itself to a network: passwords would travel unencrypted.

### Only for your own devices: Tailscale

Without a domain and open ports: install [Tailscale](https://tailscale.com) on this computer and on the other devices, and add `docker-compose.tailscale.yml` to `COMPOSE_FILE` in `.env`:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml
```

```bash
./scripts/start-all.sh
tailscale serve --bg --https=443 http://127.0.0.1:8001
```

The console opens at `https://<computer>.<network>.ts.net` for devices of your Tailscale network. The login works only over this address.

### Settings

`.env` next to `docker-compose.yml`. Run `./scripts/start-all.sh` after a change.

| Variable | Default | Purpose |
|---|---|---|
| `POSTGRES_PASSWORD` | random | Password of the database. [How to change it](docs/OPERATIONS.md#change-a-password) |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | `admin`, random | The first user, used only while there are no users |
| `COMPOSE_FILE` | chosen by `start-all.sh` | Parts of the stack: `docker-compose.ollama.yml`, `docker-compose.https.yml` |
| `OLLAMA_MODEL` | `llama3.2:3b` | Default model |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Another Ollama instance, used without `docker-compose.ollama.yml` |
| `OLLAMA_NUM_CTX` | `8192` | Context size in tokens. More knowledge per task needs more memory |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODELS` | empty | [An external model](#an-external-model) |
| `CONSOLE_PORT`, `CONSOLE_BIND` | `8001`, `127.0.0.1` | Address of the console |
| `DOMAIN`, `HTTP_PORT`, `HTTPS_PORT` | empty, 80, 443 | [HTTPS](#for-a-team-https) |
| `BACKUP_PATH`, `BACKUP_KEEP`, `BACKUP_INTERVAL_HOURS` | `./backups`, 14, 24 | [Backups](docs/OPERATIONS.md#backups) |
| `RETENTION_DAYS` | `0`: keep everything | [Retention](docs/OPERATIONS.md#retention) |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

### Upgrade

```bash
git pull
./scripts/start-all.sh
```

Before the database changes, a copy is saved to `backups/before-upgrade-*.dump`. What changed: [CHANGELOG.md](CHANGELOG.md).

**From a version before 1.0:** domains, documents, tasks and results are kept. The script creates `.env`, replaces the old fixed password of the database, and creates the user `admin`. Two containers that are no longer needed (Zookeeper and Redis) are removed. Ports other than the console are no longer published, and the API needs a login.

Backups, restore, monitoring and recovery: [docs/OPERATIONS.md](docs/OPERATIONS.md).

## CI

The repository includes a GitHub Actions health workflow at `.github/workflows/smoke.yml` that runs on every push and pull request to `main` and `develop`, and it can also be started manually from the Actions tab with `workflow_dispatch`.

The `unit` job checks for unused imports and known vulnerabilities and runs the unit tests. The `health` job upgrades a database of the first version, brings up the stack with a stub model instead of Ollama (`docker-compose.stub.yml`), runs the user journeys in a browser (`tests_e2e`), the requirements analysis regression, all six task types, and a backup with a restore. It uploads `openapi.json` and the service logs. The `real-model` job repeats the journeys and the task types with Ollama and the default model. It runs only when the workflow is started manually.

## Unit tests

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```

## Browser test

The tests go through the journeys of a lead and a member in a running test stack. They change the password of the first user to `ADMIN_PASSWORD` + `-changed`, and create domains and tasks:

```bash
pip install -r requirements-e2e.txt
playwright install chromium
python -m pytest tests_e2e
```

With a real model, allow more time per task: `TASK_TIMEOUT_SECONDS=1200 python -m pytest tests_e2e`.

## Running without Ollama

`docker-compose.stub.yml` replaces Ollama with a stub that returns fixed answers through the same gateway code. In `.env`: `COMPOSE_FILE=docker-compose.yml:docker-compose.stub.yml`. `STUB_DELAY=20` makes an answer take 20 seconds, to look at the queue.

```bash
./scripts/start-all.sh
QA_PASSWORD=... bash scripts/test_mvp_v2_chain.sh
```

## Model answers

The LLM gateway supports `ollama` and, when it is set up, `openai`. Any other `model_provider` is rejected with HTTP 400. Each task type has its own instructions and a JSON schema that Ollama enforces (`backend/services/qa_llm_gateway/prompts.py`). `GET /api/models` tells whether Ollama runs and which models it has. A task without `model_name` uses the default model.

The prompt contains the domain description, its instructions for the model and the best matching fragments of its documents and of the documents for all domains, as many as fit into the context. The result lists them in `used_context`. A task whose text alone does not fit is refused. In a test report, the numbers, tested areas and defects are the ones you enter, not the ones the model writes. An open defect with the word `high`, `critical` or `blocker`, or its Russian or Ukrainian equivalent such as `критический`, always gives the status `not_ready`.

When the gateway fails or the model returns nothing usable, the task still completes, but with a template. Such results have `"fallback": true` and a `fallback_reason`, both in the artifact and in the `qa.agent.task.completed` event.

If a task cannot be queued in Kafka, `POST /api/tasks` returns HTTP 503 and the task is stored as `failed`.

### Quality of the answers

`evals/` holds 12 tasks in English and Russian for all six task types. Fixed rules check every answer, no other model judges it: complete structure, language, no numbers or names that are not in the input, required topics, repeated or empty phrases, and known facts such as a release decision.

```bash
pip install -r requirements-dev.txt
OLLAMA_URL=http://127.0.0.1:11434 python -m evals.run --model llama3.2:3b --out evals/results/llama.json
```

The changes of version 1.0 in the prompts and in the processing of the answers were measured with `llama3.2:3b` on eight of the twelve tasks, one run each:

| Check | Before | After |
|---|---|---|
| Complete structure | 1.00 | 1.00 |
| Language | 0.88 | 0.88 |
| No invented numbers | 1.00 | 1.00 |
| No invented names | 0.88 | 1.00 |
| Required topics | 0.85 | 0.94 |
| No repetitions or placeholders | 0.75 | 1.00 |
| Known facts (3 tasks) | 1.00 | 1.00 |
| All 51 checks | 0.90 | 0.97 |

Read this with care: the prompts were improved with the same tasks, and one run of a model differs from the next. The rules do not see whether a test case makes sense: in the same runs the model confused the purchase limit with the balance of the account. Russian answers of this model still contain a damaged word now and then. A result is a draft until a person has read it. The console names defect keys and, in reports and release decisions, numbers that are neither in the task nor in the documents.

## API

The console uses the same API; its description is at `/docs` after the login. A script logs in with `POST /api/auth/login`, keeps the cookie and sends the returned `csrf_token` as the header `X-CSRF-Token` with every change. `scripts/session.py` does this for Python and curl:

```bash
export QA_USER=admin QA_PASSWORD=...
python3 scripts/session.py > session.curl && chmod 600 session.curl
curl --config session.curl "http://127.0.0.1:8001/api/tasks?q=limit&review=approved"
python3 scripts/ingest_knowledge.py docs/*.md   # documents for all domains
```

| Request | Purpose |
|---|---|
| `GET /api/tasks` | List tasks, newest first. Filters: `q` (search), `task_type`, `state`, `domain_id`, `story`, `review` (`draft`, `approved`), `mine`, `fallback`. Paging: `limit` (up to 100) and `offset`; the response contains `total`. |
| `PUT /api/tasks/{task_id}/result` | Save a corrected result as a new version. `base_version` prevents overwriting the change of somebody else (HTTP 409). |
| `GET /api/tasks/{task_id}/versions` | All versions of the result. `POST .../versions/{version}/restore` makes an old one current. |
| `POST /api/tasks/{task_id}/approval` | Approve a version, or withdraw the approval. For leads. |
| `POST /api/tasks/{task_id}/cancel` | Cancel a waiting or running task. |
| `POST /api/tasks/{task_id}/retry` | Run a failed or cancelled task, or one with a fallback result, again as a new task, also with another `model_name`. |
| `GET /api/tasks/{task_id}/export?format=markdown` | Download the result; also `csv`, `jira`, `testrail` and `xray`. |

## Local smoke suite

Use the local smoke flow for the end-to-end check of all task types from the command line.

### Full smoke run

```bash
make smoke-up
make seed-domain
export QA_PASSWORD=...   # of the user admin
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
QA_PASSWORD=... make smoke-one-test-case
make smoke-logs
```

Supported task-type shortcuts are exposed in the `Makefile` for `test_case_generation`, `requirements_analysis`, `manual_test_case_review`, `test_plan`, `test_report`, and `release_readiness`.
