# Operations

All commands run in the folder of `docker-compose.yml`.

## State and logs

```bash
./scripts/status.sh                         # containers, readiness, newest backup
docker compose logs -f --tail 100           # all services
docker compose logs qa_task_api | grep '"level": "error"'
```

`GET /health` answers while the console process runs. `GET /ready` answers 200 only when the database and the queue accept work; use it for monitoring. Neither needs a login.

The logs are JSON lines with the time, the service, the user name, the path and the duration, without passwords and task texts. Docker keeps at most 3 files of 10 MB per container.

## What runs

| Container | Purpose | Memory without load | Limit |
|---|---|---|---|
| `qa_task_api` | Console, API, login. The only published service | 50–60 MB | 256 MB |
| `qa_orchestrator` | Takes tasks from the queue, one at a time | 45–60 MB | 256 MB |
| `qa_llm_gateway` | Prompts, calls to the model | 45 MB | 256 MB |
| `qa_rag_service` | Documents and search | 40–50 MB | 512 MB |
| `qa_result_service` | Stores results | 40–45 MB | 256 MB |
| `postgres` | All data | 40–60 MB | 512 MB |
| `kafka` | Queue | 320–330 MB | 768 MB |
| `backup` | Copies of the database | 2 MB | 256 MB |
| `ollama` | The model | about 3.3 GB with `llama3.2:3b` | none |

Measured on a 4-core computer that was busy with other work: with 5,000 tasks the task list answers in about 0.15 s and the search in about 0.4 s; the search in 1,200 fragments of 200 documents takes 0.07 s.

## Queue

Tasks run one after another, in the order of their creation. Five people who submit at once get five tasks, four of them wait and show how many are before them. A waiting or a running task can be cancelled; the next one starts right away.

After a crash or a restart the tasks continue: the database knows what was unfinished. A task that was running starts from the beginning. After three crashes in a row it is marked as failed, so that it does not block the others.

When Ollama does not answer, a task waits about two minutes for it. After that it ends with a template and can be run again with "Try again".

## Backups

The container `backup` saves the database to `./backups` when it starts and then every 24 hours, and keeps the newest 14 copies (`BACKUP_PATH`, `BACKUP_KEEP`, `BACKUP_INTERVAL_HOURS`). A copy is checked before it gets its final name. When there is no fresh copy, the container is `unhealthy`. Copies made before an upgrade (`before-upgrade-*`) are not deleted automatically.

The copies are on the same disk. **Copy the folder `backups` and the file `.env` to another computer regularly.** They contain your documents and the password hashes: keep them private.

```bash
./scripts/backup.sh                                       # a copy now
./scripts/restore.sh backups/qa-20260101T000000Z.dump     # replace all data with a copy
```

`restore.sh` checks the copy, saves the current state, and replaces the database only when the whole copy was read. Everybody has to log in again. A copy of an older version is upgraded.

**On a new computer:** clone the repository, put `.env` and the copy there, run `./scripts/start-all.sh`, then `./scripts/restore.sh FILE`.

## Change a password

**Of a user:** each user on the page Account; a lead creates a temporary password on the page Team.

**Nobody can log in as a lead:** the user must exist; the command prints a temporary password.

```bash
docker compose exec qa_task_api python -m backend.services.qa_task_api.reset_password admin
```

**Of the database:** it is stored in the database and in `.env`, change both.

```bash
docker compose exec postgres psql -U qa -d qa_agent -c '\password qa'
# put the same password into POSTGRES_PASSWORD in .env, then
./scripts/start-all.sh
```

Use letters and digits only: the password is part of a URL.

## Retention

By default everything is kept. `RETENTION_DAYS=180` deletes, once a day, finished tasks that were not changed for 180 days and never approved, and the text of documents that were deleted 180 days ago. The copies in `backups` still contain them until they rotate.

## Security

- Passwords are stored as scrypt hashes with a salt, sessions as SHA-256 of the cookie. A session ends after 7 days without use, after 30 days, with a new password, or when a lead removes the access.
- After 10 failed logins of one user from one address the login waits 15 minutes. 30 failures from one address or 100 for one user do the same.
- Every change needs a token that only the console has, and requests from other sites are refused.
- The containers run without root rights and capabilities where the image allows it, with a read-only file system for the services of this repository. The database and the queue are in a network without access to the outside.
- Everyone in the team sees all domains and tasks. Use separate installations for projects that must not see each other.

## Problems

| What you see | What to do |
|---|---|
| "Model is being downloaded" does not go away | `docker compose logs ollama_pull`. The download needs access to `ollama.com` |
| `db_migrate`: the database does not accept the password | `.env` was lost or replaced. Restore it, or [change the password](#change-a-password) with `docker compose exec postgres`, which needs none |
| Answers stop in the middle or ignore documents | Raise `OLLAMA_NUM_CTX`, or choose fewer documents |
| "The file could not be read in 60 seconds" or "needs too much memory" | Split the document, or save it as text, CSV or Markdown |
| The disk is full | `docker system df`, `du -sh backups`, `docker compose exec ollama ollama list` |
| `backup` is `unhealthy` | `docker compose logs backup`. Usually the folder is full or not writable |
