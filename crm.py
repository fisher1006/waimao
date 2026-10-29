"""线索采集 CRM 的业务层：账号、线索、任务、查询前沿与后台采集 Worker。"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import db
from lead_agent import (
    Lead,
    ai_plan_queries,
    collect_for_queries,
    normalize_domain,
    normalize_phone,
    plan_queries,
    validate_phone,
)

CONTACT_RESULTS = ("未接通", "号码无效", "无需求", "有需求", "待跟进", "已成交")
CONTACT_STATUSES = ("待联系", "已联系")
TASK_STATUSES = ("draft", "queued", "running", "completed", "failed", "cancelled")


class CRMError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _today_start_utc() -> str:
    start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).isoformat()


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any) -> bool:
    return value is True or str(value).strip().lower() in {"1", "true", "on", "yes"}


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    value = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{value.hex()}"


def _password_matches(password: str, encoded: str) -> bool:
    try:
        salt, expected = encoded.split(":", 1)
        actual = _password_hash(password, bytes.fromhex(salt)).split(":", 1)[1]
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


_initialized_for: str | None = None
_init_lock = threading.Lock()


def init_database() -> None:
    """建表并确保管理员存在；同一个数据库只执行一次。"""
    global _initialized_for
    key = db.database_url() or str(db.sqlite_path())
    with _init_lock:
        if _initialized_for == key:
            return
        db.ensure_schema()
        with db.connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM waimao.profiles").fetchone()["n"]
            if count == 0:
                username = os.getenv("ADMIN_USERNAME", "admin").strip().lower()
                password = os.getenv("ADMIN_PASSWORD", "ChangeMe123!")
                now = _now()
                conn.execute(
                    "INSERT INTO waimao.profiles(user_id,username,role,password_hash,active,created_at,updated_at) "
                    "VALUES(?,?,'admin',?,1,?,?)",
                    (str(uuid.uuid4()), username, _password_hash(password), now, now),
                )
        _initialized_for = key


def _create_session(user_id: str) -> dict[str, Any]:
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    expires = int(time.time()) + 3600
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO waimao.sessions(access_token,refresh_token,user_id,expires_at) VALUES(?,?,?,?)",
            (access, refresh, user_id, expires),
        )
    return {"access_token": access, "refresh_token": refresh, "expires_at": expires, "expires_in": 3600}


def login(username: str, password: str) -> dict[str, Any]:
    init_database()
    with db.connect() as conn:
        user = conn.execute(
            "SELECT * FROM waimao.profiles WHERE username=? AND active=1",
            (username.strip().lower(),),
        ).fetchone()
    if not user or not _password_matches(password, user["password_hash"]):
        raise CRMError("账号或密码错误。", 401)
    return _create_session(user["user_id"])


def get_user(access_token: str) -> dict[str, Any]:
    init_database()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT p.user_id AS id,p.username,p.role AS crm_role,s.expires_at "
            "FROM waimao.sessions s JOIN waimao.profiles p ON p.user_id=s.user_id "
            "WHERE s.access_token=? AND p.active=1",
            (access_token,),
        ).fetchone()
        if not row or int(row["expires_at"]) <= int(time.time()):
            if row:
                conn.execute("DELETE FROM waimao.sessions WHERE access_token=?", (access_token,))
            raise CRMError("登录已过期，请重新登录。", 401)
    return row


def refresh_session(refresh_token: str) -> dict[str, Any]:
    init_database()
    with db.connect() as conn:
        session = conn.execute(
            "SELECT user_id FROM waimao.sessions WHERE refresh_token=?", (refresh_token,)
        ).fetchone()
        if not session:
            raise CRMError("登录已过期，请重新登录。", 401)
        conn.execute("DELETE FROM waimao.sessions WHERE refresh_token=?", (refresh_token,))
    return _create_session(session["user_id"])


def revoke_session(access_token: str = "", refresh_token: str = "") -> None:
    init_database()
    with db.connect() as conn:
        if access_token:
            conn.execute("DELETE FROM waimao.sessions WHERE access_token=?", (access_token,))
        if refresh_token:
            conn.execute("DELETE FROM waimao.sessions WHERE refresh_token=?", (refresh_token,))


# ---------------------------------------------------------------- leads

def _lead_where(search: str = "", contact_status: str = "", contact_result: str = "",
                channel: str = "", qualification: str = "") -> tuple[str, list[Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    if search:
        like = f"%{search.strip()}%"
        clauses.append("(LOWER(company_name) LIKE LOWER(?) OR phone_normalized LIKE ? "
                       "OR LOWER(website_domain) LIKE LOWER(?) OR LOWER(industry) LIKE LOWER(?))")
        values.extend([like, like, like, like])
    if contact_status:
        clauses.append("contact_status=?")
        values.append(contact_status)
    if contact_result:
        clauses.append("(contact_result=? OR contact_result_custom=?)")
        values.extend([contact_result, contact_result])
    if channel:
        clauses.append("discovery_channel=?")
        values.append(channel)
    if qualification:
        clauses.append("qualification_status=?")
        values.append(qualification)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", values


def list_leads_page(search: str = "", contact_status: str = "", contact_result: str = "",
                    channel: str = "", qualification: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
    init_database()
    page = max(1, page)
    page_size = min(max(1, page_size), 200)
    where, values = _lead_where(search, contact_status, contact_result, channel, qualification)
    with db.connect() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM waimao.leads{where}", values).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM waimao.leads{where} ORDER BY collected_at DESC LIMIT ? OFFSET ?",
            [*values, page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "items": rows, "page": page, "page_size": page_size, "total": total,
        "total_pages": max(1, (total + page_size - 1) // page_size),
    }


def list_all_leads(search: str = "", contact_status: str = "", contact_result: str = "",
                   channel: str = "", qualification: str = "") -> list[dict[str, Any]]:
    init_database()
    where, values = _lead_where(search, contact_status, contact_result, channel, qualification)
    with db.connect() as conn:
        return conn.execute(
            f"SELECT * FROM waimao.leads{where} ORDER BY collected_at DESC", values
        ).fetchall()


def _lead_payload(data: dict[str, Any], task_id: str | None = None, user_id: str = "") -> dict[str, Any]:
    company = str(data.get("company_name", "")).strip()
    phone = str(data.get("phone_raw", data.get("phone", ""))).strip()
    normalized = normalize_phone(phone)
    if not company:
        raise CRMError("企业名称不能为空。")
    if validate_phone(normalized) != "格式通过":
        raise CRMError("请填写格式有效的联系电话。")
    now = _now()
    website = str(data.get("website", "")).strip()
    return {
        "id": str(uuid.uuid4()),
        "task_id": task_id or data.get("task_id") or None,
        "company_name": company,
        "phone_raw": phone,
        "phone_normalized": normalized,
        "phone_validation_status": "格式通过",
        "website": website,
        "website_domain": normalize_domain(website) if website else "",
        "business_email": str(data.get("business_email", "")).strip(),
        "contact_name": str(data.get("contact_name", "")).strip(),
        "location": str(data.get("location", "")).strip(),
        "industry": str(data.get("industry", "")).strip(),
        "discovery_channel": str(data.get("discovery_channel", "")).strip(),
        "discovery_source_url": str(data.get("discovery_source_url", "")).strip(),
        "contact_source_url": str(data.get("contact_source_url", "")).strip(),
        "business_evidence": str(data.get("business_evidence", ""))[:4000],
        "qualification_status": str(data.get("qualification_status", "通过")),
        "qualification_reason": str(data.get("qualification_reason", ""))[:500],
        "source_query": str(data.get("source_query", ""))[:200],
        "contact_status": str(data.get("contact_status", "待联系")),
        "contact_result": data.get("contact_result") or None,
        "contact_result_custom": str(data.get("contact_result_custom", "")).strip()[:100],
        "contact_note": str(data.get("contact_note", ""))[:2000],
        "collected_at": str(data.get("collected_at") or now),
        "updated_at": now,
        "updated_by": user_id,
    }


def _find_duplicate(conn: Any, payload: dict[str, Any], exclude_id: str = "") -> dict[str, Any] | None:
    clause = "phone_normalized=?"
    values: list[Any] = [payload["phone_normalized"]]
    if payload.get("website_domain"):
        clause += " OR website_domain=?"
        values.append(payload["website_domain"])
    if exclude_id:
        clause = f"({clause}) AND id<>?"
        values.append(exclude_id)
    return conn.execute(f"SELECT id FROM waimao.leads WHERE {clause} LIMIT 1", values).fetchone()


def create_lead(data: dict[str, Any], user_id: str = "", task_id: str | None = None) -> dict[str, Any] | None:
    init_database()
    payload = _lead_payload(data, task_id, user_id)
    with db.connect() as conn:
        if _find_duplicate(conn, payload):
            return None
        columns = ",".join(payload)
        marks = ",".join("?" for _ in payload)
        conn.execute(f"INSERT INTO waimao.leads({columns}) VALUES({marks})", list(payload.values()))
        return conn.execute("SELECT * FROM waimao.leads WHERE id=?", (payload["id"],)).fetchone()


def update_lead(lead_id: str, data: dict[str, Any], user_id: str = "") -> dict[str, Any]:
    init_database()
    aliases = {"phone": "phone_raw", "status": "contact_status", "result": "contact_result", "reason": "contact_note"}
    allowed = {
        "company_name", "phone_raw", "website", "business_email", "contact_name", "location", "industry",
        "discovery_channel", "discovery_source_url", "contact_source_url", "business_evidence",
        "qualification_status", "qualification_reason", "contact_status", "contact_result",
        "contact_result_custom", "contact_note",
    }
    patch: dict[str, Any] = {}
    for key, value in data.items():
        key = aliases.get(key, key)
        if key in allowed:
            patch[key] = value
    if not patch:
        return get_lead(lead_id)
    if "company_name" in patch:
        patch["company_name"] = str(patch["company_name"] or "").strip()
        if not patch["company_name"]:
            raise CRMError("企业名称不能为空。")
    if "phone_raw" in patch:
        patch["phone_raw"] = str(patch["phone_raw"] or "").strip()
        patch["phone_normalized"] = normalize_phone(patch["phone_raw"])
        if validate_phone(patch["phone_normalized"]) != "格式通过":
            raise CRMError("请填写格式有效的联系电话。")
    for key in {"business_email", "contact_name", "location", "industry", "discovery_channel",
                "discovery_source_url", "contact_source_url", "qualification_status",
                "qualification_reason", "contact_status"}:
        if key in patch:
            patch[key] = str(patch[key] or "").strip()
    if patch.get("contact_status") and patch["contact_status"] not in CONTACT_STATUSES:
        raise CRMError("联系状态无效。")
    if patch.get("contact_result") and patch["contact_result"] not in CONTACT_RESULTS:
        patch["contact_result_custom"] = str(patch.pop("contact_result"))[:100]
    if patch.get("contact_result") in CONTACT_RESULTS:
        patch["contact_result_custom"] = ""
    if "contact_result_custom" in patch:
        patch["contact_result_custom"] = str(patch["contact_result_custom"] or "")[:100]
    if "contact_note" in patch:
        patch["contact_note"] = str(patch["contact_note"] or "")[:2000]
    if "website" in patch:
        patch["website"] = str(patch["website"] or "").strip()
        patch["website_domain"] = normalize_domain(patch["website"]) if patch["website"] else ""
    patch["updated_at"] = _now()
    patch["updated_by"] = user_id
    with db.connect() as conn:
        current = conn.execute("SELECT * FROM waimao.leads WHERE id=?", (lead_id,)).fetchone()
        if not current:
            raise CRMError("线索不存在。", 404)
        if {"phone_normalized", "website_domain"} & patch.keys():
            candidate = dict(current)
            candidate.update(patch)
            if _find_duplicate(conn, candidate, lead_id):
                raise CRMError("更新后的企业或电话与已有线索重复。")
        conn.execute(
            f"UPDATE waimao.leads SET {','.join(k + '=?' for k in patch)} WHERE id=?",
            [*patch.values(), lead_id],
        )
        return conn.execute("SELECT * FROM waimao.leads WHERE id=?", (lead_id,)).fetchone()


def get_lead(lead_id: str) -> dict[str, Any]:
    init_database()
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM waimao.leads WHERE id=?", (lead_id,)).fetchone()
    if not row:
        raise CRMError("线索不存在。", 404)
    return row


def delete_lead(lead_id: str) -> None:
    init_database()
    with db.connect() as conn:
        result = conn.execute("DELETE FROM waimao.leads WHERE id=?", (lead_id,))
        if result.rowcount == 0:
            raise CRMError("线索不存在。", 404)


def _feedback_value(row: dict[str, Any], *names: str) -> str:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def import_feedback(rows: list[dict[str, Any]], user_id: str = "") -> dict[str, int]:
    counts = {"updated": 0, "unmatched": 0, "invalid": 0}
    init_database()
    with db.connect() as conn:
        for row in rows:
            phone = normalize_phone(_feedback_value(row, "联系电话", "电话", "phone_raw", "phone"))
            lead_id = _feedback_value(row, "线索 ID", "线索ID", "线索编号", "id")
            company = _feedback_value(row, "企业名称", "company_name")
            found = None
            if lead_id:
                found = conn.execute("SELECT id FROM waimao.leads WHERE id=?", (lead_id,)).fetchone()
            else:
                matches = conn.execute(
                    "SELECT id FROM waimao.leads WHERE phone_normalized=?", (phone,)
                ).fetchall() if phone else []
                if not matches and company:
                    matches = conn.execute(
                        "SELECT id FROM waimao.leads WHERE company_name=?", (company,)
                    ).fetchall()
                if len(matches) == 1:
                    found = matches[0]
            if not found:
                counts["unmatched"] += 1
                continue
            result = _feedback_value(row, "联系结果", "contact_result", "result")
            custom = _feedback_value(row, "自定义结果", "contact_result_custom", "result_custom")
            status = _feedback_value(row, "联系状态", "contact_status", "status") or (
                "已联系" if result or custom else "待联系"
            )
            if status not in CONTACT_STATUSES:
                counts["invalid"] += 1
                continue
            if result and result not in CONTACT_RESULTS:
                if custom:
                    counts["invalid"] += 1
                    continue
                custom, result = result, ""
            note = _feedback_value(row, "联系备注", "contact_note", "备注", "reason")
            current = conn.execute(
                "SELECT contact_status,contact_result,contact_result_custom,contact_note "
                "FROM waimao.leads WHERE id=?", (found["id"],),
            ).fetchone()
            conn.execute(
                "UPDATE waimao.leads SET contact_status=?,contact_result=?,contact_result_custom=?,"
                "contact_note=?,updated_at=?,updated_by=? WHERE id=?",
                (status, result or current["contact_result"], custom or current["contact_result_custom"],
                 note or current["contact_note"], _now(), user_id, found["id"]),
            )
            counts["updated"] += 1
    return counts


# ---------------------------------------------------------------- tasks

def get_task(task_id: str) -> dict[str, Any]:
    init_database()
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM waimao.tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise CRMError("任务不存在。", 404)
    return row


def list_tasks() -> list[dict[str, Any]]:
    init_database()
    with db.connect() as conn:
        return conn.execute("SELECT * FROM waimao.tasks ORDER BY created_at DESC").fetchall()


def create_task(data: dict[str, Any], user_id: str) -> dict[str, Any]:
    init_database()
    name = str(data.get("name") or data.get("keyword") or "线索采集").strip()[:160]
    keyword = str(data.get("keyword", "")).strip()[:100]
    if not keyword:
        raise CRMError("请输入采集关键词。")
    daily = _as_int(data.get("daily_target"), 0)
    auto = _as_bool(data.get("auto_run", 0))
    target = daily if auto and daily else (_as_int(data.get("target_count"), 0) or 100)
    if target < 1:
        raise CRMError("目标数量必须大于 0。")
    if target > 5000:
        raise CRMError("单个任务目标不能超过 5000 条。")
    now = _now()
    task = {
        "id": str(uuid.uuid4()), "name": name, "keyword": keyword,
        "region": str(data.get("region") or "全国").strip()[:50],
        "target_count": target, "daily_target": daily, "auto_run": int(auto),
        "status": "draft", "created_by": user_id, "created_at": now, "updated_at": now,
    }
    with db.connect() as conn:
        columns = ",".join(task)
        marks = ",".join("?" for _ in task)
        conn.execute(f"INSERT INTO waimao.tasks({columns}) VALUES({marks})", list(task.values()))
    return get_task(task["id"])


def update_task(task_id: str, data: dict[str, Any]) -> dict[str, Any]:
    task = get_task(task_id)
    if task["status"] in {"queued", "running"}:
        raise CRMError("排队中或运行中的任务不能编辑。")
    patch: dict[str, Any] = {}
    for key in ("name", "keyword", "region"):
        if key in data:
            value = str(data[key] or "").strip()
            if key == "keyword" and not value:
                raise CRMError("请输入采集关键词。")
            patch[key] = value[:200 if key == "keyword" else 160]
    if "target_count" in data:
        target = _as_int(data["target_count"], 0)
        if not 1 <= target <= 5000:
            raise CRMError("目标数量必须在 1 到 5000 之间。")
        patch["target_count"] = target
    if "daily_target" in data:
        daily = _as_int(data["daily_target"], 0)
        if daily < 0 or daily > 5000:
            raise CRMError("每日目标不能超过 5000 条。")
        patch["daily_target"] = daily
    if "auto_run" in data:
        patch["auto_run"] = int(_as_bool(data["auto_run"]))
    if patch.get("auto_run") and patch.get("daily_target"):
        patch["target_count"] = patch["daily_target"]
    if not patch:
        return task
    _patch_task(task_id, patch)
    return get_task(task_id)


def delete_task(task_id: str) -> None:
    task = get_task(task_id)
    if task["status"] in {"queued", "running"}:
        raise CRMError("排队中或运行中的任务不能删除。")
    with db.connect() as conn:
        conn.execute("UPDATE waimao.leads SET task_id=NULL WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM waimao.task_runs WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM waimao.tasks WHERE id=?", (task_id,))


def _patch_task(task_id: str, patch: dict[str, Any]) -> None:
    patch["updated_at"] = _now()
    with db.connect() as conn:
        conn.execute(
            f"UPDATE waimao.tasks SET {','.join(k + '=?' for k in patch)} WHERE id=?",
            [*patch.values(), task_id],
        )


def _create_run(task: dict[str, Any], target: int) -> dict[str, Any]:
    run = {
        "id": str(uuid.uuid4()), "task_id": task["id"], "keyword": task["keyword"],
        "region": task["region"], "target_count": target, "status": "queued",
        "created_at": _now(), "updated_at": _now(),
    }
    with db.connect() as conn:
        columns = ",".join(run)
        marks = ",".join("?" for _ in run)
        conn.execute(f"INSERT INTO waimao.task_runs({columns}) VALUES({marks})", list(run.values()))
    return run


def list_task_runs(task_id: str) -> list[dict[str, Any]]:
    init_database()
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM waimao.task_runs WHERE task_id=? ORDER BY created_at DESC", (task_id,)
        ).fetchall()


def _update_run(run_id: str, **fields: Any) -> None:
    fields["updated_at"] = _now()
    with db.connect() as conn:
        conn.execute(
            f"UPDATE waimao.task_runs SET {','.join(k + '=?' for k in fields)} WHERE id=?",
            [*fields.values(), run_id],
        )


def start_task(task_id: str) -> dict[str, Any]:
    task = get_task(task_id)
    if task["status"] in {"queued", "running"}:
        return task
    total = count_task_leads_total(task_id)
    if task.get("auto_run") and task.get("daily_target"):
        done_today = count_today_leads(task_id)
        remaining = int(task["daily_target"]) - done_today
        display = done_today
    else:
        remaining = _as_int(task["target_count"], 100) - total
        display = total
    if remaining <= 0:
        patch = {"status": "completed", "progress_count": display, "error_message": None,
                 "finished_at": _now()}
        if task.get("auto_run"):
            patch["last_run_date"] = _today()
        _patch_task(task_id, patch)
        return get_task(task_id)
    _create_run(task, remaining)
    _patch_task(task_id, {
        "status": "queued", "progress_count": display, "candidate_count": 0, "qualified_count": 0,
        "contactable_count": 0, "duplicate_count": 0, "error_message": None,
        "started_at": None, "finished_at": None, "last_attempt_at": _now(),
    })
    return get_task(task_id)


def cancel_task(task_id: str) -> dict[str, Any]:
    task = get_task(task_id)
    if task["status"] in {"completed", "failed", "cancelled"}:
        return task
    _patch_task(task_id, {"status": "cancelled", "finished_at": _now()})
    return get_task(task_id)


def count_run_leads(task_id: str, since: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM waimao.leads WHERE task_id=? AND collected_at>=?",
            (task_id, since),
        ).fetchone()["n"]


def count_task_leads_total(task_id: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM waimao.leads WHERE task_id=?", (task_id,)
        ).fetchone()["n"]


def count_today_leads(task_id: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM waimao.leads WHERE task_id=? AND collected_at>=?",
            (task_id, _today_start_utc()),
        ).fetchone()["n"]


def seen_domains(limit: int = 300000) -> set[str]:
    init_database()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT domain FROM waimao.seen_domains ORDER BY last_seen DESC LIMIT ?", (limit,)
        ).fetchall()
    return {row["domain"] for row in rows}


def record_seen(domains: list[str]) -> None:
    if not domains:
        return
    now = _now()
    with db.connect() as conn:
        for domain in dict.fromkeys(domains):
            if not domain:
                continue
            conn.execute(
                "INSERT INTO waimao.seen_domains(domain,first_seen,last_seen,attempts) VALUES(?,?,?,1) "
                "ON CONFLICT (domain) DO UPDATE SET last_seen=?, attempts=seen_domains.attempts+1",
                (domain, now, now, now),
            )


# ---------------------------------------------------------------- query frontier

def pending_queries(keyword: str, region: str, limit: int) -> list[str]:
    """按“关键词+地区”共享查询前沿，同关键词的多次任务不会重复搜索。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT query FROM waimao.crawl_queries WHERE keyword=? AND region=? AND status='pending' "
            "ORDER BY created_at LIMIT ?", (keyword, region, limit),
        ).fetchall()
    return [row["query"] for row in rows]


def all_queries(limit: int = 500) -> list[str]:
    """全局已用查询，用于让 AI 避免生成重复查询。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT query FROM waimao.crawl_queries ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [row["query"] for row in rows]


def add_queries(keyword: str, region: str, queries: list[str], origin: str, task_id: str = "") -> int:
    now = _now()
    added = 0
    with db.connect() as conn:
        for query in dict.fromkeys(query.strip() for query in queries if query.strip()):
            result = conn.execute(
                "INSERT INTO waimao.crawl_queries(id,task_id,keyword,region,query,origin,created_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT (query) DO NOTHING",
                (str(uuid.uuid4()), task_id, keyword, region, query, origin, now),
            )
            added += max(0, result.rowcount)
    return added


def record_query_results(used: list[str], yields: dict[str, int]) -> None:
    now = _now()
    with db.connect() as conn:
        for query in used:
            conn.execute(
                "UPDATE waimao.crawl_queries SET uses=uses+1, leads_found=leads_found+?, "
                "status='used', last_used_at=? WHERE query=?",
                (int(yields.get(query, 0)), now, query),
            )
        conn.execute(
            "UPDATE waimao.crawl_queries SET status='exhausted' "
            "WHERE status='used' AND uses>=2 AND leads_found=0"
        )


def query_summary(keyword: str, region: str) -> dict[str, int]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM waimao.crawl_queries WHERE keyword=? AND region=? GROUP BY status",
            (keyword, region),
        ).fetchall()
    summary = {"pending": 0, "used": 0, "exhausted": 0}
    summary.update({row["status"]: row["n"] for row in rows})
    return summary


# ---------------------------------------------------------------- stats & staff

def dashboard_stats() -> dict[str, Any]:
    init_database()
    with db.connect() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM waimao.leads").fetchone()["n"]
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM waimao.leads WHERE contact_status='待联系'"
        ).fetchone()["n"]
        interested = conn.execute(
            "SELECT COUNT(*) AS n FROM waimao.leads WHERE contact_result='有需求'"
        ).fetchone()["n"]
        invalid = conn.execute(
            "SELECT COUNT(*) AS n FROM waimao.leads WHERE contact_result='号码无效'"
        ).fetchone()["n"]
        rows = conn.execute(
            "SELECT discovery_channel AS channel, COUNT(*) AS n FROM waimao.leads GROUP BY discovery_channel"
        ).fetchall()
    return {
        "total": total, "pending": pending, "contacted": total - pending,
        "interested": interested, "invalid_phone": invalid,
        "channels": {row["channel"] or "未记录": row["n"] for row in rows},
    }


def list_staff() -> list[dict[str, Any]]:
    init_database()
    with db.connect() as conn:
        return conn.execute(
            "SELECT user_id AS id,username,role,active,created_at FROM waimao.profiles ORDER BY created_at"
        ).fetchall()


def create_staff(username: str, password: str) -> dict[str, Any]:
    username = username.strip().lower()
    if len(username) < 2 or len(password) < 6:
        raise CRMError("账号至少 2 位，密码至少 6 位。")
    now, user_id = _now(), str(uuid.uuid4())
    with db.connect() as conn:
        exists = conn.execute("SELECT 1 FROM waimao.profiles WHERE username=?", (username,)).fetchone()
        if exists:
            raise CRMError("账号已存在。")
        conn.execute(
            "INSERT INTO waimao.profiles(user_id,username,role,password_hash,active,created_at,updated_at) "
            "VALUES(?,?,'employee',?,1,?,?)",
            (user_id, username, _password_hash(password), now, now),
        )
    return {"id": user_id, "username": username, "role": "employee", "active": 1, "created_at": now}


def update_staff(user_id: str, *, active: bool | None = None, password: str | None = None) -> dict[str, Any]:
    fields: dict[str, Any] = {"updated_at": _now()}
    if active is not None:
        fields["active"] = int(bool(active))
    if password is not None:
        if len(password) < 6:
            raise CRMError("密码至少 6 位。")
        fields["password_hash"] = _password_hash(password)
    with db.connect() as conn:
        result = conn.execute(
            f"UPDATE waimao.profiles SET {','.join(k + '=?' for k in fields)} "
            "WHERE user_id=? AND role='employee'",
            [*fields.values(), user_id],
        )
        if result.rowcount == 0:
            raise CRMError("员工账号不存在。", 404)
        if active is False or password is not None:
            conn.execute("DELETE FROM waimao.sessions WHERE user_id=?", (user_id,))
    return next((row for row in list_staff() if row["id"] == user_id), {})


def delete_staff(user_id: str) -> None:
    with db.connect() as conn:
        result = conn.execute(
            "DELETE FROM waimao.profiles WHERE user_id=? AND role='employee'", (user_id,)
        )
        if result.rowcount == 0:
            raise CRMError("员工账号不存在。", 404)


def recover_interrupted_tasks() -> None:
    init_database()
    now = _now()
    with db.connect() as conn:
        conn.execute(
            "UPDATE waimao.tasks SET status='failed', error_message='服务重启时任务中断，请重新启动。', "
            "finished_at=?, updated_at=? WHERE status IN ('queued','running')", (now, now),
        )
        conn.execute(
            "UPDATE waimao.task_runs SET status='failed', error_message='服务重启时任务中断。', "
            "finished_at=?, updated_at=? WHERE status IN ('queued','running')", (now, now),
        )


# ---------------------------------------------------------------- worker

def _friendly_error(exc: Exception) -> str:
    text = str(exc)
    lowered = text.lower()
    if "insufficient" in lowered or "balance" in lowered or "余额" in text:
        return f"外部账户余额不足，任务已停止：{text[:200]}"
    if "401" in text or "unauthorized" in lowered or "invalid api key" in lowered:
        return f"外部服务鉴权失败，请检查 Key 配置：{text[:200]}"
    if "429" in text or "rate limit" in lowered or "限流" in text:
        return f"外部服务限流，任务已暂停：{text[:200]}"
    return text[:500]


class TaskWorker:
    def __init__(self, poll_seconds: float = 1.0) -> None:
        self.poll_seconds = poll_seconds
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()
        self._last_schedule_check = 0.0

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="waimao-worker", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._schedule()
                task = next((t for t in list_tasks() if t["status"] == "queued"), None)
                if task:
                    self._execute(task)
                else:
                    self.stop_event.wait(self.poll_seconds)
            except Exception as exc:
                print(f"采集任务异常：{type(exc).__name__}: {str(exc)[:250]}", flush=True)
                self.stop_event.wait(self.poll_seconds)

    def _schedule(self) -> None:
        now = time.time()
        if now - self._last_schedule_check < 30:
            return
        self._last_schedule_check = now
        today = _today()
        cooldown = max(1, _as_int(os.getenv("CRM_AUTO_RETRY_MINUTES"), 30)) * 60
        for task in list_tasks():
            if not task.get("auto_run") or not task.get("daily_target"):
                continue
            if task["status"] in {"queued", "running"} or task.get("last_run_date") == today:
                continue
            last_attempt = task.get("last_attempt_at")
            if last_attempt:
                try:
                    elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(last_attempt)).total_seconds()
                    if elapsed < cooldown:
                        continue
                except ValueError:
                    pass
            done = count_today_leads(task["id"])
            if done >= int(task["daily_target"]):
                _patch_task(task["id"], {"last_run_date": today})
                continue
            remaining = int(task["daily_target"]) - done
            _patch_task(task["id"], {
                "status": "queued", "target_count": remaining, "progress_count": 0,
                "candidate_count": 0, "qualified_count": 0, "contactable_count": 0,
                "duplicate_count": 0, "error_message": None, "started_at": None,
                "finished_at": None, "last_attempt_at": _now(),
            })

    def execute_now(self, task_id: str) -> dict[str, Any]:
        self._execute(get_task(task_id))
        return get_task(task_id)

    def _execute(self, task: dict[str, Any]) -> None:
        if not self.lock.acquire(blocking=False):
            return
        started = _now()
        runs = list_task_runs(task["id"])
        run = runs[0] if runs and runs[0]["status"] in {"queued", "running"} else _create_run(
            task, _as_int(task["target_count"], 100)
        )
        run_id = run["id"]
        try:
            _patch_task(task["id"], {"status": "running", "started_at": started, "error_message": None})
            _update_run(run_id, status="running", started_at=started)
            target = _as_int(run["target_count"], 100)
            inserted = count_run_leads(task["id"], started)
            duplicate_total = candidate_total = qualified_total = contactable_total = fetches_used = 0
            configured_rounds = _as_int(os.getenv("CRM_MAX_ROUNDS"), 0)
            max_rounds = configured_rounds if configured_rounds > 0 else max(12, min(300, (target + 5) // 6))
            empty_limit = max(1, _as_int(os.getenv("CRM_MAX_EMPTY_ROUNDS"), 3))
            configured_fetch = _as_int(os.getenv("CRM_MAX_FETCHES_PER_RUN"), 0)
            fetch_budget = min(8000, max(900, target * 4, configured_fetch))
            queries_per_round = max(1, _as_int(os.getenv("CRM_QUERIES_PER_ROUND"), 6))
            configured_ai = _as_int(os.getenv("AI_MAX_CALLS_PER_RUN"), 0)
            ai_limit = min(3000, max(80, target * 2, configured_ai))
            time_budget = max(10, _as_int(os.getenv("CRM_RUN_TIMEOUT_MINUTES"), 180)) * 60
            run_started_mono = time.monotonic()
            stop_reason = "rounds"
            empty_rounds = 0
            seen = seen_domains()
            reasons: Counter[str] = Counter()
            used_queries: list[str] = []
            ai_budget = {
                "calls": 0, "tokens": 0,
                "limit": ai_limit,
            }
            for _ in range(max_rounds):
                if inserted >= target:
                    stop_reason = "target"
                    break
                if time.monotonic() - run_started_mono > time_budget:
                    stop_reason = "time"
                    break
                if self.stop_event.is_set() or get_task(task["id"])["status"] == "cancelled":
                    self._cancel(task["id"], run_id, inserted)
                    return
                remaining = target - inserted
                frontier = pending_queries(task["keyword"], task["region"], queries_per_round)
                if len(frontier) < queries_per_round:
                    used = all_queries()
                    fresh = ai_plan_queries(
                        task["keyword"], task["region"], used, queries_per_round * 2, ai_budget
                    )
                    origin = "ai"
                    if not fresh:
                        fresh = plan_queries(
                            task["keyword"], task["region"], len(used), queries_per_round * 2, set(used)
                        )
                        origin = "template"
                    add_queries(task["keyword"], task["region"], fresh, origin, task["id"])
                    frontier = pending_queries(task["keyword"], task["region"], queries_per_round)
                    if not frontier:
                        fallback = plan_queries(
                            task["keyword"], task["region"], len(used) + 1,
                            queries_per_round * 3, set(used),
                        )
                        add_queries(task["keyword"], task["region"], fallback, "template", task["id"])
                        frontier = pending_queries(task["keyword"], task["region"], queries_per_round)
                if not frontier:
                    raise CRMError("没有可用的搜索查询，请检查关键词或 AI 配置。")
                leads, stats = collect_for_queries(
                    frontier, task["keyword"], task["region"], remaining,
                    exclude_domains=seen, ai_budget=ai_budget,
                )
                fetches_used += _as_int(stats.get("pages_fetched"), 0)
                used_queries.extend(stats.get("search_queries", []))
                candidate_total += _as_int(stats.get("search_results"), 0)
                qualified_total += _as_int(stats.get("qualified_count"), 0)
                contactable_total += _as_int(stats.get("contactable_count"), 0)
                reasons.update(stats.get("reject_reasons", {}) or {})
                fetched = stats.get("fetched_domains", []) or []
                seen.update(fetched)
                record_seen(fetched)
                record_query_results(frontier, stats.get("query_yields", {}))
                added, duplicates = _save_task_leads(task["id"], leads)
                inserted += added
                duplicate_total += duplicates
                _patch_task(task["id"], {
                    "progress_count": (count_today_leads(task["id"]) if task.get("auto_run")
                                       else count_task_leads_total(task["id"])),
                    "candidate_count": candidate_total,
                    "qualified_count": qualified_total, "contactable_count": contactable_total,
                    "duplicate_count": duplicate_total,
                })
                _update_run(
                    run_id, search_queries=json.dumps(list(dict.fromkeys(used_queries)), ensure_ascii=False),
                    model=stats.get("model", ""), search_results=candidate_total,
                    pages_fetched=fetches_used, qualified_count=qualified_total,
                    contactable_count=contactable_total, existing_count=duplicate_total,
                    inserted_count=inserted, reject_reasons=json.dumps(dict(reasons), ensure_ascii=False),
                    ai_calls=int(ai_budget.get("calls", 0)), ai_tokens=int(ai_budget.get("tokens", 0)),
                )
                if added == 0:
                    empty_rounds += 1
                    if empty_rounds >= empty_limit:
                        stop_reason = "empty"
                        break
                else:
                    empty_rounds = 0
                if fetches_used >= fetch_budget:
                    stop_reason = "fetch"
                    break
            final = count_run_leads(task["id"], started)
            total_now = count_task_leads_total(task["id"])
            display = count_today_leads(task["id"]) if task.get("auto_run") else total_now
            status = "completed" if final >= target else "failed"
            if status == "completed":
                message = None
            elif stop_reason == "empty":
                message = (f"连续 {empty_limit} 轮没有新增线索；累计候选 {candidate_total}、"
                           f"已存在 {duplicate_total} 条、新增入库 {final} 条。")
            elif stop_reason == "time":
                message = (f"达到单次运行时长上限（{time_budget // 60} 分钟）：新增入库 {final}/{target} 条；"
                           f"可再次启动继续采剩余目标。")
            elif stop_reason == "fetch":
                message = (f"达到单次抓取预算（{fetches_used} 页）：新增入库 {final}/{target} 条；"
                           f"可再次启动继续采剩余目标。")
            else:
                message = (f"达到单次运行轮数上限（{max_rounds} 轮）：新增入库 {final}/{target} 条；"
                           f"可再次启动继续采剩余目标。")
            patch = {"status": status, "progress_count": display, "finished_at": _now(), "error_message": message}
            if status == "completed" and get_task(task["id"]).get("auto_run"):
                if count_today_leads(task["id"]) >= int(task.get("daily_target") or 0):
                    patch["last_run_date"] = _today()
            _patch_task(task["id"], patch)
            _update_run(run_id, status=status, inserted_count=final, existing_count=duplicate_total,
                        finished_at=_now(), error_message=message)
        except Exception as exc:
            message = _friendly_error(exc)
            _patch_task(task["id"], {"status": "failed", "finished_at": _now(), "error_message": message})
            _update_run(run_id, status="failed", finished_at=_now(), error_message=message)
        finally:
            self.lock.release()

    def _cancel(self, task_id: str, run_id: str, inserted: int) -> None:
        _patch_task(task_id, {"status": "cancelled", "finished_at": _now()})
        _update_run(run_id, status="cancelled", inserted_count=inserted, finished_at=_now())


def _save_task_leads(task_id: str, leads: list[Lead]) -> tuple[int, int]:
    inserted = duplicates = 0
    if not leads:
        return 0, 0
    with db.connect() as conn:
        for lead in leads:
            payload = _lead_payload(lead.to_dict(), task_id)
            if _find_duplicate(conn, payload):
                duplicates += 1
                continue
            columns = ",".join(payload)
            marks = ",".join("?" for _ in payload)
            conn.execute(f"INSERT INTO waimao.leads({columns}) VALUES({marks})", list(payload.values()))
            inserted += 1
    return inserted, duplicates


worker = TaskWorker()
