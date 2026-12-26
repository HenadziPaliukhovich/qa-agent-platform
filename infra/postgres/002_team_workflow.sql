-- Users, sessions, result versions, stories and search. Only adds to the existing tables.

create table if not exists users (
  user_id varchar(64) primary key,
  username varchar(64) not null,
  display_name varchar(255) not null,
  password_hash text not null,
  role varchar(16) not null default 'member',
  active boolean not null default true,
  must_change_password boolean not null default false,
  created_at timestamptz not null default now(),
  last_login_at timestamptz,
  constraint chk_users_role check (role in ('lead', 'member'))
);

create unique index if not exists uq_users_username on users (lower(username));

create table if not exists sessions (
  -- SHA-256 of the cookie: a copy of the table does not let anyone in.
  token_hash varchar(64) primary key,
  user_id varchar(64) not null references users(user_id) on delete cascade,
  csrf_token varchar(64) not null,
  created_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now()
);

create index if not exists idx_sessions_user on sessions (user_id);

-- One row per attempt that did not end with a login.
create table if not exists login_failures (
  failure_id bigint generated always as identity primary key,
  username varchar(255) not null,
  address varchar(255) not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_login_failures_created_at on login_failures (created_at);

alter table tasks
  add column if not exists story varchar(255),
  add column if not exists created_by varchar(64) references users(user_id) on delete set null,
  add column if not exists parent_task_id varchar(64),
  add column if not exists started_at timestamptz,
  add column if not exists finished_at timestamptz,
  add column if not exists attempts integer not null default 0;

create index if not exists idx_tasks_created_at on tasks (created_at desc, task_id);
create index if not exists idx_tasks_state on tasks (state);
create index if not exists idx_tasks_story on tasks (story, created_at desc);

-- Every change of a result is a new row; tasks.result_ref points to the current one.
alter table results
  add column if not exists version integer not null default 1,
  add column if not exists created_by varchar(64) references users(user_id) on delete set null,
  add column if not exists note varchar(500);

with numbered as (
  select result_id, row_number() over (partition by task_id order by created_at, result_id) as version from results
)
update results r set version = n.version from numbered n where n.result_id = r.result_id and r.version <> n.version;

create unique index if not exists uq_results_task_version on results (task_id, version);

-- An approval belongs to one version of the result.
alter table approvals add column if not exists result_id varchar(64);

create index if not exists idx_approvals_result on approvals (result_id, created_at desc);

-- Search over the entered text and the text of the results. A tsvector holds 1 MB, so huge texts are left out.
alter table tasks add column if not exists search_vector tsvector generated always as (
  case when octet_length((input_json->'input')::text) < 300000
  then jsonb_to_tsvector('simple'::regconfig, input_json->'input', '["string", "numeric"]'::jsonb) else ''::tsvector end
) stored;
alter table results add column if not exists search_vector tsvector generated always as (
  case when octet_length(content_json::text) < 300000
  then jsonb_to_tsvector('simple'::regconfig, content_json, '["string", "numeric"]'::jsonb) else ''::tsvector end
) stored;


-- Shared documents can now be changed like the documents of a domain.
alter table knowledge_documents
  add column if not exists file_name varchar(500),
  add column if not exists version integer not null default 1,
  add column if not exists updated_by varchar(64) references users(user_id) on delete set null;

alter table domain_context_files
  add column if not exists updated_by varchar(64) references users(user_id) on delete set null;

-- The configuration "russian" stems English words with the English rules and Cyrillic words with the Russian ones,
-- so both languages are found by any form of a word. The title of the document takes part in the search.
drop index if exists idx_knowledge_chunks_search_vector;
drop index if exists idx_domain_context_chunks_search_content;
alter table knowledge_chunks drop column if exists search_vector;
alter table domain_context_chunks drop column if exists search_vector;
alter table knowledge_chunks add column search_vector tsvector
  generated always as (to_tsvector('russian'::regconfig, coalesce(metadata->>'title', '') || ' ' || coalesce(content, ''))) stored;
alter table domain_context_chunks add column search_vector tsvector
  generated always as (to_tsvector('russian'::regconfig, coalesce(metadata->>'title', '') || ' ' || coalesce(content, ''))) stored;

create index if not exists idx_knowledge_chunks_search_vector on knowledge_chunks using gin (search_vector);
create index if not exists idx_domain_context_chunks_search_vector on domain_context_chunks using gin (search_vector);
