"""Daily cleaning: expired sessions, old login failures and, when RETENTION_DAYS is set, old tasks."""
from __future__ import annotations

import asyncio
import logging
import os

from fastapi.concurrency import run_in_threadpool

from backend.services.qa_task_api import db

logger = logging.getLogger("qa-task-api")

RETENTION_DAYS = int(os.getenv("RETENTION_DAYS") or 0)


def delete_tasks(cur, task_ids: list[str]) -> None:
    for table in ("approvals", "results", "task_events", "tasks"):
        cur.execute(f"delete from {table} where task_id = any(%s)", (task_ids,))


def clean(retention_days: int = RETENTION_DAYS) -> dict:
    from backend.services.qa_task_api.auth import SESSION_IDLE_DAYS, SESSION_MAX_DAYS

    deleted = {}
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                delete from sessions
                where last_seen_at < now() - make_interval(days => %s) or created_at < now() - make_interval(days => %s)
                """,
                (SESSION_IDLE_DAYS, SESSION_MAX_DAYS),
            )
            deleted["sessions"] = cur.rowcount
            cur.execute("delete from login_failures where created_at < now() - interval '1 day'")
            if retention_days > 0:
                # A task that was ever approved is a document of the team and stays.
                cur.execute(
                    """
                    select task_id from tasks t
                    where state in ('completed', 'failed', 'cancelled')
                      and updated_at < now() - make_interval(days => %s)
                      and not exists (select 1 from approvals a where a.task_id = t.task_id and a.decision = 'approved')
                    """,
                    (retention_days,),
                )
                task_ids = [row[0] for row in cur.fetchall()]
                delete_tasks(cur, task_ids)
                deleted["tasks"] = len(task_ids)
                cur.execute(
                    """
                    with erased as (
                      update domain_context_files set raw_content = ''
                      where status = 'deleted' and raw_content <> '' and updated_at < now() - make_interval(days => %s)
                      returning context_file_id
                    )
                    delete from domain_context_chunks where context_file_id in (select context_file_id from erased)
                    """,
                    (retention_days,),
                )
        conn.commit()
    return deleted


async def run_daily() -> None:
    while True:
        try:
            logger.info("Cleaning finished", extra=await run_in_threadpool(clean))
        except Exception as error:
            logger.error("Cleaning failed: %s", error)
        await asyncio.sleep(24 * 3600)
