-- 独立的 waimao CRM schema。仅保存迁移脚本；不会自动应用到任何 Supabase 项目。
create schema if not exists waimao;
grant usage on schema waimao to authenticated, service_role;

create table if not exists waimao.profiles (
  user_id uuid primary key references auth.users(id) on delete cascade,
  username text not null unique,
  email text not null,
  role text not null check (role in ('admin', 'employee')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists waimao.tasks (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  keyword text not null,
  target_count integer not null check (target_count between 1 and 100),
  status text not null default 'draft'
    check (status in ('draft', 'queued', 'running', 'completed', 'failed', 'cancelled')),
  progress_count integer not null default 0 check (progress_count >= 0),
  error_message text,
  created_by uuid references auth.users(id) on delete set null,
  started_at timestamptz,
  finished_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists waimao.leads (
  id uuid primary key default gen_random_uuid(),
  task_id uuid references waimao.tasks(id) on delete set null,
  company_name text not null,
  website text not null,
  website_domain text not null unique,
  business_email text not null default '',
  phone text not null default '',
  summary text not null default '',
  source_url text not null,
  industry text not null default '',
  status text not null default '待联系' check (status in ('待联系', '已联系')),
  result text check (result in ('有效', '无效')),
  reason text check (reason in ('空号', '无人接听', '号码错误', '没意向', '进一步跟进')),
  collected_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  updated_by uuid references auth.users(id) on delete set null,
  constraint waimao_leads_result_reason_check check (
    (result is distinct from '有效' or reason is null)
    and (result is distinct from '无效' or reason is not null)
  )
);

create index if not exists waimao_tasks_status_created_idx
  on waimao.tasks (status, created_at);
create index if not exists waimao_leads_status_result_idx
  on waimao.leads (status, result);
create index if not exists waimao_leads_task_idx on waimao.leads (task_id);

alter table waimao.profiles enable row level security;
alter table waimao.tasks enable row level security;
alter table waimao.leads enable row level security;

grant select, insert, update, delete on waimao.profiles, waimao.tasks, waimao.leads to authenticated;
grant all on waimao.profiles, waimao.tasks, waimao.leads to service_role;

drop policy if exists "profiles read own or admin" on waimao.profiles;
create policy "profiles read own or admin" on waimao.profiles
  for select to authenticated
  using (
    user_id = (select auth.uid())
    or (select auth.jwt() -> 'app_metadata' ->> 'role') = 'admin'
  );
drop policy if exists "admins manage profiles" on waimao.profiles;
create policy "admins manage profiles" on waimao.profiles
  for all to authenticated
  using ((select auth.jwt() -> 'app_metadata' ->> 'role') = 'admin')
  with check ((select auth.jwt() -> 'app_metadata' ->> 'role') = 'admin');

drop policy if exists "admins manage tasks" on waimao.tasks;
create policy "admins manage tasks" on waimao.tasks
  for all to authenticated
  using ((select auth.jwt() -> 'app_metadata' ->> 'role') = 'admin')
  with check ((select auth.jwt() -> 'app_metadata' ->> 'role') = 'admin');

drop policy if exists "staff manage leads" on waimao.leads;
create policy "staff manage leads" on waimao.leads
  for all to authenticated
  using ((select auth.jwt() -> 'app_metadata' ->> 'role') in ('admin', 'employee'))
  with check ((select auth.jwt() -> 'app_metadata' ->> 'role') in ('admin', 'employee'));

-- 部署后在 Supabase SQL Editor 中按实际管理员邮箱执行一次，再邀请员工。
-- update auth.users
-- set raw_app_meta_data = coalesce(raw_app_meta_data, '{}'::jsonb) || '{"role":"admin"}'::jsonb
-- where lower(email) = lower('admin@example.com');
-- insert into waimao.profiles (user_id, username, email, role)
-- select id, email, email, 'admin' from auth.users where lower(email) = lower('admin@example.com')
-- on conflict (user_id) do update set username = excluded.username, email = excluded.email, role = excluded.role;
