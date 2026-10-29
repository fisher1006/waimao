"""数据库访问层。

线上使用 Supabase Postgres（SUPABASE_DB_URL），本地和测试回退到 SQLite。
两边共用一套 SQL：时间统一存 ISO 文本，布尔用 0/1，主键在应用层生成。
"""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent

SCHEMA_SQL = """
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
create index if not exists leads_task_collected_idx on waimao.leads (task_id, collected_at desc);
create index if not exists seen_last_idx on waimao.seen_domains (last_seen desc);
create index if not exists tasks_status_idx on waimao.tasks (status, created_at);
create index if not exists runs_task_idx on waimao.task_runs (task_id, created_at desc);
create index if not exists queries_keyword_idx on waimao.crawl_queries (keyword, region, status);
"""


def database_url() -> str:
    return os.getenv("SUPABASE_DB_URL", "").strip()


def sqlite_path() -> Path:
    configured = os.getenv("CRM_SQLITE_PATH", "").strip()
    path = Path(configured).expanduser() if configured else ROOT / "data" / "waimao.sqlite3"
    if not path.is_absolute():
        path = ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _sqlite_schema() -> str:
    sql = re.sub(r"create schema if not exists waimao;\s*", "", SCHEMA_SQL)
    return sql.replace("waimao.", "")


class Cursor:
    def __init__(self, raw: Any, postgres: bool) -> None:
        self._raw = raw
        self._postgres = postgres

    def fetchone(self) -> dict[str, Any] | None:
        row = self._raw.fetchone()
        if row is None:
            return None
        return row if self._postgres else dict(row)

    def fetchall(self) -> list[dict[str, Any]]:
        rows = self._raw.fetchall()
        return rows if self._postgres else [dict(row) for row in rows]

    @property
    def rowcount(self) -> int:
        return self._raw.rowcount


class Connection:
    def __init__(self, raw: Any, postgres: bool) -> None:
        self.raw = raw
        self.postgres = postgres

    def execute(self, sql: str, params: Iterable[Any] = ()) -> Cursor:
        params = tuple(value.replace("\x00", "") if isinstance(value, str) else value for value in params)
        if self.postgres:
            return Cursor(self.raw.execute(sql.replace("?", "%s"), tuple(params)), True)
        return Cursor(self.raw.execute(sql.replace("waimao.", ""), tuple(params)), False)

    def executescript(self, sql: str) -> None:
        if not self.postgres:
            self.raw.executescript(sql)
            return
        for statement in sql.split(";"):
            statement = statement.strip()
            if statement:
                self.raw.execute(statement)

    def commit(self) -> None:
        if not self.postgres:
            self.raw.commit()

    def close(self) -> None:
        self.raw.close()

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.commit()
            elif not self.postgres:
                self.raw.rollback()
        finally:
            self.close()


def connect() -> Connection:
    url = database_url()
    if url:
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(url, row_factory=dict_row, autocommit=True, prepare_threshold=None)
        return Connection(raw, True)
    raw = sqlite3.connect(sqlite_path(), timeout=20)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA foreign_keys=ON")
    raw.execute("PRAGMA journal_mode=WAL")
    raw.execute("PRAGMA busy_timeout=20000")
    return Connection(raw, False)


def ensure_schema() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA_SQL if conn.postgres else _sqlite_schema())
