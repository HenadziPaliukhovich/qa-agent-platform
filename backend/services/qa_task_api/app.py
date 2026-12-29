import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4
from typing import Annotated, Dict, Any, Literal, Optional
from urllib.parse import quote
import json
import logging
import os
import re
import socket

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from kafka import KafkaProducer
import psycopg
from sse_starlette.sse import EventSourceResponse
import requests

from backend.services.qa_task_api import auth, maintenance
from backend.services.qa_task_api.auth import api_error, current_user, require_lead
from backend.services.qa_task_api.db import get_conn
from backend.services.qa_task_api.export import CSV_EXPORTS, result_to_markdown
from backend.services.qa_task_api.limits import BodyLimitMiddleware, SecurityHeadersMiddleware
from backend.shared import VERSION
from backend.shared.artifacts import ArtifactPayload, in_reading_order
from backend.shared.errors import refuse_text
from backend.shared.grounding import texts
from backend.shared.logs import AccessLogMiddleware
from backend.shared.tokens import PROMPT_BUDGET, estimate_tokens

logger = logging.getLogger("qa-task-api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await run_in_threadpool(on_startup)
    cleaner = asyncio.create_task(maintenance.run_daily())
    yield
    cleaner.cancel()
    await run_in_threadpool(on_shutdown)


app = FastAPI(title="qa-task-api", version=VERSION, lifespan=lifespan)
# The last one added is the first to see a request.
app.add_middleware(auth.AuthMiddleware)
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(AccessLogMiddleware)
app.add_exception_handler(psycopg.DataError, refuse_text)
app.include_router(auth.router)


class TaskCreateRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    project_id: str = Field(default="default-project", max_length=64)
    domain_id: Optional[str] = None
    # The story, feature or release that groups related tasks.
    story: Optional[str] = Field(default=None, max_length=255)
    # The task whose input or result this one continues.
    parent_task_id: Optional[str] = Field(default=None, max_length=64)
    task_type: str
    mode: str = "balanced"
    approval_mode: str = "auto"
    context_scope: str = "domain_default"
    selected_context_ids: list[str] = Field(default_factory=list)
    input: Dict[str, Any]
    model_provider: str = "ollama"
    # Without a name the LLM gateway uses its default model.
    model_name: Optional[str] = None


class TaskUpdateRequest(BaseModel):
    story: Optional[str] = Field(default=None, max_length=255)


class ResultUpdateRequest(BaseModel):
    base_version: int
    result: Dict[str, Any]
    note: str = Field(default="", max_length=500)


class ApprovalRequest(BaseModel):
    version: int
    decision: Literal["approved", "revoked"] = "approved"
    comment: str = Field(default="", max_length=2000)


class DomainCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    slug: str = Field(min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=10000)
    tags: list[str] = Field(default_factory=list)


class DomainProfileUpsertRequest(BaseModel):
    business_scope: Optional[str] = None
    prompt_policy: Dict[str, Any] = Field(default_factory=dict)
    retrieval_policy: Dict[str, Any] = Field(default_factory=dict)
    supported_artifacts: list[str] = Field(default_factory=list)
    event_source_settings: Dict[str, Any] = Field(default_factory=dict)
    integration_bindings: list[Dict[str, Any]] = Field(default_factory=list)


KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
TASK_CREATED_TOPIC = "qa.agent.task.created"
TASK_FAILED_TOPIC = "qa.agent.task.failed"
TASK_CANCELLED_EVENT = "qa.agent.task.cancelled"
RESULT_EDITED_EVENT = "qa.agent.result.edited"
TERMINAL_STATES = {"completed", "failed", "cancelled"}
KAFKA_SEND_TIMEOUT_SECONDS = 10
RESULT_SERVICE_URL = os.getenv("RESULT_SERVICE_URL", "http://127.0.0.1:8004")
RAG_SERVICE_URL = os.getenv("RAG_SERVICE_URL", "http://127.0.0.1:8005")
LLM_GATEWAY_URL = os.getenv("LLM_GATEWAY_URL", "http://127.0.0.1:8003")
CONSOLE_DIR = Path(__file__).resolve().parents[3] / "frontend/apps/qa-console"

ALLOWED_TASK_TYPES = {
    "test_case_generation",
    "requirements_analysis",
    "manual_test_case_review",
    "test_plan",
    "test_report",
    "release_readiness",
}

# By the type of the result, so an error names the wrong field and not a field of another type.
ARTIFACT_ADAPTER = TypeAdapter(Annotated[ArtifactPayload, Field(discriminator="artifact_type")])

producer: KafkaProducer | None = None


def _create_producer() -> KafkaProducer | None:
    try:
        return KafkaProducer(
            bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            key_serializer=lambda v: v.encode("utf-8") if v else None,
            api_version=(2, 5, 0),
            max_block_ms=KAFKA_SEND_TIMEOUT_SECONDS * 1000,
        )
    except Exception as e:
        logger.error("Kafka producer is unavailable: %s", e)
        return None


def _publish_task(task_id: str, event: dict) -> str | None:
    """Send the task to Kafka. Returns an error message when the task was not queued."""
    global producer

    if producer is None:
        producer = _create_producer()
    if producer is None:
        return "Kafka producer is unavailable"

    try:
        producer.send(TASK_CREATED_TOPIC, key=task_id, value=event).get(timeout=KAFKA_SEND_TIMEOUT_SECONDS)
    except Exception as e:
        logger.error("Kafka send failed: %s", e)
        return f"Kafka send failed: {e}"
    return None


def _mark_task_failed(task_id: str, error: str) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "update tasks set state = 'failed', updated_at = now(), finished_at = now() where task_id = %s and state = 'created'",
                (task_id,),
            )
            if cur.rowcount:
                _append_event(cur, task_id, TASK_FAILED_TOPIC, {"task_id": task_id, "state": "failed", "error": error})
        conn.commit()


def _append_event(cur, task_id: str, event_type: str, payload: dict) -> None:
    cur.execute(
        """
        insert into task_events (event_id, task_id, event_type, payload)
        values (%s, %s, %s, %s::jsonb)
        """,
        (f"evt-{uuid4().hex[:12]}", task_id, event_type, json.dumps(payload)),
    )


def _safe_json_load(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, memoryview):
        value = value.tobytes().decode("utf-8")
    elif isinstance(value, bytes):
        value = value.decode("utf-8")
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _normalize_tags(tags: list[str]) -> list[str]:
    normalized = []
    seen = set()
    for tag in tags:
        value = str(tag).strip()
        if not value:
            continue
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(value)
    return normalized


def _get_effective_domain_id(req: TaskCreateRequest) -> Optional[str]:
    if req.domain_id and str(req.domain_id).strip():
        return str(req.domain_id).strip()
    if isinstance(req.input, dict):
        nested_domain_id = req.input.get("domain_id")
        if isinstance(nested_domain_id, str) and nested_domain_id.strip():
            return nested_domain_id.strip()
    return None


def _serialize_domain_row(row) -> dict:
    return {
        "domain_id": row[0],
        "name": row[1],
        "slug": row[2],
        "description": row[3],
        "status": row[4],
        "tags": _safe_json_load(row[5]) or [],
        "created_at": row[6].isoformat() if row[6] else None,
        "updated_at": row[7].isoformat() if row[7] else None,
    }


def _serialize_domain_profile_row(row) -> dict:
    return {
        "domain_id": row[0],
        "business_scope": row[1],
        "prompt_policy": _safe_json_load(row[2]) or {},
        "retrieval_policy": _safe_json_load(row[3]) or {},
        "supported_artifacts": _safe_json_load(row[4]) or [],
        "event_source_settings": _safe_json_load(row[5]) or {},
        "integration_bindings": _safe_json_load(row[6]) or [],
        "created_at": row[7].isoformat() if row[7] else None,
        "updated_at": row[8].isoformat() if row[8] else None,
    }


def _get_domain_or_404(cur, domain_id: str):
    cur.execute(
        """
        select domain_id, name, slug, description, status, tags, created_at, updated_at
        from domains
        where domain_id = %s
        """,
        (domain_id,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(
            status_code=404,
            detail={
                "error": {
                    "code": "domain_not_found",
                    "message": "Domain was not found",
                    "details": {"domain_id": domain_id},
                }
            },
        )
    return row


def _ensure_domain_slug_available(cur, slug: str, exclude_domain_id: str | None = None) -> None:
    cur.execute(
        "select domain_id from domains where slug = %s",
        (slug,),
    )
    row = cur.fetchone()
    if row and str(row[0]) != str(exclude_domain_id):
        raise HTTPException(
            status_code=409,
            detail={
                "error": {
                    "code": "domain_slug_conflict",
                    "message": "Domain slug already exists",
                    "details": {"slug": slug},
                }
            },
        )


def _describe_domain(cur, domain_row) -> dict:
    """Domain description and policies that the orchestrator gives to the model."""
    cur.execute(
        "select business_scope, prompt_policy, retrieval_policy from domain_profiles where domain_id = %s",
        (domain_row[0],),
    )
    profile = cur.fetchone() or (None, None, None)
    return {
        "name": domain_row[1],
        "description": domain_row[3],
        "business_scope": profile[0],
        "prompt_policy": _safe_json_load(profile[1]) or {},
        "retrieval_policy": _safe_json_load(profile[2]) or {},
    }


def _validate_task_domain_context(cur, req: TaskCreateRequest) -> dict:
    """Check the domain and the selected context. Returns the description of the domain."""
    effective_domain_id = _get_effective_domain_id(req)
    domain: dict = {}

    if effective_domain_id:
        row = _get_domain_or_404(cur, effective_domain_id)
        if row[4] != "active":
            raise HTTPException(
                status_code=409,
                detail={
                    "error": {
                        "code": "domain_archived",
                        "message": "Archived domain cannot accept new tasks",
                        "details": {"domain_id": effective_domain_id},
                    }
                },
            )
        domain = _describe_domain(cur, row)
    if req.context_scope not in {"domain_default", "manual_selection"}:
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "code": "invalid_context_scope",
                    "message": "context_scope must be domain_default or manual_selection",
                    "details": {"context_scope": req.context_scope},
                }
            },
        )
    if req.context_scope == "manual_selection" and not req.selected_context_ids:
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "code": "selected_context_ids_required",
                    "message": "manual_selection requires selected_context_ids",
                    "details": {},
                }
            },
        )
    if req.selected_context_ids:
        if not effective_domain_id:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": {
                        "code": "domain_id_required",
                        "message": "domain_id is required when selected_context_ids are provided",
                        "details": {},
                    }
                },
            )
        cur.execute(
            """
            select context_file_id
            from domain_context_files
            where domain_id = %s
              and status = 'active'
              and context_file_id = any(%s)
            """,
            (effective_domain_id, req.selected_context_ids),
        )
        existing_ids = {row[0] for row in cur.fetchall()}
        missing_ids = [item for item in req.selected_context_ids if item not in existing_ids]
        if missing_ids:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": {
                        "code": "invalid_selected_context_ids",
                        "message": "Some selected_context_ids do not belong to the domain",
                        "details": {"missing_ids": missing_ids},
                    }
                },
            )
    return domain


def _fetch_result(task_id: str) -> dict | None:
    try:
        response = requests.get(f"{RESULT_SERVICE_URL}/api/tasks/{task_id}/result", timeout=5)
        response.raise_for_status()
        data = response.json()
        return data.get("result")
    except Exception:
        return None


async def _forward(request: Request, base_url: str, path: str) -> Response:
    """Pass a console request to an internal service, so the browser needs only this address."""
    body = await request.body()
    try:
        response = await run_in_threadpool(
            requests.request,
            request.method,
            f"{base_url}{quote(path)}",
            params=request.query_params.multi_items(),
            data=body,
            headers={
                "Content-Type": request.headers.get("content-type", "application/json"),
                "X-User-Id": current_user(request)["user_id"],
            },
            timeout=120,
        )
    except requests.RequestException as e:
        logger.error("Internal service failed: %s", e, extra={"path": path})
        raise HTTPException(
            status_code=502,
            detail={"error": {"code": "service_unavailable", "message": "An internal service is unavailable", "details": {}}},
        ) from e
    return Response(content=response.content, status_code=response.status_code, media_type="application/json")


def on_startup() -> None:
    global producer
    auth.create_first_user()
    producer = _create_producer()


def on_shutdown() -> None:
    global producer
    if producer is not None:
        try:
            producer.flush()
            producer.close()
        except Exception as e:
            logger.warning("Kafka shutdown: %s", e)
        producer = None


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "qa-task-api",
        "version": VERSION,
        "kafka_enabled": producer is not None,
    }


def queue_answers() -> bool:
    """A new connection: the producer closes idle ones, and is created again with the next task when it is missing."""
    host, _, port = KAFKA_BOOTSTRAP_SERVERS.split(",")[0].rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=2).close()
        return True
    except OSError as e:
        logger.error("The queue is unavailable: %s", e)
        return False


@app.get("/ready")
def ready():
    """Whether tasks can be accepted now: the database answers and the queue is connected."""
    problems = []
    try:
        with get_conn() as conn:
            conn.execute("select 1")
    except Exception as e:
        logger.error("The database is unavailable: %s", e)
        problems.append("database")
    if not queue_answers():
        problems.append("queue")
    return JSONResponse({"status": "unavailable" if problems else "ready", "problems": problems}, 503 if problems else 200)


@app.get("/", include_in_schema=False)
def console():
    return FileResponse(CONSOLE_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=CONSOLE_DIR / "static"), name="static")


@app.get("/api/models")
async def list_models(request: Request):
    return await _forward(request, LLM_GATEWAY_URL, "/models")


@app.api_route("/api/domains/{domain_id}/context-files", methods=["GET", "POST"])
@app.api_route("/api/domains/{domain_id}/context-files/upload", methods=["POST"])
@app.api_route("/api/domains/{domain_id}/context-files/{context_file_id}", methods=["GET", "PUT", "DELETE"])
@app.api_route("/api/domains/{domain_id}/search", methods=["GET"])
@app.api_route("/api/knowledge/documents", methods=["GET", "POST"])
@app.api_route("/api/knowledge/documents/upload", methods=["POST"])
@app.api_route("/api/knowledge/documents/{document_id}", methods=["GET", "PUT", "DELETE"])
@app.api_route("/api/knowledge/extract", methods=["POST"])
async def knowledge(request: Request):
    return await _forward(request, RAG_SERVICE_URL, request.scope["path"])


@app.post("/api/tasks")
def create_task(req: TaskCreateRequest, request: Request):
    return _submit_task(req, current_user(request))


def _domain_size(domain: dict) -> int:
    texts = {name: value for name, value in domain.items() if name != "retrieval_policy" and value}
    return estimate_tokens(json.dumps(texts, ensure_ascii=False))


def _check_input_size(input_data: dict, domain: dict | None = None) -> None:
    """The model silently loses the beginning of a text that does not fit, so such a task is not accepted."""
    size = estimate_tokens(json.dumps(input_data, ensure_ascii=False)) + (_domain_size(domain) if domain else 0)
    if size > PROMPT_BUDGET:
        raise api_error(
            413, "input_too_long",
            f"The text{' together with the description of the domain' if domain else ''} is too long for the model: "
            f"about {size} tokens of {PROMPT_BUDGET}. "
            f"{'Shorten one of them' if domain else 'Split it into several tasks'}, or raise OLLAMA_NUM_CTX.",
            tokens=size, limit=PROMPT_BUDGET,
        )


def _check_input_text(input_data: dict) -> None:
    """Without a text the model invents a feature of its own."""
    if not any(text.strip() for key, value in input_data.items() if key != "domain_id" for text in texts(value)):
        raise api_error(422, "input_empty", "The task has no text. Describe what to work on")


def _submit_task(req: TaskCreateRequest, user: dict, retry_of: str | None = None) -> dict:
    if req.task_type not in ALLOWED_TASK_TYPES:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "unsupported_task_type",
                "supported_task_types": sorted(ALLOWED_TASK_TYPES),
            },
        )

    _check_input_text(req.input)
    _check_input_size(req.input)
    task_id = f"task-{uuid4().hex[:12]}"
    story = " ".join((req.story or "").split()) or None
    effective_domain_id = _get_effective_domain_id(req)
    task_payload = req.model_dump()
    task_payload["domain_id"] = effective_domain_id

    event = {
        "task_id": task_id,
        "project_id": req.project_id,
        "domain_id": effective_domain_id,
        "task_type": req.task_type,
        "mode": req.mode,
        "approval_mode": req.approval_mode,
        "context_scope": req.context_scope,
        "selected_context_ids": req.selected_context_ids,
        "input": req.input,
        "model_provider": req.model_provider,
        "model_name": req.model_name,
        "state": "created",
    }
    if retry_of:
        event["retry_of"] = retry_of

    with get_conn() as conn:
        with conn.cursor() as cur:
            event["domain"] = _validate_task_domain_context(cur, req)
            if event["domain"]:
                _check_input_size(req.input, event["domain"])
            cur.execute(
                """
                insert into tasks (task_id, project_id, domain_id, task_type, state, input_json, approval_required, context_scope, selected_context_ids, story, parent_task_id, created_by)
                values (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s, %s, %s)
                """,
                (
                    task_id,
                    req.project_id,
                    effective_domain_id,
                    req.task_type,
                    "created",
                    json.dumps(task_payload),
                    req.approval_mode != "auto",
                    req.context_scope,
                    json.dumps(req.selected_context_ids),
                    story,
                    req.parent_task_id or retry_of,
                    user["user_id"],
                ),
            )
            for context_file_id in req.selected_context_ids:
                cur.execute(
                    """
                    insert into task_context_links (task_id, context_file_id, relation_type)
                    values (%s, %s, 'selected')
                    on conflict do nothing
                    """,
                    (task_id, context_file_id),
                )
            _append_event(cur, task_id, TASK_CREATED_TOPIC, event)
        conn.commit()

    publish_error = _publish_task(task_id, event)
    if publish_error:
        _mark_task_failed(task_id, publish_error)
        raise HTTPException(
            status_code=503,
            detail={
                "error": {
                    "code": "task_queue_unavailable",
                    "message": "Task was saved but could not be queued",
                    "details": {"task_id": task_id, "state": "failed"},
                }
            },
        )

    return {
        "task_id": task_id,
        "domain_id": effective_domain_id,
        "retry_of": retry_of,
        "context_scope": req.context_scope,
        "selected_context_ids": req.selected_context_ids,
        "state": "created",
        "stream_url": f"/api/tasks/{task_id}/events",
        "result_url": f"/api/tasks/{task_id}/result",
        "kafka_enabled": producer is not None,
    }


TASK_COLUMNS = {
    "task_id": "t.task_id",
    "project_id": "t.project_id",
    "domain_id": "t.domain_id",
    "task_type": "t.task_type",
    "state": "t.state",
    "approval_required": "t.approval_required",
    "context_scope": "t.context_scope",
    "selected_context_ids": "t.selected_context_ids",
    "input": "t.input_json",
    "created_at": "t.created_at",
    "updated_at": "t.updated_at",
    "result": "r.content_json",
    "story": "t.story",
    "parent_task_id": "t.parent_task_id",
    "started_at": "t.started_at",
    "finished_at": "t.finished_at",
    "created_by": "author.display_name",
    "created_by_id": "t.created_by",
    "version": "r.version",
    "approved_by": "approval.actor",
    "approved_at": "approval.created_at",
}
# An approval counts only for the version it was given to, and until it is revoked.
TASK_SOURCE = """
    tasks t
    left join results r on r.result_id = t.result_ref
    left join users author on author.user_id = t.created_by
    left join lateral (
      select actor, created_at, decision from approvals a where a.result_id = r.result_id order by a.created_at desc limit 1
    ) last_decision on true
    left join lateral (
      select last_decision.actor, last_decision.created_at where last_decision.decision = 'approved'
    ) approval on true
"""


def _serialize_task(row) -> dict:
    task = dict(zip(TASK_COLUMNS, row))
    for key in ("created_at", "updated_at", "started_at", "finished_at", "approved_at"):
        task[key] = task[key].isoformat() if task[key] else None
    task["selected_context_ids"] = _safe_json_load(task["selected_context_ids"]) or []
    task["input"] = _safe_json_load(task["input"]) or {}
    task["result"] = in_reading_order(_safe_json_load(task["result"]))
    return task


def _search_query(text: str) -> str:
    """Every word must be found; the last letters may be missing, so "limit" finds "limits"."""
    return " & ".join(f"'{word}':*" for word in re.findall(r"\w+", text.lower())[:20])


def _task_filters(**values: Any) -> tuple[str, list]:
    filters, params = [], []
    for column in ("task_type", "state", "domain_id", "story", "created_by"):
        if values.get(column):
            filters.append(f"t.{column} = %s")
            params.append(values[column])
    if values.get("fallback") is not None:
        filters.append("coalesce((r.content_json->>'fallback')::boolean, false) = %s")
        params.append(values["fallback"])
    if values.get("review"):
        # Drafts are the results that wait for an approval.
        filters.append("approval.actor is not null" if values["review"] == "approved" else (
            "t.state = 'completed' and approval.actor is null and not coalesce((r.content_json->>'fallback')::boolean, false)"
        ))
    text = (values.get("q") or "").strip()
    if text:
        words = _search_query(text)
        found = "t.task_id = %s or strpos(lower(coalesce(t.story, '')), lower(%s)) > 0"
        params += [text, text]
        if words:
            found += " or (t.search_vector || coalesce(r.search_vector, ''::tsvector)) @@ to_tsquery('simple', %s)"
            params.append(words)
        filters.append(f"({found})")
    return f"where {' and '.join(filters)}" if filters else "", params


@app.get("/api/tasks")
def list_tasks(
    request: Request,
    limit: int = 20,
    offset: int = Query(default=0, ge=0),
    task_type: Optional[str] = None,
    state: Optional[str] = None,
    domain_id: Optional[str] = None,
    fallback: Optional[bool] = None,
    story: Optional[str] = None,
    review: Optional[Literal["draft", "approved"]] = None,
    mine: bool = False,
    q: Optional[str] = Query(default=None, max_length=200),
):
    safe_limit = min(max(limit, 1), 100)
    where_sql, params = _task_filters(
        task_type=task_type, state=state, domain_id=domain_id, fallback=fallback, story=story, review=review, q=q,
        created_by=current_user(request)["user_id"] if mine else None,
    )

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"select count(*) from {TASK_SOURCE} {where_sql}", params)
            total = cur.fetchone()[0]

            cur.execute(
                f"""
                select {", ".join(TASK_COLUMNS.values())}
                from {TASK_SOURCE}
                {where_sql}
                order by t.created_at desc, t.task_id
                limit %s offset %s
                """,
                [*params, safe_limit, offset],
            )
            rows = cur.fetchall()

    return {"tasks": [_serialize_task(row) for row in rows], "total": total, "limit": safe_limit, "offset": offset}


@app.get("/api/stories")
def list_stories(domain_id: Optional[str] = None):
    """Stories with the number of their tasks, the last used first."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select story, count(*), max(created_at)
                from tasks
                where story is not null and (%s::text is null or domain_id = %s)
                group by story
                order by max(created_at) desc
                limit 500
                """,
                (domain_id, domain_id),
            )
            rows = cur.fetchall()
    return {"stories": [{"story": row[0], "tasks": row[1], "last_used_at": row[2].isoformat()} for row in rows]}


def _describe_wait(cur, task: dict) -> dict:
    """How many tasks run before this one, or how much the model has written."""
    if task["state"] == "created":
        cur.execute(
            "select count(*) from tasks where state = 'running' or (state = 'created' and created_at < %s)", (task["created_at"],),
        )
        return {"tasks_ahead": cur.fetchone()[0]}
    if task["state"] == "running":
        try:
            response = requests.get(f"{LLM_GATEWAY_URL}/progress/{task['task_id']}", timeout=2)
            return {"written_words": response.json()["words"]}
        except (requests.RequestException, ValueError, KeyError):
            return {}
    return {}


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"select {', '.join(TASK_COLUMNS.values())} from {TASK_SOURCE} where t.task_id = %s", (task_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")

            task = _serialize_task(row)
            error = None
            if task["state"] == "failed":
                cur.execute(
                    """
                    select payload->>'error'
                    from task_events
                    where task_id = %s and event_type = %s
                    order by created_at desc
                    limit 1
                    """,
                    (task_id, TASK_FAILED_TOPIC),
                )
                error_row = cur.fetchone()
                error = error_row[0] if error_row else None
            wait = _describe_wait(cur, task)

    return {**task, **wait, "error": error}


@app.patch("/api/tasks/{task_id}")
def update_task(task_id: str, req: TaskUpdateRequest):
    story = " ".join((req.story or "").split()) or None
    with get_conn() as conn:
        with conn.cursor() as cur:
            # The stored request too, because a retry repeats it.
            cur.execute(
                """
                update tasks set story = %s, updated_at = now(),
                  input_json = jsonb_set(input_json, '{story}', coalesce(to_jsonb(%s::text), 'null'))
                where task_id = %s
                """,
                (story, story, task_id),
            )
            if not cur.rowcount:
                raise HTTPException(status_code=404, detail="Task not found")
        conn.commit()
    return {"task_id": task_id, "story": story}


def _lock_own_task(cur, task_id: str, user: dict) -> tuple[str, str | None]:
    """Lock the task of the user, or any task for a lead. Returns the state and the reference to the result."""
    cur.execute("select state, result_ref, created_by from tasks where task_id = %s for update", (task_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Task not found")
    if user["role"] != "lead" and row[2] != user["user_id"]:
        raise api_error(403, "not_your_task", "Only the author of the task or a lead can do this")
    return row[0], row[1]


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: str, request: Request):
    user = current_user(request)
    with get_conn() as conn:
        with conn.cursor() as cur:
            state, _ = _lock_own_task(cur, task_id, user)
            if state in TERMINAL_STATES:
                raise api_error(409, "task_finished", "The task has already finished", state=state)
            cur.execute(
                "update tasks set state = 'cancelled', updated_at = now(), finished_at = now() where task_id = %s", (task_id,),
            )
            _append_event(cur, task_id, TASK_CANCELLED_EVENT, {"task_id": task_id, "state": "cancelled", "by": user["username"]})
        conn.commit()
    if state == "running":
        # Frees the model for the next task. Without an answer the result is thrown away when it is ready.
        try:
            requests.post(f"{LLM_GATEWAY_URL}/cancel/{task_id}", timeout=5)
        except requests.RequestException as e:
            logger.warning("The model was not stopped: %s", e, extra={"task_id": task_id})
    return {"task_id": task_id, "state": "cancelled"}


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str, request: Request):
    user = current_user(request)
    with get_conn() as conn:
        with conn.cursor() as cur:
            state, _ = _lock_own_task(cur, task_id, user)
            if state not in TERMINAL_STATES:
                raise api_error(409, "task_active", "Cancel the task first", state=state)
            maintenance.delete_tasks(cur, [task_id])
        conn.commit()
    logger.info("Task deleted", extra={"task_id": task_id, "user": user["username"]})
    return {"task_id": task_id, "status": "deleted"}


# --- Versions of a result ----------------------------------------------------

# Written by the platform, so an editor cannot change them.
FIXED_RESULT_FIELDS = (
    "schema_version", "artifact_type", "generated_by", "fallback", "fallback_reason", "domain_id", "used_context", "unverified",
    "source_context",
)


def _lock_result(cur, task_id: str, base_version: int) -> tuple[str, int, dict]:
    """Lock the task and return its current result, unless someone else has changed it."""
    cur.execute(
        """
        select r.result_id, r.version, r.content_json, t.state
        from tasks t join results r on r.result_id = t.result_ref
        where t.task_id = %s
        for update of t
        """,
        (task_id,),
    )
    row = cur.fetchone()
    if not row or row[3] != "completed":
        raise api_error(409, "result_not_available", "The task has no result")
    if row[1] != base_version:
        raise api_error(
            409, "version_conflict", f"Version {row[1]} was saved in the meantime. Open it and repeat your change", version=row[1],
        )
    return row[0], row[1], _safe_json_load(row[2])


def _save_version(cur, task_id: str, content: dict, user: dict, note: str) -> int:
    result_id = f"result-{uuid4().hex[:12]}"
    cur.execute(
        """
        insert into results (result_id, task_id, schema_name, content_json, version, created_by, note)
        select %s, %s, %s, %s::jsonb, max(version) + 1, %s, %s from results where task_id = %s
        returning version
        """,
        (result_id, task_id, content["artifact_type"], json.dumps(content), user["user_id"], note, task_id),
    )
    version = cur.fetchone()[0]
    cur.execute("update tasks set result_ref = %s, updated_at = now() where task_id = %s", (result_id, task_id))
    _append_event(cur, task_id, RESULT_EDITED_EVENT, {"task_id": task_id, "version": version, "by": user["username"]})
    return version


@app.put("/api/tasks/{task_id}/result")
def edit_result(task_id: str, req: ResultUpdateRequest, request: Request):
    """Save an edited result as a new version. The earlier versions stay, an approval does not carry over."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            _, _, current = _lock_result(cur, task_id, req.base_version)
            if current.get("fallback"):
                raise api_error(409, "template_result", "This is only a template without an answer of the model. Run the task again")
            fixed = {key: current[key] for key in FIXED_RESULT_FIELDS if key in current}
            try:
                content = ARTIFACT_ADAPTER.validate_python({**current, **req.result, **fixed}).model_dump()
            except ValidationError as error:
                problem = error.errors()[0]
                raise api_error(
                    422, "invalid_result", f"{'.'.join(str(part) for part in problem['loc'][1:])}: {problem['msg']}",
                ) from error
            if content == ARTIFACT_ADAPTER.validate_python(current).model_dump():
                raise api_error(409, "nothing_changed", "Nothing was changed")
            version = _save_version(cur, task_id, content, current_user(request), req.note.strip())
        conn.commit()
    return {"task_id": task_id, "version": version}


@app.get("/api/tasks/{task_id}/versions")
def list_versions(task_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select r.version, r.created_at, u.display_name, r.note, r.result_id = t.result_ref, r.content_json,
                       (select a.actor from approvals a where a.result_id = r.result_id and a.decision = 'approved'
                        order by a.created_at desc limit 1)
                from results r
                join tasks t on t.task_id = r.task_id
                left join users u on u.user_id = r.created_by
                where r.task_id = %s
                order by r.version desc
                """,
                (task_id,),
            )
            rows = cur.fetchall()
            cur.execute(
                """
                select a.decision, a.actor, a.comment, a.created_at, r.version
                from approvals a join results r on r.result_id = a.result_id
                where a.task_id = %s order by a.created_at desc
                """,
                (task_id,),
            )
            decisions = cur.fetchall()
    return {
        "versions": [
            {
                "version": row[0], "created_at": row[1].isoformat(), "created_by": row[2], "note": row[3] or "",
                "current": row[4], "result": in_reading_order(_safe_json_load(row[5])), "approved_by": row[6],
            }
            for row in rows
        ],
        "decisions": [
            {"decision": row[0], "actor": row[1], "comment": row[2] or "", "created_at": row[3].isoformat(), "version": row[4]}
            for row in decisions
        ],
    }


@app.post("/api/tasks/{task_id}/versions/{version}/restore")
def restore_version(task_id: str, version: int, base_version: int, request: Request):
    """Make an earlier version current again, as a new version."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            _lock_result(cur, task_id, base_version)
            cur.execute("select content_json from results where task_id = %s and version = %s", (task_id, version))
            row = cur.fetchone()
            if not row:
                raise api_error(404, "version_not_found", "This version was not found")
            new_version = _save_version(
                cur, task_id, _safe_json_load(row[0]), current_user(request), f"Restored from version {version}",
            )
        conn.commit()
    return {"task_id": task_id, "version": new_version}


@app.post("/api/tasks/{task_id}/approval")
def decide_approval(task_id: str, req: ApprovalRequest, request: Request):
    lead = require_lead(request)
    with get_conn() as conn:
        with conn.cursor() as cur:
            result_id, _, content = _lock_result(cur, task_id, req.version)
            if content.get("fallback"):
                raise api_error(409, "template_result", "This is only a template without an answer of the model. Run the task again")
            cur.execute(
                """
                insert into approvals (approval_id, task_id, actor, decision, comment, result_id)
                values (%s, %s, %s, %s, %s, %s)
                """,
                (f"approval-{uuid4().hex[:12]}", task_id, lead["display_name"], req.decision, req.comment.strip(), result_id),
            )
        conn.commit()
    return {"task_id": task_id, "version": req.version, "decision": req.decision}


@app.get("/api/tasks/{task_id}/result")
def get_task_result(task_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select state from tasks where task_id = %s", (task_id,))
            row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Task not found")

    state = row[0]
    result = _fetch_result(task_id)

    return {
        "task_id": task_id,
        "state": state,
        "result": result,
    }


def _get_stored_task_or_404(task_id: str) -> tuple[str, dict, dict | None]:
    """Return the task state, the original request and the stored result."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select t.state, t.input_json, r.content_json
                from tasks t
                left join results r on r.result_id = t.result_ref
                where t.task_id = %s
                """,
                (task_id,),
            )
            row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Task not found")
    return row[0], _safe_json_load(row[1]) or {}, in_reading_order(_safe_json_load(row[2]))


def _domain_name(domain_id: str | None) -> str:
    if not domain_id:
        return ""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select name from domains where domain_id = %s", (domain_id,))
            row = cur.fetchone()
    return row[0] if row else ""


@app.get("/api/tasks/{task_id}/export")
def export_task_result(task_id: str, format: Literal["markdown", "csv", "jira", "testrail", "xray"] = "markdown"):
    state, request_payload, result = _get_stored_task_or_404(task_id)
    if state != "completed" or not result:
        raise HTTPException(
            status_code=409,
            detail={
                "error": {
                    "code": "result_not_available",
                    "message": "Only a completed task can be exported",
                    "details": {"task_id": task_id, "state": state},
                }
            },
        )

    if format in CSV_EXPORTS:
        if not result.get("test_cases"):
            raise HTTPException(
                status_code=400,
                detail={
                    "error": {
                        "code": "csv_not_supported",
                        "message": "CSV export needs a result with test cases",
                        "details": {"artifact_type": result.get("artifact_type")},
                    }
                },
            )
        content, media_type, extension = CSV_EXPORTS[format](result["test_cases"]), "text/csv", "csv"
        if format == "csv":
            # Without this mark Excel reads the file in the code page of the computer and damages all other letters.
            content = "\ufeff" + content
    else:
        input_data = request_payload.get("input") or {}
        title = str(input_data.get("title") or input_data.get("story_title") or "")
        content = result_to_markdown(task_id, result, title, _domain_name(result.get("domain_id")))
        media_type, extension = "text/markdown", "md"

    return Response(
        content=content,
        media_type=f"{media_type}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{task_id}{'' if format in ('csv', 'markdown') else f'-{format}'}.{extension}"'},
    )


@app.post("/api/tasks/{task_id}/retry")
def retry_task(
    task_id: str, request: Request, model_name: Optional[str] = None, model_provider: Optional[Literal["ollama", "openai"]] = None,
):
    """Run a failed, cancelled or fallback task again as a new task with the same request, or with another model."""
    state, request_payload, result = _get_stored_task_or_404(task_id)
    is_fallback = state == "completed" and bool(result and result.get("fallback"))
    if state not in ("failed", "cancelled") and not is_fallback:
        raise HTTPException(
            status_code=409,
            detail={
                "error": {
                    "code": "task_not_retryable",
                    "message": "Only failed or cancelled tasks and tasks with a fallback result can be retried",
                    "details": {"task_id": task_id, "state": state},
                }
            },
        )
    if model_name:
        request_payload["model_name"] = model_name
        request_payload["model_provider"] = model_provider or request_payload.get("model_provider") or "ollama"
    return _submit_task(TaskCreateRequest(**request_payload), current_user(request), retry_of=task_id)


@app.get("/api/tasks/{task_id}/events")
def stream_task_events(task_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select 1 from tasks where task_id = %s", (task_id,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Task not found")

    def read_news(after) -> tuple[str | None, list]:
        with get_conn() as conn:
            with conn.cursor() as cur:
                # Read the state before the events: a terminal state is stored together with its event.
                cur.execute("select state from tasks where task_id = %s", (task_id,))
                state_row = cur.fetchone()
                cur.execute(
                    f"""
                    select event_id, event_type, payload, created_at
                    from task_events
                    where task_id = %s {"and created_at > %s" if after else ""}
                    order by created_at asc
                    """,
                    (task_id, after) if after else (task_id,),
                )
                return state_row and state_row[0], cur.fetchall()

    async def event_generator():
        last_seen_created_at = None
        while True:
            # The pause must not hold a worker thread: there are only a few of them.
            state, rows = await run_in_threadpool(read_news, last_seen_created_at)
            for event_id, event_type, payload, created_at in rows:
                last_seen_created_at = created_at
                yield {"event": event_type, "id": event_id, "data": json.dumps(_safe_json_load(payload) or {})}
            if state is None or state in TERMINAL_STATES:
                return
            await asyncio.sleep(1)

    return EventSourceResponse(event_generator())


@app.post("/api/domains")
def create_domain(req: DomainCreateRequest):
    domain_id = str(uuid4())
    tags = _normalize_tags(req.tags)

    with get_conn() as conn:
        with conn.cursor() as cur:
            _ensure_domain_slug_available(cur, req.slug)
            cur.execute(
                """
                insert into domains (domain_id, name, slug, description, status, tags)
                values (%s, %s, %s, %s, 'active', %s::jsonb)
                returning domain_id, name, slug, description, status, tags, created_at, updated_at
                """,
                (domain_id, req.name, req.slug, req.description, json.dumps(tags)),
            )
            row = cur.fetchone()
        conn.commit()

    return _serialize_domain_row(row)


@app.get("/api/domains")
def list_domains(status: Optional[str] = Query(default=None), q: Optional[str] = Query(default=None)):
    query = """
        select
            d.domain_id,
            d.name,
            d.slug,
            d.description,
            d.status,
            d.tags,
            d.created_at,
            d.updated_at,
            coalesce(count(f.context_file_id), 0) as context_files_count
        from domains d
        left join domain_context_files f
          on f.domain_id = d.domain_id
         and f.status = 'active'
        where (%s::text is null or d.status = %s::text)
          and (
            %s::text is null
            or d.name ilike %s::text
            or d.slug ilike %s::text
            or coalesce(d.description, '') ilike %s::text
          )
        group by d.domain_id, d.name, d.slug, d.description, d.status, d.tags, d.created_at, d.updated_at
        order by d.created_at desc
    """
    search = f"%{q.strip()}%" if q and q.strip() else None

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (status, status, search, search, search, search))
            rows = cur.fetchall()

    domains = []
    for row in rows:
        item = _serialize_domain_row(row[:8])
        item["context_files_count"] = row[8]
        domains.append(item)

    return {"domains": domains}


@app.get("/api/domains/{domain_id}")
def get_domain(domain_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            row = _get_domain_or_404(cur, domain_id)
    return _serialize_domain_row(row)


@app.put("/api/domains/{domain_id}")
def update_domain(domain_id: str, req: DomainCreateRequest):
    tags = _normalize_tags(req.tags)

    with get_conn() as conn:
        with conn.cursor() as cur:
            _get_domain_or_404(cur, domain_id)
            _ensure_domain_slug_available(cur, req.slug, exclude_domain_id=domain_id)
            cur.execute(
                """
                update domains
                set name = %s,
                    slug = %s,
                    description = %s,
                    tags = %s::jsonb,
                    updated_at = now()
                where domain_id = %s
                returning domain_id, name, slug, description, status, tags, created_at, updated_at
                """,
                (req.name, req.slug, req.description, json.dumps(tags), domain_id),
            )
            row = cur.fetchone()
        conn.commit()

    return _serialize_domain_row(row)


@app.post("/api/domains/{domain_id}/archive")
def archive_domain(domain_id: str, request: Request):
    require_lead(request)
    with get_conn() as conn:
        with conn.cursor() as cur:
            _get_domain_or_404(cur, domain_id)
            cur.execute(
                """
                update domains
                set status = 'archived', updated_at = now()
                where domain_id = %s
                returning domain_id, status, updated_at
                """,
                (domain_id,),
            )
            row = cur.fetchone()
        conn.commit()

    return {
        "domain_id": row[0],
        "status": row[1],
        "updated_at": row[2].isoformat() if row[2] else None,
    }


@app.post("/api/domains/{domain_id}/unarchive")
def unarchive_domain(domain_id: str, request: Request):
    require_lead(request)
    with get_conn() as conn:
        with conn.cursor() as cur:
            _get_domain_or_404(cur, domain_id)
            cur.execute(
                """
                update domains
                set status = 'active', updated_at = now()
                where domain_id = %s
                returning domain_id, status, updated_at
                """,
                (domain_id,),
            )
            row = cur.fetchone()
        conn.commit()

    return {
        "domain_id": row[0],
        "status": row[1],
        "updated_at": row[2].isoformat() if row[2] else None,
    }


@app.get("/api/domains/{domain_id}/profile")
def get_domain_profile(domain_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            _get_domain_or_404(cur, domain_id)
            cur.execute(
                """
                select
                    domain_id,
                    business_scope,
                    prompt_policy,
                    retrieval_policy,
                    supported_artifacts,
                    event_source_settings,
                    integration_bindings,
                    created_at,
                    updated_at
                from domain_profiles
                where domain_id = %s
                """,
                (domain_id,),
            )
            row = cur.fetchone()

    if not row:
        return {
            "domain_id": domain_id,
            "business_scope": None,
            "prompt_policy": {},
            "retrieval_policy": {},
            "supported_artifacts": [],
            "event_source_settings": {},
            "integration_bindings": [],
            "created_at": None,
            "updated_at": None,
        }

    return _serialize_domain_profile_row(row)


@app.put("/api/domains/{domain_id}/profile")
def upsert_domain_profile(domain_id: str, req: DomainProfileUpsertRequest):
    with get_conn() as conn:
        with conn.cursor() as cur:
            _get_domain_or_404(cur, domain_id)
            cur.execute(
                """
                insert into domain_profiles (
                    domain_id,
                    business_scope,
                    prompt_policy,
                    retrieval_policy,
                    supported_artifacts,
                    event_source_settings,
                    integration_bindings
                )
                values (%s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb)
                on conflict (domain_id) do update set
                    business_scope = excluded.business_scope,
                    prompt_policy = excluded.prompt_policy,
                    retrieval_policy = excluded.retrieval_policy,
                    supported_artifacts = excluded.supported_artifacts,
                    event_source_settings = excluded.event_source_settings,
                    integration_bindings = excluded.integration_bindings,
                    updated_at = now()
                returning domain_id, business_scope, prompt_policy, retrieval_policy, supported_artifacts, event_source_settings, integration_bindings, created_at, updated_at
                """,
                (
                    domain_id,
                    req.business_scope,
                    json.dumps(req.prompt_policy),
                    json.dumps(req.retrieval_policy),
                    json.dumps(req.supported_artifacts),
                    json.dumps(req.event_source_settings),
                    json.dumps(req.integration_bindings),
                ),
            )
            row = cur.fetchone()
        conn.commit()

    return _serialize_domain_profile_row(row)

