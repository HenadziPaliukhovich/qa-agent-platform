from pathlib import Path
from uuid import uuid4
from typing import Dict, Any, Literal, Optional
from urllib.parse import quote
import json
import os
import time

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from kafka import KafkaProducer
from sse_starlette.sse import EventSourceResponse
import psycopg
import requests

from backend.services.qa_task_api.export import result_to_markdown, test_cases_to_csv

app = FastAPI(title="qa-task-api")


class TaskCreateRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    project_id: str = "default-project"
    domain_id: Optional[str] = None
    task_type: str
    mode: str = "balanced"
    approval_mode: str = "auto"
    context_scope: str = "domain_default"
    selected_context_ids: list[str] = Field(default_factory=list)
    input: Dict[str, Any]
    model_provider: str = "ollama"
    # Without a name the LLM gateway uses its default model.
    model_name: Optional[str] = None


class DomainCreateRequest(BaseModel):
    name: str
    slug: str
    description: Optional[str] = None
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
TERMINAL_STATES = {"completed", "failed", "cancelled"}
KAFKA_SEND_TIMEOUT_SECONDS = 10
RESULT_SERVICE_URL = os.getenv("RESULT_SERVICE_URL", "http://127.0.0.1:8004")
RAG_SERVICE_URL = os.getenv("RAG_SERVICE_URL", "http://127.0.0.1:8005")
LLM_GATEWAY_URL = os.getenv("LLM_GATEWAY_URL", "http://127.0.0.1:8003")
CONSOLE_PAGE = Path(__file__).resolve().parents[3] / "frontend/apps/qa-console/index.html"
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://qa:qa@127.0.0.1:5432/qa_agent")

ALLOWED_TASK_TYPES = {
    "test_case_generation",
    "requirements_analysis",
    "manual_test_case_review",
    "test_plan",
    "test_report",
    "release_readiness",
}

producer: KafkaProducer | None = None


def get_conn():
    return psycopg.connect(DATABASE_URL)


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
        print(f"[qa-task-api] Kafka producer is unavailable: {e}")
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
        print(f"[qa-task-api] Kafka send failed: {e}")
        return f"Kafka send failed: {e}"
    return None


def _mark_task_failed(task_id: str, error: str) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "update tasks set state = 'failed', updated_at = now() where task_id = %s and state = 'created'",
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
            headers={"Content-Type": request.headers.get("content-type", "application/json")},
            timeout=30,
        )
    except requests.RequestException as e:
        print(f"[qa-task-api] {request.method} {base_url}{path} failed: {e}")
        raise HTTPException(
            status_code=502,
            detail={"error": {"code": "service_unavailable", "message": "An internal service is unavailable", "details": {}}},
        ) from e
    return Response(content=response.content, status_code=response.status_code, media_type="application/json")


@app.on_event("startup")
def on_startup() -> None:
    global producer
    producer = _create_producer()


@app.on_event("shutdown")
def on_shutdown() -> None:
    global producer
    if producer is not None:
        try:
            producer.flush()
            producer.close()
        except Exception as e:
            print(f"[qa-task-api] Kafka shutdown warning: {e}")
        producer = None


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "qa-task-api",
        "kafka_enabled": producer is not None,
    }


@app.get("/", include_in_schema=False)
def console():
    return FileResponse(CONSOLE_PAGE, headers={"Cache-Control": "no-cache"})


@app.get("/api/models")
async def list_models(request: Request):
    return await _forward(request, LLM_GATEWAY_URL, "/models")


@app.api_route("/api/domains/{domain_id}/context-files", methods=["GET", "POST"])
@app.api_route("/api/domains/{domain_id}/context-files/{context_file_id}", methods=["GET", "PUT", "DELETE"])
@app.api_route("/api/knowledge/documents", methods=["GET", "POST"])
@app.api_route("/api/knowledge/documents/{document_id}", methods=["GET", "DELETE"])
async def knowledge(request: Request):
    return await _forward(request, RAG_SERVICE_URL, request.scope["path"])


@app.post("/api/tasks")
def create_task(req: TaskCreateRequest):
    return _submit_task(req)


def _submit_task(req: TaskCreateRequest, retry_of: str | None = None) -> dict:
    if req.task_type not in ALLOWED_TASK_TYPES:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "unsupported_task_type",
                "supported_task_types": sorted(ALLOWED_TASK_TYPES),
            },
        )

    task_id = f"task-{uuid4().hex[:12]}"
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
            cur.execute(
                """
                insert into tasks (task_id, project_id, domain_id, task_type, state, input_json, approval_required, context_scope, selected_context_ids)
                values (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb)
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


@app.get("/api/tasks")
def list_tasks(
    limit: int = 20,
    offset: int = Query(default=0, ge=0),
    task_type: Optional[str] = None,
    state: Optional[str] = None,
    domain_id: Optional[str] = None,
    fallback: Optional[bool] = None,
):
    safe_limit = min(max(limit, 1), 100)

    filters = []
    params: list[Any] = []
    for column, value in (("t.task_type", task_type), ("t.state", state), ("t.domain_id", domain_id)):
        if value:
            filters.append(f"{column} = %s")
            params.append(value)
    if fallback is not None:
        filters.append("coalesce((r.content_json->>'fallback')::boolean, false) = %s")
        params.append(fallback)
    where_sql = f"where {' and '.join(filters)}" if filters else ""

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select count(*)
                from tasks t
                left join results r on r.result_id = t.result_ref
                {where_sql}
                """,
                params,
            )
            total = cur.fetchone()[0]

            cur.execute(
                f"""
                select
                    t.task_id,
                    t.project_id,
                    t.domain_id,
                    t.task_type,
                    t.state,
                    t.approval_required,
                    t.context_scope,
                    t.selected_context_ids,
                    t.input_json,
                    t.created_at,
                    t.updated_at,
                    r.content_json
                from tasks t
                left join results r on r.result_id = t.result_ref
                {where_sql}
                order by t.created_at desc, t.task_id
                limit %s offset %s
                """,
                [*params, safe_limit, offset],
            )
            rows = cur.fetchall()

    tasks = []
    for row in rows:
        selected_context_ids = _safe_json_load(row[7]) or []
        input_json = _safe_json_load(row[8]) or {}

        tasks.append(
            {
                "task_id": row[0],
                "project_id": row[1],
                "domain_id": row[2],
                "task_type": row[3],
                "state": row[4],
                "approval_required": row[5],
                "context_scope": row[6],
                "selected_context_ids": selected_context_ids,
                "input": input_json,
                "created_at": row[9].isoformat() if row[9] else None,
                "updated_at": row[10].isoformat() if row[10] else None,
                "result": _safe_json_load(row[11]),
            }
        )

    return {"tasks": tasks, "total": total, "limit": safe_limit, "offset": offset}


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                    task_id,
                    project_id,
                    domain_id,
                    task_type,
                    state,
                    approval_required,
                    context_scope,
                    selected_context_ids,
                    input_json,
                    created_at,
                    updated_at
                from tasks
                where task_id = %s
                """,
                (task_id,),
            )
            row = cur.fetchone()

            error = None
            if row and row[4] == "failed":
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

    if not row:
        raise HTTPException(status_code=404, detail="Task not found")

    selected_context_ids = _safe_json_load(row[7]) or []
    input_json = _safe_json_load(row[8]) or {}
    result = _fetch_result(task_id)

    return {
        "task_id": row[0],
        "project_id": row[1],
        "domain_id": row[2],
        "task_type": row[3],
        "state": row[4],
        "approval_required": row[5],
        "context_scope": row[6],
        "selected_context_ids": selected_context_ids,
        "input": input_json,
        "created_at": row[9].isoformat() if row[9] else None,
        "updated_at": row[10].isoformat() if row[10] else None,
        "error": error,
        "result": result,
    }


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
    return row[0], _safe_json_load(row[1]) or {}, _safe_json_load(row[2])


@app.get("/api/tasks/{task_id}/export")
def export_task_result(task_id: str, format: Literal["markdown", "csv"] = "markdown"):
    state, _, result = _get_stored_task_or_404(task_id)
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

    if format == "csv":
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
        content, media_type, extension = test_cases_to_csv(result["test_cases"]), "text/csv", "csv"
    else:
        content, media_type, extension = result_to_markdown(task_id, result), "text/markdown", "md"

    return Response(
        content=content,
        media_type=f"{media_type}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{task_id}.{extension}"'},
    )


@app.post("/api/tasks/{task_id}/retry")
def retry_task(task_id: str, model_name: Optional[str] = None):
    """Run a failed or fallback task again as a new task with the same request, or with another model."""
    state, request_payload, result = _get_stored_task_or_404(task_id)
    is_fallback = state == "completed" and bool(result and result.get("fallback"))
    if state != "failed" and not is_fallback:
        raise HTTPException(
            status_code=409,
            detail={
                "error": {
                    "code": "task_not_retryable",
                    "message": "Only failed tasks and tasks with a fallback result can be retried",
                    "details": {"task_id": task_id, "state": state},
                }
            },
        )
    if model_name:
        request_payload["model_name"] = model_name
    return _submit_task(TaskCreateRequest(**request_payload), retry_of=task_id)


@app.get("/api/tasks/{task_id}/events")
def stream_task_events(task_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select 1 from tasks where task_id = %s", (task_id,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Task not found")

    def event_generator():
        last_seen_created_at = None

        while True:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    # Read the state before the events: a terminal state is stored together with its event.
                    cur.execute("select state from tasks where task_id = %s", (task_id,))
                    state_row = cur.fetchone()

                    if last_seen_created_at is None:
                        cur.execute(
                            """
                            select event_id, event_type, payload, created_at
                            from task_events
                            where task_id = %s
                            order by created_at asc
                            """,
                            (task_id,),
                        )
                    else:
                        cur.execute(
                            """
                            select event_id, event_type, payload, created_at
                            from task_events
                            where task_id = %s and created_at > %s
                            order by created_at asc
                            """,
                            (task_id, last_seen_created_at),
                        )

                    rows = cur.fetchall()

            for event_id, event_type, payload, created_at in rows:
                last_seen_created_at = created_at
                parsed_payload = _safe_json_load(payload) or {}
                yield {
                    "event": event_type,
                    "id": event_id,
                    "data": json.dumps(parsed_payload),
                }

            if not state_row or state_row[0] in TERMINAL_STATES:
                return

            time.sleep(1)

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
def archive_domain(domain_id: str):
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
def unarchive_domain(domain_id: str):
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

