from typing import Any, Optional
from uuid import uuid4
import json
import os
from pathlib import PurePath
import re

from fastapi import FastAPI, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field
import psycopg

from backend.services.qa_rag_service.documents import MAX_FILE_BYTES, MAX_TEXT_LENGTH, DocumentError, extract_text_safely
from backend.shared.errors import refuse_text
from backend.shared.logs import AccessLogMiddleware

app = FastAPI(title="qa-rag-service")
app.add_middleware(AccessLogMiddleware)
app.add_exception_handler(psycopg.DataError, refuse_text)

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://qa:qa@127.0.0.1:5432/qa_agent")


def get_conn():
    return psycopg.connect(DATABASE_URL)


class KnowledgeDocumentCreate(BaseModel):
    project_id: str = "default-project"
    service_name: Optional[str] = None
    title: str = Field(min_length=1, max_length=500)
    file_name: Optional[str] = Field(default=None, max_length=500)
    doc_type: str = "general"
    source: Optional[str] = "qa-console"
    tags: list[str] = Field(default_factory=list, max_length=50)
    content: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)


class KnowledgeDocumentUpdate(KnowledgeDocumentCreate):
    # The version that was edited: a newer one is not overwritten.
    base_version: Optional[int] = None


class KnowledgeSearchRequest(BaseModel):
    project_id: str = "default-project"
    query: str
    service_name: Optional[str] = None
    doc_types: list[str] = Field(default_factory=list)
    # Its documents take part in the word statistics, so the scores of both searches can be compared.
    domain_id: Optional[str] = None
    limit: int = 5


class DomainContextFileCreate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    file_name: Optional[str] = Field(default=None, max_length=500)
    content_type: str = Field(default="text/plain", max_length=255)
    source: Optional[str] = "qa-console"
    tags: list[str] = Field(default_factory=list, max_length=50)
    raw_content: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)


class DomainContextFileUpdate(DomainContextFileCreate):
    base_version: Optional[int] = None


class DomainContextSearchRequest(BaseModel):
    domain_id: str
    query: str
    selected_context_ids: list[str] = Field(default_factory=list)
    limit: int = 5


def normalize_text(text: str) -> str:
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _split_long(paragraph: str, size: int) -> list[str]:
    """Cut a long paragraph after a line, a sentence or at least a word."""
    parts = []
    while len(paragraph) > size:
        window = paragraph[:size]
        cut = max(window.rfind("\n"), window.rfind(". ") + 1, window.rfind("; ") + 1)
        if cut < size // 3:
            cut = window.rfind(" ")
        if cut < size // 3:
            cut = size
        parts.append(paragraph[:cut].strip())
        paragraph = paragraph[cut:].strip()
    return [part for part in [*parts, paragraph] if part]


def chunk_text(text: str, chunk_size: int = 1400, overlap: int = 200) -> list[str]:
    """Split a document into fragments at paragraphs. A fragment starts with its section heading or a bit of the previous text."""
    text = normalize_text(text)
    pieces = [part for paragraph in re.split(r"\n\s*\n", text) for part in _split_long(paragraph.strip(), chunk_size - overlap)]
    chunks: list[str] = []
    current, heading = "", ""
    for piece in pieces:
        is_heading = re.match(r"#{1,6} ", piece) and "\n" not in piece
        if current and (len(current) + len(piece) + 2 > chunk_size or (is_heading and len(current) > chunk_size // 2)):
            chunks.append(current)
            if is_heading:
                current = ""
            elif heading and len(heading) <= overlap:
                current = heading
            else:
                # From the beginning of a word.
                current = current[-overlap:].partition(" ")[2]
        if is_heading:
            heading = piece
        current = f"{current}\n\n{piece}" if current else piece
    if current:
        chunks.append(current)
    return chunks


def normalize_tags(tags: list[str]) -> list[str]:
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


def serialize_domain_context_file_row(row) -> dict:
    return {
        'context_file_id': row[0],
        'domain_id': row[1],
        'title': row[2],
        'file_name': row[3],
        'content_type': row[4],
        'source': row[5],
        'tags': row[6] or [],
        'version': row[7],
        'status': row[8],
        'created_at': row[9].isoformat() if row[9] else None,
        'updated_at': row[10].isoformat() if row[10] else None,
    }


def get_domain_or_404(cur, domain_id: str):
    cur.execute(
        "select domain_id, status from domains where domain_id = %s",
        (domain_id,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail={'error': {'code': 'domain_not_found', 'message': 'Domain was not found', 'details': {'domain_id': domain_id}}})
    return row


def get_domain_context_file_or_404(cur, domain_id: str, context_file_id: str):
    cur.execute(
        """
        select context_file_id, domain_id, title, file_name, content_type, source, tags, version, status, created_at, updated_at, raw_content
        from domain_context_files
        where domain_id = %s and context_file_id = %s
        """,
        (domain_id, context_file_id),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail={'error': {'code': 'context_file_not_found', 'message': 'Context file was not found', 'details': {'domain_id': domain_id, 'context_file_id': context_file_id}}})
    return row


def replace_domain_context_chunks(cur, domain_id: str, context_file_id: str, title: str, content_type: str, raw_content: str) -> int:
    cur.execute('delete from domain_context_chunks where context_file_id = %s', (context_file_id,))
    chunks = chunk_text(raw_content)
    metadata = json.dumps({'title': title, 'content_type': content_type})
    cur.executemany(
        """
        insert into domain_context_chunks (chunk_id, context_file_id, domain_id, chunk_index, content, token_estimate, metadata)
        values (%s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        [
            (f"chunk-{uuid4().hex[:12]}", context_file_id, domain_id, idx, chunk, estimate_tokens(chunk), metadata)
            for idx, chunk in enumerate(chunks)
        ],
    )
    return len(chunks)


# A task text is long, so a fragment matches when it has any of its words. BM25 puts the closest first: a word that is
# rare in the documents counts more than one that is everywhere, and long fragments get no advantage.
# Parameters: domain_id, project_id, query.
SCORES = """
    with scope as materialized (
      select c.chunk_id, c.search_vector, length(c.content)::float as size
      from domain_context_chunks c join domain_context_files f on f.context_file_id = c.context_file_id
      where c.domain_id = %s and f.status = 'active'
      union all
      select c.chunk_id, c.search_vector, length(c.content)::float
      from knowledge_chunks c join knowledge_documents d on d.document_id = c.document_id
      where d.project_id = %s
    ),
    totals as (select count(*)::float as fragments, avg(size) as average_size from scope),
    query as (select %s::text as text),
    stems as (select unnest(tsvector_to_array(to_tsvector('russian', text))) as word from query),
    -- The stemmer takes "лимит", "депозит" and "кредит" for verbs and cuts them to "лим", but "лимиты" to "лимит".
    words as (
      select word from stems
      union select left(word, -2) from stems where word like '___%%ит'
      union select word from query, unnest(tsvector_to_array(to_tsvector('simple', text))) word where word like '___%%ит'
    ),
    matches as (
      select s.chunk_id, s.size, w.word, cardinality(v.positions)::float as frequency
      from scope s cross join lateral unnest(s.search_vector) v join words w on w.word = v.lexeme
    ),
    weights as (
      select word, ln(1 + (fragments - count(*) + 0.5) / (count(*) + 0.5)) as weight
      from matches cross join totals group by word, fragments
    ),
    scores as (
      select m.chunk_id,
             sum(w.weight * m.frequency * 2.2 / (m.frequency + 1.2 * (0.25 + 0.75 * m.size / t.average_size))) as score
      from matches m join weights w on w.word = m.word cross join totals t
      group by m.chunk_id
    )
"""


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'qa-rag-service'}


def _store_shared_chunks(cur, document_id: str, title: str, service_name: str | None, doc_type: str, content: str) -> int:
    cur.execute('delete from knowledge_chunks where document_id = %s', (document_id,))
    chunks = chunk_text(content)
    metadata = json.dumps({'service_name': service_name, 'doc_type': doc_type, 'title': title})
    cur.executemany(
        """
        insert into knowledge_chunks (chunk_id, document_id, chunk_index, content, token_estimate, metadata)
        values (%s, %s, %s, %s, %s, %s::jsonb)
        """,
        [(f"chunk-{uuid4().hex[:12]}", document_id, idx, chunk, estimate_tokens(chunk), metadata) for idx, chunk in enumerate(chunks)],
    )
    return len(chunks)


@app.post('/api/knowledge/documents')
def create_document(payload: KnowledgeDocumentCreate, x_user_id: Optional[str] = Header(default=None)):
    document_id = f"doc-{uuid4().hex[:12]}"
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into knowledge_documents (
                  document_id, project_id, service_name, title, doc_type, source, tags, raw_content, file_name, updated_by
                ) values (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                """,
                (
                    document_id, payload.project_id, payload.service_name, payload.title, payload.doc_type, payload.source,
                    json.dumps(normalize_tags(payload.tags)), payload.content, payload.file_name, x_user_id,
                ),
            )
            chunk_count = _store_shared_chunks(cur, document_id, payload.title, payload.service_name, payload.doc_type, payload.content)
        conn.commit()

    return {'status': 'stored', 'document_id': document_id, 'title': payload.title, 'chunk_count': chunk_count}


@app.put('/api/knowledge/documents/{document_id}')
def update_document(document_id: str, payload: KnowledgeDocumentUpdate, x_user_id: Optional[str] = Header(default=None)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update knowledge_documents
                set title = %s, tags = %s::jsonb, raw_content = %s, file_name = %s, updated_by = %s, version = version + 1, updated_at = now()
                where document_id = %s and project_id = %s and version = coalesce(%s, version)
                returning service_name, doc_type, version
                """,
                (
                    payload.title, json.dumps(normalize_tags(payload.tags)), payload.content, payload.file_name, x_user_id,
                    document_id, payload.project_id, payload.base_version,
                ),
            )
            row = cur.fetchone()
            if not row:
                cur.execute('select version from knowledge_documents where document_id = %s and project_id = %s', (document_id, payload.project_id))
                current = cur.fetchone()
                if current:
                    raise version_conflict(current[0])
                raise HTTPException(status_code=404, detail={'error': 'document_not_found', 'document_id': document_id})
            chunk_count = _store_shared_chunks(cur, document_id, payload.title, row[0], row[1], payload.content)
        conn.commit()

    return {'status': 'stored', 'document_id': document_id, 'title': payload.title, 'version': row[2], 'chunk_count': chunk_count}


def version_conflict(version: int) -> HTTPException:
    message = f'Version {version} was saved in the meantime. Copy your text, open the document again and repeat your change'
    return HTTPException(status_code=409, detail={'error': {'code': 'version_conflict', 'message': message, 'details': {'version': version}}})


def _read_upload(file: UploadFile) -> tuple[str, str]:
    """Return the name of the file and its text."""
    name = PurePath((file.filename or 'document').replace('\\', '/')).name[:500]
    try:
        return name, extract_text_safely(name, file.file.read(MAX_FILE_BYTES + 1))
    except DocumentError as error:
        raise HTTPException(
            status_code=422, detail={'error': {'code': 'document_not_readable', 'message': f'{name}: {error}', 'details': {}}},
        ) from error


@app.post('/api/knowledge/extract')
def extract(file: UploadFile):
    """Only read the text of a file, for example of existing test cases."""
    name, text = _read_upload(file)
    return {'file_name': name, 'text': text}


@app.post('/api/knowledge/documents/upload')
def upload_document(file: UploadFile, replace_id: Optional[str] = None, x_user_id: Optional[str] = Header(default=None)):
    """Save a file as a new shared document, or as a new version of an existing one with its title and tags."""
    name, text = _read_upload(file)
    if not replace_id:
        return create_document(KnowledgeDocumentCreate(title=PurePath(name).stem or name, file_name=name, content=text), x_user_id)
    current = get_document(replace_id)['document']
    return update_document(
        replace_id, KnowledgeDocumentUpdate(title=current['title'], tags=current['tags'], file_name=name, content=text), x_user_id,
    )


@app.get('/api/knowledge/documents')
def list_documents(project_id: str = 'default-project'):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select d.document_id, d.project_id, d.service_name, d.title, d.doc_type, d.source, d.tags, d.created_at,
                       d.file_name, d.version, d.updated_at, length(d.raw_content), u.display_name
                from knowledge_documents d
                left join users u on u.user_id = d.updated_by
                where d.project_id = %s
                order by d.created_at desc
                """,
                (project_id,),
            )
            rows = cur.fetchall()

    return {
        'documents': [
            {
                'document_id': row[0],
                'project_id': row[1],
                'service_name': row[2],
                'title': row[3],
                'doc_type': row[4],
                'source': row[5],
                'tags': row[6] or [],
                'created_at': row[7].isoformat() if row[7] else None,
                'file_name': row[8],
                'version': row[9],
                'updated_at': row[10].isoformat() if row[10] else None,
                'length': row[11],
                'updated_by': row[12],
            }
            for row in rows
        ]
    }


@app.get('/api/knowledge/documents/{document_id}')
def get_document(document_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select document_id, project_id, service_name, title, doc_type, source, tags, raw_content, created_at, file_name, version
                from knowledge_documents
                where document_id = %s
                """,
                (document_id,),
            )
            row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail={'error': 'document_not_found', 'document_id': document_id})

    return {
        'document': {
            'document_id': row[0],
            'project_id': row[1],
            'service_name': row[2],
            'title': row[3],
            'doc_type': row[4],
            'source': row[5],
            'tags': row[6] or [],
            'content': row[7],
            'created_at': row[8].isoformat() if row[8] else None,
            'file_name': row[9],
            'version': row[10],
        }
    }


@app.delete('/api/knowledge/documents/{document_id}')
def delete_document(document_id: str, project_id: str = 'default-project'):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select document_id, project_id, title
                from knowledge_documents
                where document_id = %s and project_id = %s
                """,
                (document_id, project_id),
            )
            row = cur.fetchone()

            if not row:
                raise HTTPException(
                    status_code=404,
                    detail={
                        'error': 'document_not_found',
                        'document_id': document_id,
                        'project_id': project_id,
                    },
                )

            cur.execute(
                """
                delete from knowledge_chunks
                where document_id = %s
                """,
                (document_id,),
            )
            deleted_chunks = cur.rowcount or 0

            cur.execute(
                """
                delete from knowledge_documents
                where document_id = %s and project_id = %s
                """,
                (document_id, project_id),
            )
            deleted_documents = cur.rowcount or 0

        conn.commit()

    return {
        'status': 'deleted',
        'document_id': document_id,
        'project_id': project_id,
        'title': row[2],
        'deleted_documents': deleted_documents,
        'deleted_chunks': deleted_chunks,
    }


@app.post('/api/knowledge/search')
def search_documents(payload: KnowledgeSearchRequest):
    limit = max(1, min(payload.limit, 20))
    query = normalize_text(payload.query)
    if not query:
        raise HTTPException(status_code=400, detail={'error': 'empty_query'})

    filters = ["d.project_id = %s"]
    params: list[Any] = [payload.domain_id, payload.project_id, query, payload.project_id]

    if payload.service_name:
        # Documents saved without a service name apply to every service.
        filters.append("coalesce(d.service_name, '') in ('', %s)")
        params.append(payload.service_name)

    if payload.doc_types:
        filters.append("d.doc_type = any(%s)")
        params.append(payload.doc_types)

    params.append(limit)

    sql = f"""
        {SCORES}
        select c.chunk_id, c.document_id, d.title, d.doc_type, d.service_name, c.chunk_index, c.content, s.score
        from scores s
        join knowledge_chunks c on c.chunk_id = s.chunk_id
        join knowledge_documents d on d.document_id = c.document_id
        where {" and ".join(filters)}
        order by s.score desc, d.created_at desc, c.chunk_index asc
        limit %s
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    return {
        'query': query,
        'results': [
            {
                'chunk_id': row[0],
                'document_id': row[1],
                'title': row[2],
                'doc_type': row[3],
                'service_name': row[4],
                'chunk_index': row[5],
                'content': row[6],
                'score': float(row[7] or 0.0),
            }
            for row in rows
        ]
    }

@app.post('/api/domains/{domain_id}/context-files')
def create_domain_context_file(
    domain_id: str, payload: DomainContextFileCreate, x_user_id: Optional[str] = Header(default=None),
):
    context_file_id = f"ctx-{uuid4().hex[:12]}"
    tags = normalize_tags(payload.tags)

    with get_conn() as conn:
        with conn.cursor() as cur:
            get_domain_or_404(cur, domain_id)
            cur.execute(
                """
                insert into domain_context_files (
                  context_file_id, domain_id, title, file_name, content_type, source, tags, raw_content, updated_by, version, status
                ) values (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, 1, 'active')
                returning context_file_id, domain_id, title, file_name, content_type, source, tags, version, status, created_at, updated_at
                """,
                (
                    context_file_id,
                    domain_id,
                    payload.title,
                    payload.file_name,
                    payload.content_type,
                    payload.source,
                    json.dumps(tags),
                    payload.raw_content,
                    x_user_id,
                ),
            )
            row = cur.fetchone()
            chunk_count = replace_domain_context_chunks(cur, domain_id, context_file_id, payload.title, payload.content_type, payload.raw_content)
        conn.commit()

    response = serialize_domain_context_file_row(row)
    response['chunk_count'] = chunk_count
    return response


@app.get('/api/domains/{domain_id}/context-files')
def list_domain_context_files(domain_id: str, status: Optional[str] = None, q: Optional[str] = None):
    search = f"%{q.strip()}%" if q and q.strip() else None
    with get_conn() as conn:
        with conn.cursor() as cur:
            get_domain_or_404(cur, domain_id)
            cur.execute(
                """
                select
                  f.context_file_id,
                  f.domain_id,
                  f.title,
                  f.file_name,
                  f.content_type,
                  f.source,
                  f.tags,
                  f.version,
                  f.status,
                  f.created_at,
                  f.updated_at,
                  (select count(*) from domain_context_chunks c where c.context_file_id = f.context_file_id) as chunk_count,
                  length(f.raw_content),
                  u.display_name
                from domain_context_files f
                left join users u on u.user_id = f.updated_by
                where f.domain_id = %s
                  and (%s::text is null or f.status = %s)
                  and (
                    %s::text is null
                    or f.title ilike %s
                    or coalesce(f.file_name, '') ilike %s
                    or coalesce(f.raw_content, '') ilike %s
                  )
                order by f.created_at desc
                """,
                (domain_id, status, status, search, search, search, search),
            )
            rows = cur.fetchall()

    items = []
    for row in rows:
        item = serialize_domain_context_file_row(row[:11])
        item.update(chunk_count=row[11], length=row[12], updated_by=row[13])
        items.append(item)
    return {'context_files': items}


@app.post('/api/domains/{domain_id}/context-files/upload')
def upload_domain_context_file(
    domain_id: str, file: UploadFile, replace_id: Optional[str] = None, x_user_id: Optional[str] = Header(default=None),
):
    """Save a file as a new document, or as a new version of an existing one with its title and tags."""
    name, text = _read_upload(file)
    content_type = (file.content_type or 'text/plain')[:255]
    if not replace_id:
        return create_domain_context_file(domain_id, DomainContextFileCreate(
            title=PurePath(name).stem or name, file_name=name, content_type=content_type, raw_content=text,
        ), x_user_id)
    current = get_domain_context_file(domain_id, replace_id)
    return update_domain_context_file(domain_id, replace_id, DomainContextFileUpdate(
        title=current['title'], tags=current['tags'], file_name=name, content_type=content_type, raw_content=text,
    ), x_user_id)


@app.get('/api/domains/{domain_id}/context-files/{context_file_id}')
def get_domain_context_file(domain_id: str, context_file_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            get_domain_or_404(cur, domain_id)
            row = get_domain_context_file_or_404(cur, domain_id, context_file_id)
            cur.execute('select count(*) from domain_context_chunks where context_file_id = %s', (context_file_id,))
            chunk_count = cur.fetchone()[0]

    response = serialize_domain_context_file_row(row[:11])
    response['raw_content'] = row[11]
    response['chunk_count'] = chunk_count
    return response


@app.put('/api/domains/{domain_id}/context-files/{context_file_id}')
def update_domain_context_file(
    domain_id: str, context_file_id: str, payload: DomainContextFileUpdate, x_user_id: Optional[str] = Header(default=None),
):
    tags = normalize_tags(payload.tags)

    with get_conn() as conn:
        with conn.cursor() as cur:
            get_domain_or_404(cur, domain_id)
            get_domain_context_file_or_404(cur, domain_id, context_file_id)
            cur.execute(
                """
                update domain_context_files
                set title = %s,
                    file_name = %s,
                    content_type = %s,
                    source = %s,
                    tags = %s::jsonb,
                    raw_content = %s,
                    updated_by = %s,
                    version = version + 1,
                    updated_at = now()
                where domain_id = %s and context_file_id = %s and status = 'active' and version = coalesce(%s, version)
                returning context_file_id, domain_id, title, file_name, content_type, source, tags, version, status, created_at, updated_at
                """,
                (
                    payload.title,
                    payload.file_name,
                    payload.content_type,
                    payload.source,
                    json.dumps(tags),
                    payload.raw_content,
                    x_user_id,
                    domain_id,
                    context_file_id,
                    payload.base_version,
                ),
            )
            row = cur.fetchone()
            if not row:
                current = get_domain_context_file_or_404(cur, domain_id, context_file_id)
                if current[8] == 'active':
                    raise version_conflict(current[7])
                raise HTTPException(status_code=409, detail={'error': {'code': 'context_file_deleted', 'message': 'This document was deleted', 'details': {}}})
            chunk_count = replace_domain_context_chunks(cur, domain_id, context_file_id, payload.title, payload.content_type, payload.raw_content)
        conn.commit()

    response = serialize_domain_context_file_row(row)
    response['chunk_count'] = chunk_count
    return response


@app.delete('/api/domains/{domain_id}/context-files/{context_file_id}')
def delete_domain_context_file(domain_id: str, context_file_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            get_domain_or_404(cur, domain_id)
            get_domain_context_file_or_404(cur, domain_id, context_file_id)
            cur.execute(
                """
                update domain_context_files
                set status = 'deleted', updated_at = now()
                where domain_id = %s and context_file_id = %s
                returning context_file_id, domain_id, status, updated_at
                """,
                (domain_id, context_file_id),
            )
            row = cur.fetchone()
        conn.commit()

    return {
        'context_file_id': row[0],
        'domain_id': row[1],
        'status': row[2],
        'updated_at': row[3].isoformat() if row[3] else None,
    }

@app.post('/api/domains/context-search')
def search_domain_context(payload: DomainContextSearchRequest):
    search_limit = min(max(payload.limit, 1), 20)
    query_text = normalize_text(payload.query)
    if not query_text:
        raise HTTPException(status_code=400, detail={'error': {'code': 'invalid_query', 'message': 'Query must not be empty'}})

    selected_ids = payload.selected_context_ids

    with get_conn() as conn:
        with conn.cursor() as cur:
            get_domain_or_404(cur, payload.domain_id)
            cur.execute(
                f"""
                {SCORES}
                select
                  c.chunk_id,
                  c.context_file_id,
                  c.chunk_index,
                  c.content,
                  c.token_estimate,
                  f.title,
                  f.file_name,
                  f.tags,
                  s.score
                from domain_context_chunks c
                join domain_context_files f on f.context_file_id = c.context_file_id
                left join scores s on s.chunk_id = c.chunk_id
                where c.domain_id = %s
                  and f.status = 'active'
                  -- Files selected by the user are used even when no word matches.
                  and case when %s then c.context_file_id = any(%s) else s.score is not null end
                order by s.score desc nulls last, f.created_at desc, c.chunk_index asc
                limit %s
                """,
                (
                    payload.domain_id, 'default-project', query_text,
                    payload.domain_id, bool(selected_ids), selected_ids, search_limit,
                ),
            )
            rows = cur.fetchall()

    items = []
    for row in rows:
        items.append({
            'chunk_id': row[0],
            'context_file_id': row[1],
            'chunk_index': row[2],
            'content': row[3],
            'token_estimate': row[4],
            'title': row[5],
            'file_name': row[6],
            'tags': row[7] or [],
            'score': float(row[8]) if row[8] is not None else 0.0,
        })

    return {'items': items}


@app.get('/api/domains/{domain_id}/search')
def preview_search(domain_id: str, q: str):
    """What the model would read for a text: lets the team check its documents before running a task."""
    found = search_domain_context(DomainContextSearchRequest(domain_id=domain_id, query=q[:2000], limit=10))['items']
    shared = search_documents(KnowledgeSearchRequest(domain_id=domain_id, query=q[:2000], limit=10))['results']
    items = [
        {'title': item['title'], 'content': item['content'], 'score': round(item['score'], 2), 'shared': 'document_id' in item}
        for item in [*found, *shared]
    ]
    return {'items': sorted(items, key=lambda item: -item['score'])[:10]}
