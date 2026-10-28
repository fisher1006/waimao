-- 外贸线索采集 CRM 的 Supabase 结构（waimao schema）。
-- 应用启动时也会自动建表；此文件用于人工初始化/审阅。


create schema if not exists waimao;

create table if not exists waimao.profiles (
  user_id text primary key,
  username text not null unique,
  role text not null check (role in ('admin', 'employee')),
  password_hash text not null,
  active integer not null default 1,
  created_at text not null,
  updated_at text not null
);

create table if not exists waimao.sessions (
  access_token text primary key,
  refresh_token text not null unique,
  user_id text not null,
  expires_at bigint not null
);

create table if not exists waimao.tasks (
  id text primary key,
  name text not null,
  keyword text not null,
  region text not null default '全国',
  target_count integer not null default 100,
  daily_target integer not null default 0,
  auto_run integer not null default 0,
  status text not null default 'draft'
    check (status in ('draft', 'queued', 'running', 'completed', 'failed', 'cancelled')),
  progress_count integer not null default 0,
  candidate_count integer not null default 0,
  qualified_count integer not null default 0,
  contactable_count integer not null default 0,
  duplicate_count integer not null default 0,
  last_run_date text not null default '',
  last_attempt_at text,
  error_message text,
  created_by text,
  started_at text,
  finished_at text,
  created_at text not null,
  updated_at text not null
);

create table if not exists waimao.task_runs (
  id text primary key,
  task_id text not null,
  keyword text not null,
  region text not null default '全国',
  target_count integer not null,
  status text not null default 'queued'
    check (status in ('queued', 'running', 'completed', 'failed', 'cancelled')),
  search_queries text not null default '[]',
  search_results integer not null default 0,
  pages_fetched integer not null default 0,
  qualified_count integer not null default 0,
  contactable_count integer not null default 0,
  existing_count integer not null default 0,
  inserted_count integer not null default 0,
  model text not null default '',
  reject_reasons text not null default '{}',
  ai_calls integer not null default 0,
  ai_tokens integer not null default 0,
  error_message text,
  started_at text,
  finished_at text,
  created_at text not null,
  updated_at text not null
);

create table if not exists waimao.leads (
  id text primary key,
  task_id text,
  company_name text not null,
  phone_raw text not null,
  phone_normalized text not null,
  phone_validation_status text not null default '格式通过',
  website text not null default '',
  website_domain text not null default '',
  business_email text not null default '',
  contact_name text not null default '',
  location text not null default '',
  industry text not null default '',
  discovery_channel text not null default '',
  discovery_source_url text not null default '',
  contact_source_url text not null default '',
  business_evidence text not null default '',
  qualification_status text not null default '通过',
  qualification_reason text not null default '',
  source_query text not null default '',
  contact_status text not null default '待联系',
  contact_result text,
  contact_result_custom text not null default '',
  contact_note text not null default '',
  collected_at text not null,
  updated_at text not null,
  updated_by text not null default ''
);

create table if not exists waimao.seen_domains (
  domain text primary key,
  first_seen text not null,
  last_seen text not null,
  attempts integer not null default 1
);

create table if not exists waimao.crawl_queries (
  id text primary key,
  task_id text not null,
  keyword text not null,
  region text not null default '全国',
  query text not null,
  origin text not null default 'ai' check (origin in ('ai', 'template', 'manual')),
  status text not null default 'pending' check (status in ('pending', 'used', 'exhausted')),
  uses integer not null default 0,
  leads_found integer not null default 0,
  last_used_at text,
  created_at text not null,
  unique (query)
);

create index if not exists leads_phone_idx on waimao.leads (phone_normalized);
create index if not exists leads_domain_idx on waimao.leads (website_domain);
create index if not exists leads_collected_idx on waimao.leads (collected_at desc);
create index if not exists tasks_status_idx on waimao.tasks (status, created_at);
create index if not exists runs_task_idx on waimao.task_runs (task_id, created_at desc);
create index if not exists queries_keyword_idx on waimao.crawl_queries (keyword, region, status);
