-- 每次启动单独保存关键词快照、搜索过程计数与最终状态。
create table if not exists waimao.task_runs (
  id uuid primary key default gen_random_uuid(),
  task_id uuid not null references waimao.tasks(id) on delete cascade,
  keyword text not null,
  target_count integer not null check (target_count between 1 and 100),
  status text not null default 'queued'
    check (status in ('queued', 'running', 'completed', 'failed', 'cancelled')),
  search_queries text not null default '[]',
  search_results integer not null default 0 check (search_results >= 0),
  pages_fetched integer not null default 0 check (pages_fetched >= 0),
  qualified_count integer not null default 0 check (qualified_count >= 0),
  contactable_count integer not null default 0 check (contactable_count >= 0),
  existing_count integer not null default 0 check (existing_count >= 0),
  inserted_count integer not null default 0 check (inserted_count >= 0),
  model text not null default '',
  error_message text,
  started_at timestamptz,
  finished_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists waimao_task_runs_task_created_idx
  on waimao.task_runs (task_id, created_at desc);

alter table waimao.task_runs enable row level security;
grant all on waimao.task_runs to service_role;
revoke all on waimao.task_runs from anon, authenticated;

alter table waimao.task_runs add column if not exists contactable_count integer not null default 0;
alter table waimao.task_runs add column if not exists existing_count integer not null default 0;

notify pgrst, 'reload schema';
