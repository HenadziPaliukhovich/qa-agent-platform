# Changelog

Versions follow [Semantic Versioning](https://semver.org).

## 1.0.0

The first version for daily use by a team. How to upgrade: [README](README.md#upgrade). Existing domains, documents, tasks and results are kept.

### Changes that need attention

- The console and the API need a login. The first user is `admin` with `ADMIN_PASSWORD` from `.env`. Scripts log in as described in the README.
- Secrets come from `.env`, which `scripts/start-all.sh` creates. The fixed password of the database is replaced during the upgrade.
- Only the console is published. The ports of the database, the queue and the internal services are gone.
- Zookeeper and Redis are removed: Kafka runs without Zookeeper, and nothing used Redis.

### Added

- Users with the roles lead and member, temporary passwords, protection against password guessing.
- Editing a result, versions with comparison and restore, approval of a version.
- Stories that group tasks, search in tasks and results, filters for drafts, approved results and own tasks.
- Running a task again with changed input. Cancelling a waiting or running task. Position in the queue and progress.
- Upload of PDF, DOCX, XLSX, CSV and HTML documents, replacing and editing documents, a preview of the search.
- CSV files for Jira, TestRail and Xray. Copy as Markdown.
- An optional external model through an OpenAI-compatible API, off by default.
- Daily backups with rotation, restore, a copy before every upgrade, retention.
- HTTPS with Caddy, security headers, limits for requests, memory and logs, containers with fewer rights.
- An evaluation set for models and prompts.
- A warning about defect keys and numbers in an answer that are neither in the task nor in the documents.
- Dark theme and a new layout for computer and phone.

### Changed

- The search ranks fragments by BM25 and understands word forms in English and Russian.
- Domain and shared documents compete for the same place in the prompt, and the prompt never exceeds the context of the model.
- A task whose text does not fit into the context is refused instead of being cut silently.
- The same point no longer appears in several fields of an analysis or a review.

### Fixed

- Tasks survive a crash or a restart of any service.
