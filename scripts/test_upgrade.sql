-- Data of the version before 1.0 for test_upgrade.sh.
insert into domains (domain_id, name, slug) values ('00000000-0000-0000-0000-000000000001', 'Касса', 'kassa');
insert into domain_context_files (context_file_id, domain_id, title, raw_content)
values ('ctx-1', '00000000-0000-0000-0000-000000000001', 'Limits', 'Лимит вывода 500 EUR. The purchase limit is 100 EUR.');
insert into domain_context_chunks (chunk_id, context_file_id, domain_id, chunk_index, content) values
  ('chunk-1', 'ctx-1', '00000000-0000-0000-0000-000000000001', 0, 'Лимит вывода 500 EUR.'),
  ('chunk-2', 'ctx-1', '00000000-0000-0000-0000-000000000001', 1, 'The purchase limit is 100 EUR.');
insert into tasks (task_id, project_id, task_type, state, input_json) values
  ('task-1', 'default-project', 'test_plan', 'completed', '{"input": {"title": "Оплата картой"}}'),
  ('task-2', 'default-project', 'test_plan', 'completed',
   (select jsonb_build_object('input', jsonb_build_object('text', string_agg(md5(n::text), ' '))) from generate_series(1, 60000) n));
insert into results (result_id, task_id, schema_name, content_json)
values ('result-1', 'task-1', 'qa_test_plan', '{"summary": "Old summary"}');
