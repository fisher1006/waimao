from __future__ import annotations

import json
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from lead_agent import run_ai_lead_agent_detailed


class CRMError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


ROOT = Path(__file__).resolve().parent


def _database_mode() -> str:
    mode = os.getenv("CRM_DATABASE", "local").strip().lower()
    if mode not in {"local", "supabase"}:
        raise CRMError("CRM_DATABASE 只能是 local 或 supabase。", 500)
    return mode


def _local_db_path() -> Path:
    path = Path(os.getenv("CRM_SQLITE_PATH", str(ROOT / "data" / "waimao.sqlite3"))).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _connect_local() -> sqlite3.Connection:
    connection = sqlite3.connect(_local_db_path(), timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


def _normalize_username(username: str) -> str:
    return username.strip().lower()


def init_local_database() -> None:
    with _connect_local() as db:
        db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS profiles (
              user_id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, role TEXT NOT NULL
                CHECK(role IN ('admin','employee')), password_hash TEXT NOT NULL,
              active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
              access_token TEXT PRIMARY KEY, refresh_token TEXT NOT NULL UNIQUE,
              user_id TEXT NOT NULL REFERENCES profiles(user_id) ON DELETE CASCADE,
              expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
              id TEXT PRIMARY KEY, name TEXT NOT NULL, keyword TEXT NOT NULL,
              target_count INTEGER NOT NULL CHECK(target_count BETWEEN 1 AND 100),
              status TEXT NOT NULL DEFAULT 'draft', progress_count INTEGER NOT NULL DEFAULT 0,
              error_message TEXT, created_by TEXT REFERENCES profiles(user_id),
              started_at TEXT, finished_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS tasks_status_created_idx ON tasks(status, created_at);
            CREATE TABLE IF NOT EXISTS task_runs (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
              keyword TEXT NOT NULL, target_count INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'queued'
                CHECK(status IN ('queued','running','completed','failed','cancelled')),
              search_queries TEXT NOT NULL DEFAULT '[]', search_results INTEGER NOT NULL DEFAULT 0,
              pages_fetched INTEGER NOT NULL DEFAULT 0, qualified_count INTEGER NOT NULL DEFAULT 0,
              inserted_count INTEGER NOT NULL DEFAULT 0, model TEXT NOT NULL DEFAULT '',
              error_message TEXT, started_at TEXT, finished_at TEXT, created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS task_runs_task_created_idx ON task_runs(task_id, created_at);
            CREATE TABLE IF NOT EXISTS leads (
              id TEXT PRIMARY KEY, task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
              company_name TEXT NOT NULL, website TEXT NOT NULL, website_domain TEXT NOT NULL UNIQUE,
              business_email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
              source_url TEXT NOT NULL, industry TEXT NOT NULL DEFAULT '',
              status TEXT NOT NULL DEFAULT '待联系' CHECK(status IN ('待联系','已联系')),
              result TEXT CHECK(result IN ('有效','无效') OR result IS NULL),
              reason TEXT CHECK(reason IN ('空号','无人接听','号码错误','没意向','进一步跟进') OR reason IS NULL),
              collected_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              updated_by TEXT REFERENCES profiles(user_id),
              CHECK((result IS DISTINCT FROM '有效' OR reason IS NULL)
                AND (result IS DISTINCT FROM '无效' OR reason IS NOT NULL))
            );
            CREATE INDEX IF NOT EXISTS leads_status_result_idx ON leads(status, result);
            CREATE INDEX IF NOT EXISTS leads_task_idx ON leads(task_id);
        """)
        profile_columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)").fetchall()}
        if "active" not in profile_columns:
            db.execute("ALTER TABLE profiles ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
            profile_columns.add("active")
        if "username" not in profile_columns:
            db.execute("ALTER TABLE profiles ADD COLUMN username TEXT")
            db.execute("UPDATE profiles SET username=email WHERE username IS NULL OR username=''" )
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS profiles_username_unique_idx ON profiles(username)")
        username = _normalize_username(os.getenv("LOCAL_ADMIN_USERNAME", "admin"))
        password = os.getenv("LOCAL_ADMIN_PASSWORD", "ChangeMe123!")
        if not username or len(password) < 6:
            raise CRMError("本地管理员账号不能为空，密码至少 6 位。", 500)
        existing = db.execute("SELECT user_id FROM profiles WHERE lower(username)=?", (username,)).fetchone()
        if not existing:
            user_id = str(uuid.uuid4())
            now = datetime.now(timezone.utc).isoformat()
            profile_columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)").fetchall()}
            profile = {
                "user_id": user_id, "username": username, "role": "admin",
                "password_hash": _password_hash(password), "active": 1,
                "created_at": now, "updated_at": now,
            }
            # 旧本地数据库可能仍有历史 email 非空列；它不参与认证，只为避免启动时破坏旧数据。
            if "email" in profile_columns:
                profile["email"] = f"{user_id}@legacy.invalid"
            db.execute(
                f"INSERT INTO profiles({','.join(profile)}) VALUES({','.join('?' for _ in profile)})",
                list(profile.values()),
            )


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 180_000)
    return f"{salt.hex()}:{digest.hex()}"


def _password_matches(password: str, encoded: str) -> bool:
    try:
        salt_hex, digest_hex = encoded.split(":", 1)
        actual = _password_hash(password, bytes.fromhex(salt_hex)).split(":", 1)[1]
        return hmac.compare_digest(actual, digest_hex)
    except (ValueError, TypeError):
        return False


def _create_session(user_id: str) -> dict[str, Any]:
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
    expires = int(time.time()) + 3600
    if _database_mode() == "local":
        with _connect_local() as db:
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (access, refresh, user_id, expires))
    else:
        _db("POST", "sessions", body={
            "access_token": access, "refresh_token": refresh,
            "user_id": user_id, "expires_at": expires,
        })
    return {"access_token": access, "refresh_token": refresh, "expires_in": 3600}


def revoke_session(access_token: str = "", refresh_token: str = "") -> None:
    if _database_mode() == "local":
        with _connect_local() as db:
            if access_token:
                db.execute("DELETE FROM sessions WHERE access_token=?", (access_token,))
            if refresh_token:
                db.execute("DELETE FROM sessions WHERE refresh_token=?", (refresh_token,))
        return
    if access_token:
        _db("DELETE", "sessions", query={"access_token": f"eq.{access_token}"})
    if refresh_token:
        _db("DELETE", "sessions", query={"refresh_token": f"eq.{refresh_token}"})


def _settings() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    secret = os.getenv("SUPABASE_SECRET_KEY", "").strip()
    if not url or not secret:
        raise CRMError("后端尚未配置 SUPABASE_URL 和 SUPABASE_SECRET_KEY。", 503)
    return url, secret


def _request(method: str, path: str, *, key: str, token: str = "", schema: str = "", **kwargs: Any) -> Any:
    url, _ = _settings()
    headers = {"apikey": key, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if schema:
        headers["Accept-Profile"] = schema
        if method.upper() not in {"GET", "HEAD"}:
            headers["Content-Profile"] = schema
    if kwargs.pop("prefer_return", False):
        headers["Prefer"] = "return=representation"
    headers.update(kwargs.pop("headers", {}))
    try:
        response = requests.request(method, url + path, headers=headers, timeout=(5, 30), **kwargs)
    except requests.RequestException as exc:
        raise CRMError("无法连接 Supabase，请检查 URL 和网络。", 502) from exc
    if response.status_code >= 400:
        try:
            detail = response.json().get("message") or response.json().get("msg") or ""
        except (ValueError, AttributeError):
            detail = ""
        raise CRMError(str(detail)[:400] or "Supabase 请求失败。", response.status_code)
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise CRMError("Supabase 返回格式错误。", 502) from exc


def login(username: str, password: str) -> dict[str, Any]:
    username = _normalize_username(username)
    if _database_mode() == "local":
        with _connect_local() as db:
            user = db.execute("SELECT * FROM profiles WHERE lower(username)=?", (username,)).fetchone()
        if (not user or not user["active"]
                or not _password_matches(password, user["password_hash"])):
            raise CRMError("账号或密码错误。", 401)
        return _create_session(user["user_id"])
    profiles = _db("GET", "profiles", query={
            "select": "user_id,username,role,password_hash,active", "username": f"eq.{username}", "limit": "1",
    }) or []
    if (not profiles or not profiles[0].get("active", True)
            or not _password_matches(password, profiles[0].get("password_hash", ""))):
        raise CRMError("账号或密码错误。", 401)
    return _create_session(profiles[0]["user_id"])


def refresh_session(refresh_token: str) -> dict[str, Any]:
    if _database_mode() == "local":
        with _connect_local() as db:
            session = db.execute("SELECT * FROM sessions WHERE refresh_token=?", (refresh_token,)).fetchone()
            if not session:
                raise CRMError("登录已过期，请重新登录。", 401)
            user_id = session["user_id"]
            db.execute("DELETE FROM sessions WHERE refresh_token=?", (refresh_token,))
        return _create_session(user_id)
    sessions = _db("GET", "sessions", query={
        "select": "user_id", "refresh_token": f"eq.{refresh_token}", "limit": "1",
    }) or []
    if not sessions:
        raise CRMError("登录已过期，请重新登录。", 401)
    _db("DELETE", "sessions", query={"refresh_token": f"eq.{refresh_token}"})
    return _create_session(sessions[0]["user_id"])


def get_user(access_token: str) -> dict[str, Any]:
    if _database_mode() == "local":
        with _connect_local() as db:
            row = db.execute("""
              SELECT p.user_id AS id,p.username,p.role AS crm_role,s.expires_at
              FROM sessions s JOIN profiles p ON p.user_id=s.user_id
              WHERE s.access_token=? AND p.active=1
            """, (access_token,)).fetchone()
        if not row or row["expires_at"] <= int(time.time()):
            if row:
                with _connect_local() as db:
                    db.execute("DELETE FROM sessions WHERE access_token=?", (access_token,))
            raise CRMError("登录已过期，请重新登录。", 401)
        return dict(row)
    sessions = _db("GET", "sessions", query={
        "select": "user_id,expires_at", "access_token": f"eq.{access_token}", "limit": "1",
    }) or []
    if not sessions or int(sessions[0]["expires_at"]) <= int(time.time()):
        if sessions:
            _db("DELETE", "sessions", query={"access_token": f"eq.{access_token}"})
        raise CRMError("登录已过期，请重新登录。", 401)
    profiles = _db("GET", "profiles", query={
        "select": "user_id,username,role,active", "user_id": f"eq.{sessions[0]['user_id']}", "limit": "1",
    }) or []
    if (not profiles or profiles[0].get("role") not in {"admin", "employee"}
            or not profiles[0].get("active", True)):
        raise CRMError("账号尚未分配 CRM 角色，请联系管理员。", 403)
    profile = profiles[0]
    return {
        "id": profile["user_id"], "username": profile["username"],
        "crm_role": profile["role"], "expires_at": sessions[0]["expires_at"],
    }


def _db(method: str, resource: str, *, query: dict[str, str] | None = None, body: Any = None,
        prefer_return: bool = False, resolution: str = "") -> Any:
    if _database_mode() == "local":
        return _local_db(method, resource, query or {}, body, resolution)
    _, secret = _settings()
    params = urllib.parse.urlencode(query or {}, safe="(),.*")
    path = f"/rest/v1/{resource}" + (f"?{params}" if params else "")
    extra_headers = {"Content-Type": "application/json"}
    if resolution:
        extra_headers["Prefer"] = f"resolution={resolution},return=representation"
    result = _request(
        method, path, key=secret, schema="waimao",
        json=body if body is not None else None, prefer_return=prefer_return,
        headers=extra_headers,
    )
    return result


def _delete_sessions_for_user(user_id: str) -> None:
    """按数据库模式撤销账号的全部会话。"""
    if _database_mode() == "local":
        with _connect_local() as db:
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return
    _db("DELETE", "sessions", query={"user_id": f"eq.{user_id}"})


def init_supabase_database() -> None:
    """初始化 Supabase 中的 CRM 管理员，不依赖 Supabase Auth。"""
    if _database_mode() != "supabase":
        return
    username = _normalize_username(os.getenv("SUPABASE_ADMIN_USERNAME", ""))
    password = os.getenv("SUPABASE_ADMIN_PASSWORD", "")
    if not username or any(char.isspace() for char in username) or len(password) < 6:
        raise CRMError("Supabase 模式需要配置 SUPABASE_ADMIN_USERNAME，且管理员密码至少 6 位。", 500)
    profiles = _db("GET", "profiles", query={
        "select": "user_id,username,role,active", "username": f"eq.{username}", "limit": "1",
    }) or []
    if not profiles:
        now = datetime.now(timezone.utc).isoformat()
        _db("POST", "profiles", body={
            "user_id": str(uuid.uuid4()), "username": username, "role": "admin",
            "password_hash": _password_hash(password), "active": True,
            "created_at": now, "updated_at": now,
        })
    elif profiles[0].get("role") != "admin":
        raise CRMError("SUPABASE_ADMIN_USERNAME 已被普通员工账号占用，请更换管理员账号。", 500)


_LOCAL_COLUMNS = {
    "profiles": {"user_id", "username", "role", "password_hash", "active", "created_at", "updated_at"},
    "tasks": {"id", "name", "keyword", "target_count", "status", "progress_count",
              "error_message", "created_by", "started_at", "finished_at", "created_at", "updated_at"},
    "task_runs": {"id", "task_id", "keyword", "target_count", "status", "search_queries",
                   "search_results", "pages_fetched", "qualified_count", "inserted_count", "model",
                   "error_message", "started_at", "finished_at", "created_at", "updated_at"},
    "leads": {"id", "task_id", "company_name", "website", "website_domain", "business_email", "phone",
              "summary", "source_url", "industry", "status", "result", "reason", "collected_at",
              "updated_at", "updated_by"},
}


def _local_where(query: dict[str, str], resource: str) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    columns = _LOCAL_COLUMNS[resource]
    for key, value in query.items():
        if key in {"select", "order", "limit", "on_conflict", "or"}:
            continue
        if key not in columns:
            raise CRMError("本地数据库查询字段不支持。", 400)
        operator, separator, expected = value.partition(".")
        if not separator:
            raise CRMError("本地数据库筛选格式错误。", 400)
        if operator == "eq":
            clauses.append(f'"{key}" = ?')
            values.append(expected)
        elif operator == "ilike":
            clauses.append(f'lower("{key}") LIKE lower(?)')
            values.append(expected.replace("*", "%"))
        else:
            raise CRMError("本地数据库筛选操作不支持。", 400)
    if query.get("or") and resource == "leads":
        match = re.fullmatch(r"\((company_name|website_domain|industry)\.ilike\.\*(.*?)\*,(company_name|website_domain|industry)\.ilike\.\*(.*?)\*,(company_name|website_domain|industry)\.ilike\.\*(.*?)\*\)", query["or"])
        if not match:
            raise CRMError("本地数据库搜索格式错误。", 400)
        pieces = []
        for field, term in zip(match.groups()[::2], match.groups()[1::2]):
            if field not in columns:
                raise CRMError("本地数据库搜索字段无效。", 400)
            pieces.append(f'lower("{field}") LIKE lower(?)')
            values.append(f"%{term}%")
        clauses.append("(" + " OR ".join(pieces) + ")")
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), values


def _local_db(method: str, resource: str, query: dict[str, str], body: Any, resolution: str) -> Any:
    if resource not in _LOCAL_COLUMNS:
        raise CRMError("本地数据库资源不支持。", 400)
    method, columns = method.upper(), _LOCAL_COLUMNS[resource]
    where, values = _local_where(query, resource)
    with _connect_local() as db:
        if method == "GET":
            selected = query.get("select", "*")
            fields = list(columns) if selected == "*" else [x.strip() for x in selected.split(",")]
            if not fields or any(field not in columns for field in fields):
                raise CRMError("本地数据库返回字段无效。", 400)
            sql = f'SELECT {",".join(chr(34) + field + chr(34) for field in fields)} FROM "{resource}"{where}'
            order = query.get("order", "")
            if order:
                order_field, _, direction = order.partition(".")
                if order_field not in columns or direction.lower() not in {"asc", "desc"}:
                    raise CRMError("本地数据库排序无效。", 400)
                sql += f' ORDER BY "{order_field}" {direction.upper()}'
            limit = int(query.get("limit", "500"))
            sql += " LIMIT ?"
            return [dict(row) for row in db.execute(sql, [*values, max(1, min(limit, 10000))]).fetchall()]

        rows = body if isinstance(body, list) else [body or {}]
        output = []
        if method == "POST":
            for item in rows:
                item = dict(item)
                now = datetime.now(timezone.utc).isoformat()
                item.setdefault("id", str(uuid.uuid4()))
                if resource in {"profiles", "tasks"}:
                    item.setdefault("created_at", now)
                item.setdefault("updated_at", now)
                if resource == "tasks":
                    item.setdefault("status", "draft")
                    item.setdefault("progress_count", 0)
                if resource == "leads":
                    item.setdefault("collected_at", now)
                if not item or any(k not in columns for k in item):
                    raise CRMError("本地数据库写入字段无效。", 400)
                names = list(item)
                conflict = query.get("on_conflict", "")
                if resolution == "merge-duplicates" and conflict == "website_domain" and resource == "leads":
                    assignments = []
                    for key in names:
                        if key in {"id", "website_domain"}:
                            continue
                        if key in {"business_email", "phone", "summary", "source_url", "industry", "collected_at", "task_id"}:
                            assignments.append(
                                f'"{key}" = CASE WHEN excluded."{key}" <> \'\' THEN excluded."{key}" ELSE "leads"."{key}" END'
                            )
                        else:
                            assignments.append(f'"{key}" = excluded."{key}"')
                    db.execute(
                        f'INSERT INTO "leads" ({",".join(chr(34) + key + chr(34) for key in names)}) '
                        f'VALUES ({",".join("?" for _ in names)}) '
                        f'ON CONFLICT("website_domain") DO UPDATE SET {",".join(assignments)}',
                        [item[k] for k in names],
                    )
                    row = db.execute('SELECT * FROM "leads" WHERE "website_domain" = ?', (item["website_domain"],)).fetchone()
                    if row:
                        output.append(dict(row))
                else:
                    ignore = bool(resolution and conflict == "website_domain" and resource == "leads")
                    verb = "INSERT OR IGNORE" if ignore else "INSERT"
                    db.execute(f'{verb} INTO "{resource}" ({",".join(chr(34) + key + chr(34) for key in names)}) VALUES ({",".join("?" for _ in names)})',
                               [item[k] for k in names])
                    if db.execute("SELECT changes()").fetchone()[0]:
                        output.append(dict(item))
            return output

        if method == "PATCH":
            item = dict(body or {})
            if not item or any(k not in columns for k in item):
                raise CRMError("本地数据库更新字段无效。", 400)
            item["updated_at"] = datetime.now(timezone.utc).isoformat()
            set_sql = ",".join(f'"{key}" = ?' for key in item)
            selected = query.get("select", "*")
            fields = list(columns) if selected == "*" else [x.strip() for x in selected.split(",")]
            if any(field not in columns for field in fields):
                raise CRMError("本地数据库返回字段无效。", 400)
            returning = ",".join(chr(34) + field + chr(34) for field in fields)
            return [dict(row) for row in db.execute(
                f'UPDATE "{resource}" SET {set_sql}{where} RETURNING {returning}',
                [*item.values(), *values],
            ).fetchall()]

        if method == "DELETE":
            db.execute(f'DELETE FROM "{resource}"{where}', values)
            return None
    raise CRMError("本地数据库操作不支持。", 400)


def list_leads(search: str = "", status: str = "", result: str = "", limit: int = 300) -> list[dict[str, Any]]:
    query = {"select": "*", "order": "collected_at.desc", "limit": str(max(1, min(limit, 500)))}
    if search:
        safe = search.replace("%", "").replace(",", " ")[:100]
        query["or"] = f"(company_name.ilike.*{safe}*,website_domain.ilike.*{safe}*,industry.ilike.*{safe}*)"
    if status in {"待联系", "已联系"}:
        query["status"] = f"eq.{status}"
    if result in {"有效", "无效"}:
        query["result"] = f"eq.{result}"
    return _db("GET", "leads", query=query) or []


def create_lead(data: dict[str, Any], user_id: str) -> dict[str, Any]:
    company = str(data.get("company_name", "")).strip()[:180]
    website = str(data.get("website", "")).strip()[:500]
    domain = normalized_domain(website)
    if not company or not domain:
        raise CRMError("企业名和有效官网为必填项。")
    body = {
        "company_name": company, "website": website, "website_domain": domain,
        "business_email": str(data.get("business_email", "")).strip()[:254],
        "phone": str(data.get("phone", "")).strip()[:80],
        "summary": str(data.get("summary", "")).strip()[:4000],
        "source_url": str(data.get("source_url", website)).strip()[:1000],
        "industry": str(data.get("industry", "")).strip()[:180],
        "status": data.get("status", "待联系"), "result": data.get("result"),
        "reason": data.get("reason"), "updated_by": user_id,
    }
    validate_lead_disposition(body)
    rows = _db("POST", "leads", body=body, prefer_return=True)
    return (rows or [body])[0]


def update_lead(lead_id: str, data: dict[str, Any], user_id: str) -> dict[str, Any]:
    allowed = {"company_name", "website", "business_email", "phone", "summary", "source_url", "industry", "status", "result", "reason"}
    body = {key: value for key, value in data.items() if key in allowed}
    if not body:
        raise CRMError("没有可更新的字段。")
    if "website" in body:
        body["website_domain"] = normalized_domain(str(body["website"]))
        if not body["website_domain"]:
            raise CRMError("官网必须是有效的 http/https 地址。")
    validate_lead_disposition(body)
    body["updated_by"] = user_id
    rows = _db("PATCH", "leads", query={"id": f"eq.{lead_id}", "select": "*"}, body=body, prefer_return=True)
    if not rows:
        raise CRMError("线索不存在。", 404)
    return rows[0]


def delete_lead(lead_id: str) -> None:
    _db("DELETE", "leads", query={"id": f"eq.{lead_id}"})


def validate_lead_disposition(data: dict[str, Any]) -> None:
    if data.get("status") not in {None, "待联系", "已联系"}:
        raise CRMError("状态只能是待联系或已联系。")
    if data.get("result") not in {None, "", "有效", "无效"}:
        raise CRMError("结果只能是有效或无效。")
    if data.get("reason") not in {None, "", "空号", "无人接听", "号码错误", "没意向", "进一步跟进"}:
        raise CRMError("原因不在允许范围内。")
    if data.get("result") == "有效" and data.get("reason"):
        raise CRMError("有效线索不需要填写无效原因。")
    if data.get("result") == "无效" and not data.get("reason"):
        raise CRMError("无效线索请填写原因。")


def normalized_domain(website: str) -> str:
    parsed = urllib.parse.urlsplit(website if "://" in website else "https://" + website)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if any(char.isspace() for char in host):
        return ""
    return host


def get_task(task_id: str) -> dict[str, Any]:
    rows = _db("GET", "tasks", query={"id": f"eq.{task_id}", "select": "*", "limit": "1"})
    if not rows:
        raise CRMError("采集任务不存在。", 404)
    return rows[0]


def list_tasks() -> list[dict[str, Any]]:
    return _db("GET", "tasks", query={"select": "*", "order": "created_at.desc", "limit": "200"}) or []


def _present_task_run(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    raw_queries = result.get("search_queries", "[]")
    if isinstance(raw_queries, str):
        try:
            parsed = json.loads(raw_queries)
        except (TypeError, ValueError):
            parsed = []
        result["search_queries"] = parsed if isinstance(parsed, list) else []
    return result


def list_task_runs(task_id: str) -> list[dict[str, Any]]:
    get_task(task_id)
    rows = _db("GET", "task_runs", query={
        "task_id": f"eq.{task_id}", "select": "*", "order": "created_at.desc", "limit": "100",
    }) or []
    return [_present_task_run(row) for row in rows]


def _create_task_run(task: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    rows = _db("POST", "task_runs", body={
        "id": str(uuid.uuid4()), "task_id": task["id"], "keyword": task["keyword"],
        "target_count": int(task["target_count"]), "status": "queued", "search_queries": "[]",
        "search_results": 0, "pages_fetched": 0, "qualified_count": 0, "inserted_count": 0,
        "model": "", "created_at": now, "updated_at": now,
    }, prefer_return=True)
    if not rows:
        raise CRMError("无法创建任务运行记录。", 500)
    return _present_task_run(rows[0])


def _update_task_run(run_id: str, **fields: Any) -> dict[str, Any] | None:
    if "search_queries" in fields and not isinstance(fields["search_queries"], str):
        fields["search_queries"] = json.dumps(fields["search_queries"], ensure_ascii=False)
    rows = _db("PATCH", "task_runs", query={"id": f"eq.{run_id}", "select": "*"}, body=fields,
                prefer_return=True)
    return _present_task_run(rows[0]) if rows else None


def list_staff() -> list[dict[str, Any]]:
    rows = _db("GET", "profiles", query={
        "select": "user_id,username,role,active,created_at", "role": "eq.employee",
        "order": "created_at.desc", "limit": "500",
    }) or []
    return [{"id": row["user_id"], "username": row["username"], "role": row["role"],
             "active": bool(row.get("active", True)), "created_at": row.get("created_at")} for row in rows]


def create_task(data: dict[str, Any], user_id: str) -> dict[str, Any]:
    keyword = str(data.get("keyword", "")).strip()[:100]
    if not keyword:
        raise CRMError("请填写采集关键词。")
    try:
        target = int(data.get("target_count", 10))
    except (TypeError, ValueError) as exc:
        raise CRMError("目标数量必须是 1 到 100 的整数。") from exc
    if target < 1 or target > 100:
        raise CRMError("目标数量必须是 1 到 100。")
    return _db("POST", "tasks", body={
        "name": str(data.get("name") or keyword)[:160], "keyword": keyword,
        "target_count": target, "created_by": user_id,
    }, prefer_return=True)[0]


def update_task(task_id: str, data: dict[str, Any]) -> dict[str, Any]:
    current = get_task(task_id)
    if current["status"] in {"queued", "running"}:
        raise CRMError("任务运行中不能编辑。")
    body: dict[str, Any] = {}
    for key, limit in (("name", 160), ("keyword", 100)):
        if key in data:
            body[key] = str(data[key]).strip()[:limit]
    if "target_count" in data:
        try:
            body["target_count"] = int(data["target_count"])
        except (ValueError, TypeError) as exc:
            raise CRMError("目标数量必须是 1 到 100 的整数。") from exc
        if not 1 <= body["target_count"] <= 100:
            raise CRMError("目标数量必须是 1 到 100。")
    if not body:
        raise CRMError("没有可更新的字段。")
    rows = _db("PATCH", "tasks", query={"id": f"eq.{task_id}", "select": "*"}, body=body, prefer_return=True)
    return rows[0]


def delete_task(task_id: str) -> None:
    current = get_task(task_id)
    if current["status"] in {"queued", "running"}:
        raise CRMError("请先取消运行中的任务。")
    _db("DELETE", "tasks", query={"id": f"eq.{task_id}"})


def recover_interrupted_tasks() -> None:
    _db("PATCH", "tasks", query={"status": "eq.running"}, body={
        "status": "queued", "error_message": "服务重启，任务已重新排队。", "finished_at": None,
    })
    interrupted = _db("GET", "task_runs", query={
        "status": "eq.running", "select": "id", "limit": "500",
    }) or []
    for run in interrupted:
        _update_task_run(run["id"], status="queued", started_at=None,
                         error_message="服务重启，运行记录已重新排队。")


def start_task(task_id: str) -> dict[str, Any]:
    current = get_task(task_id)
    if current["status"] in {"queued", "running"}:
        return current
    _create_task_run(current)
    rows = _db("PATCH", "tasks", query={"id": f"eq.{task_id}", "select": "*"}, body={
        "status": "queued", "progress_count": 0, "error_message": None,
        "started_at": None, "finished_at": None,
    }, prefer_return=True)
    return rows[0]


def cancel_task(task_id: str) -> dict[str, Any]:
    current = get_task(task_id)
    if current["status"] not in {"queued", "running"}:
        return current
    rows = _db("PATCH", "tasks", query={"id": f"eq.{task_id}", "select": "*"}, body={
        "status": "cancelled", "finished_at": datetime.now(timezone.utc).isoformat(),
    }, prefer_return=True)
    for run in list_task_runs(task_id):
        if run["status"] in {"queued", "running"}:
            _update_task_run(run["id"], status="cancelled", finished_at=datetime.now(timezone.utc).isoformat(),
                             error_message="任务被手动取消。")
    return rows[0]


def create_staff(username: str, password: str) -> dict[str, Any]:
    username, password = _normalize_username(username), password.strip()
    if not username or any(char.isspace() for char in username) or len(password) < 6:
        raise CRMError("请提供有效账号和至少 6 位初始密码。")
    if _database_mode() == "local":
        user_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        try:
            with _connect_local() as db:
                profile_columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)").fetchall()}
                profile = {
                    "user_id": user_id, "username": username, "role": "employee",
                    "password_hash": _password_hash(password), "active": 1,
                    "created_at": now, "updated_at": now,
                }
                if "email" in profile_columns:
                    profile["email"] = f"{user_id}@legacy.invalid"
                db.execute(
                    f"INSERT INTO profiles({','.join(profile)}) VALUES({','.join('?' for _ in profile)})",
                    list(profile.values()),
                )
        except sqlite3.IntegrityError as exc:
            raise CRMError("该账号已存在。", 409) from exc
        return {"id": user_id, "username": username, "role": "employee"}
    user_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    try:
        rows = _db("POST", "profiles", body={
            "user_id": user_id, "username": username, "role": "employee",
            "password_hash": _password_hash(password), "active": True,
            "created_at": now, "updated_at": now,
        }, prefer_return=True)
    except CRMError as exc:
        if exc.status in {409, 422}:
            raise CRMError("该账号已存在。", 409) from exc
        raise
    return {"id": (rows[0].get("user_id") if rows else user_id), "username": username,
            "role": "employee", "active": True}


def _get_staff_profile(user_id: str) -> dict[str, Any]:
    rows = _db("GET", "profiles", query={
        "select": "user_id,username,role,active", "user_id": f"eq.{user_id}", "limit": "1",
    }) or []
    if not rows:
        raise CRMError("员工账号不存在。", 404)
    if rows[0].get("role") != "employee":
        raise CRMError("不能操作管理员账号。", 403)
    return rows[0]


def update_staff(user_id: str, *, active: bool | None = None, password: str | None = None) -> dict[str, Any]:
    profile = _get_staff_profile(user_id)
    body: dict[str, Any] = {}
    if active is not None:
        body["active"] = bool(active)
    if password is not None:
        password = password.strip()
        if len(password) < 6:
            raise CRMError("密码至少 6 位。")
        body["password_hash"] = _password_hash(password)
    if not body:
        raise CRMError("没有可更新的字段。")
    body["updated_at"] = datetime.now(timezone.utc).isoformat()
    _db("PATCH", "profiles", query={"user_id": f"eq.{user_id}"}, body=body)
    if active is False or password is not None:
        _delete_sessions_for_user(user_id)
    return {**profile, **({"active": bool(active)} if active is not None else {}),
            "password_changed": password is not None}


def delete_staff(user_id: str) -> None:
    _get_staff_profile(user_id)
    _db("PATCH", "tasks", query={"created_by": f"eq.{user_id}"}, body={"created_by": None})
    _db("PATCH", "leads", query={"updated_by": f"eq.{user_id}"}, body={"updated_by": None})
    _delete_sessions_for_user(user_id)
    _db("DELETE", "profiles", query={"user_id": f"eq.{user_id}"})


def dashboard_stats() -> dict[str, Any]:
    leads = _db("GET", "leads", query={"select": "status,result,reason", "limit": "10000"}) or []
    count = lambda pred: sum(1 for row in leads if pred(row))
    reasons = {reason: count(lambda row, reason=reason: row.get("reason") == reason)
               for reason in ("空号", "无人接听", "号码错误", "没意向", "进一步跟进")}
    return {
        "total": len(leads), "pending": count(lambda r: r.get("status") == "待联系"),
        "contacted": count(lambda r: r.get("status") == "已联系"),
        "valid": count(lambda r: r.get("result") == "有效"),
        "invalid": count(lambda r: r.get("result") == "无效"), "reasons": reasons,
    }


class TaskWorker:
    def __init__(self, poll_seconds: float = 4) -> None:
        self.poll_seconds = poll_seconds
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self._active_task: str | None = None

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="waimao-task-worker", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                queued = _db("GET", "tasks", query={"select": "*", "status": "eq.queued", "order": "created_at.asc", "limit": "1"}) or []
                if queued:
                    self._execute(queued[0])
                else:
                    self.stop_event.wait(self.poll_seconds)
            except Exception as exc:
                print(f"CRM worker 暂时不可用：{str(exc)[:300]}")
                self.stop_event.wait(self.poll_seconds)

    def _execute(self, task: dict[str, Any]) -> None:
        task_id = task["id"]
        runs = _db("GET", "task_runs", query={
            "task_id": f"eq.{task_id}", "status": "eq.queued", "select": "*",
            "order": "created_at.desc", "limit": "1",
        }) or []
        run = _present_task_run(runs[0]) if runs else _create_task_run(task)
        run_id = run["id"]
        claimed = _db("PATCH", "tasks", query={"id": f"eq.{task_id}", "status": "eq.queued", "select": "id"}, body={
            "status": "running", "started_at": datetime.now(timezone.utc).isoformat(), "error_message": None,
        }, prefer_return=True)
        if not claimed:
            return
        run_started_at = datetime.now(timezone.utc).isoformat()
        try:
            _update_task_run(run_id, status="running", started_at=run_started_at, finished_at=None,
                             error_message=None)
        except Exception as exc:
            error_message = str(exc)[:1000]
            try:
                self._finish(task_id, "failed", error_message=error_message)
                _update_task_run(run_id, status="failed", finished_at=datetime.now(timezone.utc).isoformat(),
                                 error_message=error_message)
            except Exception as finalize_exc:
                print(f"CRM task run {run_id} could not record startup failure: {str(finalize_exc)[:300]}")
            raise
        self._active_task = task_id
        inserted_total = 0
        counted_domains: set[str] = set()
        result_note: str | None = None
        queries: list[str] = []
        model = ""
        stats = {"search_results": 0, "pages_fetched": 0, "qualified": 0}
        try:
            run_task = {**task, "keyword": run["keyword"], "target_count": run["target_count"]}
            collector_mode = os.getenv("LOCAL_AGENT_MODE", "mock" if _database_mode() == "local" else "live").strip().lower()
            if collector_mode == "mock":
                leads, model = self._mock_leads(run_task), "LOCAL_MOCK_FIXTURE"
                stats = {"search_results": len(leads), "pages_fetched": len(leads), "qualified": len(leads)}
            else:
                leads, queries, model, stats = run_ai_lead_agent_detailed(
                    run_task["keyword"], "", run_task["target_count"]
                )
            _update_task_run(run_id, search_queries=queries, model=model,
                             search_results=stats["search_results"], pages_fetched=stats["pages_fetched"],
                             qualified_count=stats["qualified"])
            print(
                f"CRM task run {run_id} started: task={task_id} keyword={run_task['keyword']!r} "
                f"target={run_task['target_count']} model={model} queries={json.dumps(queries, ensure_ascii=False)}"
            )
            if not leads and collector_mode != "mock":
                result_note = (
                    f"未找到可入库线索：搜索结果 {stats['search_results']} 条，"
                    f"成功读取网页 {stats['pages_fetched']} 个，符合行业及出口证据要求 {stats['qualified']} 条。"
                )
                if not stats["search_results"]:
                    result_note += " 请检查搜索 API 返回及关键词。"
                elif not stats["pages_fetched"]:
                    result_note += " 搜索结果网页无法读取或被站点策略阻止，可尝试更具体关键词。"
                else:
                    result_note += " 可扩大关键词范围或调整为具体产品词后重试。"
            for offset in range(0, len(leads), 20):
                if self._cancelled(task_id):
                    return
                batch = leads[offset:offset + 20]
                payload = []
                for lead in batch:
                    website = lead.website
                    domain = normalized_domain(website)
                    if not domain:
                        continue
                    payload.append({
                        "task_id": task_id, "company_name": lead.company, "website": website,
                        "website_domain": domain, "business_email": lead.public_business_email,
                        "phone": lead.public_business_phone, "summary": lead.evidence or lead.score_reason,
                        "source_url": lead.source_url, "industry": lead.industry,
                        "collected_at": lead.collected_at,
                    })
                if payload:
                    existing_by_domain: dict[str, dict[str, Any]] = {}
                    for item in payload:
                        domain = item["website_domain"]
                        if domain in existing_by_domain:
                            continue
                        existing = _db("GET", "leads", query={
                            "website_domain": f"eq.{domain}", "select": "id,website_domain,business_email,phone",
                            "limit": "1",
                        }) or []
                        if existing:
                            existing_by_domain[domain] = existing[0]

                    new_domains = {
                        item["website_domain"]
                        for item in payload
                        if item["website_domain"] not in existing_by_domain
                        and item["website_domain"] not in counted_domains
                    }
                    for item in payload:
                        existing = existing_by_domain.get(item["website_domain"])
                        if not existing:
                            continue
                        # Upsert must not erase a contact already collected by an earlier run.
                        item["id"] = existing["id"]
                        if not item["business_email"]:
                            item["business_email"] = existing.get("business_email", "")
                        if not item["phone"]:
                            item["phone"] = existing.get("phone", "")
                    _db("POST", "leads", query={"on_conflict": "website_domain"}, body=payload,
                        resolution="merge-duplicates")
                    counted_domains.update(item["website_domain"] for item in payload)
                    inserted_total += len(new_domains)
                _update_task_run(run_id, inserted_count=inserted_total)
                _db("PATCH", "tasks", query={"id": f"eq.{task_id}", "status": "eq.running"}, body={
                    "progress_count": inserted_total,
                })
            completed = self._cancelled(task_id)
            if not completed:
                self._finish(task_id, "completed", error_message=result_note)
                _update_task_run(run_id, status="completed", inserted_count=inserted_total,
                                 finished_at=datetime.now(timezone.utc).isoformat(), error_message=result_note)
            else:
                _update_task_run(run_id, status="cancelled", inserted_count=inserted_total,
                                 finished_at=datetime.now(timezone.utc).isoformat(),
                                 error_message="任务被手动取消。")
            print(
                f"CRM task run {run_id} {'cancelled' if completed else 'completed'}: "
                f"search_results={stats['search_results']} pages_fetched={stats['pages_fetched']} "
                f"qualified={stats['qualified']} inserted={inserted_total} "
                f"keyword={run_task['keyword']!r} queries={len(queries)} model={model}"
            )
        except Exception as exc:
            error_message = str(exc)[:1000]
            self._finish(task_id, "failed", error_message=error_message)
            _update_task_run(run_id, status="failed", model=model,
                             search_queries=queries, search_results=stats["search_results"],
                             pages_fetched=stats["pages_fetched"], qualified_count=stats["qualified"],
                             inserted_count=inserted_total, finished_at=datetime.now(timezone.utc).isoformat(),
                             error_message=error_message)
            print(f"CRM task run {run_id} failed: keyword={run['keyword']!r} error={error_message[:300]}")
        finally:
            self._active_task = None

    @staticmethod
    def _mock_leads(task: dict[str, Any]) -> list[Any]:
        from lead_agent import Lead

        slug = re.sub(r"[^a-z0-9]+", "-", task["id"].replace("-", "")[:12].lower()).strip("-")
        industry = task["keyword"]
        now = datetime.now(timezone.utc).isoformat()
        leads = []
        for index in range(1, int(task["target_count"]) + 1):
            host = f"{slug}-{index}.example"
            leads.append(Lead(
                company=f"本地模拟企业 {index:02d}", website=f"https://{host}",
                location="", industry=industry,
                public_business_email=f"sales@{host}", public_business_phone=f"+1000000{index:04d}",
                score=0, score_reason="本地 mock 数据，仅用于流程验证，不是公网企业信息",
                evidence=f"本地模拟数据：关键词 {industry}。",
                source_url=f"https://{host}/about", contact_source_url=f"https://{host}/contact",
                collected_at=now,
            ))
        return leads

    def _cancelled(self, task_id: str) -> bool:
        rows = _db("GET", "tasks", query={"id": f"eq.{task_id}", "select": "status", "limit": "1"}) or []
        return not rows or rows[0].get("status") == "cancelled"

    @staticmethod
    def _finish(task_id: str, status: str, **fields: Any) -> None:
        body = {"status": status, "finished_at": datetime.now(timezone.utc).isoformat(), **fields}
        _db("PATCH", "tasks", query={"id": f"eq.{task_id}", "status": "eq.running"}, body=body)


worker = TaskWorker()
