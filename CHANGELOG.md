# Changelog

Versions follow [Semantic Versioning](https://semver.org).

## Unreleased

### Fixed

- Uploaded files are read in a separate process with limits for time and memory. A sheet with one stray cell far away or with a wrong size inside is read completely, large Word tables are read faster.
- A restart of Ollama no longer turns the waiting tasks into templates: they wait up to about two minutes for it.
- A task that was saved but never reached the queue starts after about a minute, without a restart of the orchestrator.
- A result that is sent twice does not replace an edited version, and a stored result is not marked as failed after a short outage of the database.
- Two people who edit the same document no longer overwrite each other: the second one gets a message.
- A task is refused when its text does not fit into the model together with the description of the domain.
- After adding a user, "Give access back" works without reloading the page. The first document is saved in the domain that was just created. A slow page no longer changes the address of the next one.
- "Try again" keeps a changed story. Texts that the database cannot store give a message instead of an error 500.
- An open defect with a Russian or Ukrainian severity, such as "критический" or "высокий", gives the status `not_ready` like an English one.
- A test report no longer contains numbers of the model where the numbers of failed or blocked tests were left empty.
- Russian files in the encoding of Windows are read correctly when they consist mostly of tags, links or numbers.
- The CSV file for a spreadsheet shows Russian letters in Excel. The Markdown file has the title of the task and the name of the domain, the test results in the same order as the console, and no value that the console does not show.
- After somebody else has saved a version, the page of the task shows it without reloading. The editor opens the newest version.
- A task whose required fields contain only spaces is not sent to the model.
- Open defects of only low or medium severity no longer give `not_ready`: the decision is at most `caution`, and the summary, the reasons and the lists do not contradict it.
- A percentage in a test plan that is neither in the task nor in the documents is listed as not verified.
- A task without any text and files of programs and archives are refused with a message, also through the API.
- An error in an edited result names the wrong field.
- A second copy of the platform on the same computer builds an image of its own.
- Test cases have different IDs also when the model repeats one, and missing values are not shown as "None".
- The editor of a document asks before it closes with unsaved text. Messages do not cover the button that saves a result. A long name of a domain leaves room for the titles in the list of tasks.
- Failed backups leave no partial files. An interrupted copy of the data of a version before 1.0 is made again. `restore.sh` lists the copies in `BACKUP_PATH` and swaps the databases in one step.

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
