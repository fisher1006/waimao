from __future__ import annotations

import csv
import io
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import crm
import db
from lead_agent import export_csv, export_xlsx, load_dotenv, parse_import_bytes


ROOT = Path(__file__).resolve().parent


class Handler(BaseHTTPRequestHandler):
    server_version = "WaimaoCRM/2.0"

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._json({"ok": True, "service": "waimao-crm"})
            return
        if self.path in {"/", "/index.html"}:
            self._serve_file(ROOT / "static" / "crm.html", "text/html; charset=utf-8")
            return
        if self.path.startswith("/api/"):
            self._api_request("GET", urlsplit(self.path).path)
            return
        self.send_error(404)

    def do_POST(self) -> None:
        if self.path.startswith("/api/"):
            self._api_request("POST", urlsplit(self.path).path)
            return
        self.send_error(404)

    def do_PATCH(self) -> None:
        if self.path.startswith("/api/"):
            self._api_request("PATCH", urlsplit(self.path).path)
            return
        self.send_error(404)

    def do_DELETE(self) -> None:
        if self.path.startswith("/api/"):
            self._api_request("DELETE", urlsplit(self.path).path)
            return
        self.send_error(404)

    def _serve_file(self, path: Path, content_type: str) -> None:
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, value: object, status: int = 200, cookies: list[str] | None = None) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def _download(self, data: bytes, filename: str, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename, safe='')}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _api_request(self, method: str, path: str) -> None:
        try:
            if method == "POST" and path == "/api/auth/login":
                body = self._read_json()
                session = crm.login(str(body.get("username", "")), str(body.get("password", "")))
                user = crm.get_user(session["access_token"])
                self._json({"user": self._public_user(user)}, cookies=self._session_cookies(session))
                return
            if method == "GET" and path == "/api/auth/session":
                self._json({"user": self._public_user(self._require_user())})
                return
            if method == "POST" and path == "/api/auth/logout":
                crm.revoke_session(self._cookie("waimao_access"), self._cookie("waimao_refresh"))
                self._json({"ok": True}, cookies=self._clear_session_cookies())
                return

            user = self._require_user()
            user_id, role = user["id"], user["crm_role"]
            params = parse_qs(urlsplit(self.path).query)

            if method == "GET" and path == "/api/meta":
                self._json({"contact_results": list(crm.CONTACT_RESULTS), "contact_statuses": list(crm.CONTACT_STATUSES), "task_statuses": list(crm.TASK_STATUSES)})
                return
            if method == "GET" and path == "/api/stats":
                self._json(crm.dashboard_stats())
                return
            if method == "GET" and path == "/api/leads":
                self._json(crm.list_leads_page(
                    params.get("q", [""])[0], params.get("contact_status", params.get("status", [""]))[0],
                    params.get("contact_result", params.get("result", [""]))[0], params.get("channel", [""])[0],
                    params.get("qualification", [""])[0], int(params.get("page", ["1"])[0]), int(params.get("page_size", ["20"])[0]),
                ))
                return
            if method == "GET" and path == "/api/leads/export":
                rows = crm.list_all_leads(
                    params.get("q", [""])[0], params.get("contact_status", [""])[0], params.get("contact_result", [""])[0],
                    params.get("channel", [""])[0], params.get("qualification", [""])[0],
                )
                fmt = params.get("format", ["xlsx"])[0].lower()
                if fmt == "csv":
                    self._download(export_csv(rows), "外贸线索.csv", "text/csv; charset=utf-8")
                else:
                    path_xlsx = export_xlsx(rows, "CRM线索", "全国")
                    try:
                        self._download(path_xlsx.read_bytes(), path_xlsx.name, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    finally:
                        path_xlsx.unlink(missing_ok=True)
                return
            if method == "POST" and path == "/api/leads":
                self._json({"item": crm.create_lead(self._read_json(), user_id)}, 201)
                return
            if method == "POST" and path == "/api/leads/import":
                rows = self._read_import_rows()
                self._json(crm.import_feedback(rows, user_id))
                return
            if path.startswith("/api/leads/"):
                lead_id = path.removeprefix("/api/leads/")
                if not lead_id or "/" in lead_id:
                    raise crm.CRMError("请求地址无效。", 404)
                if method == "PATCH":
                    self._json({"item": crm.update_lead(lead_id, self._read_json(), user_id)})
                    return
                if method == "DELETE":
                    if role != "admin":
                        raise crm.CRMError("初期不允许删除线索。", 403)
                    crm.delete_lead(lead_id)
                    self._json({"ok": True})
                    return

            if path == "/api/tasks" or path.startswith("/api/tasks/"):
                if role != "admin":
                    raise crm.CRMError("只有管理员可以管理采集任务。", 403)
                if method == "GET" and path == "/api/tasks":
                    self._json({"items": crm.list_tasks()})
                    return
                if method == "POST" and path == "/api/tasks":
                    self._json({"item": crm.create_task(self._read_json(), user_id)}, 201)
                    return
                parts = path.strip("/").split("/")
                task_id = parts[2] if len(parts) >= 3 else ""
                action = parts[3] if len(parts) >= 4 else ""
                if action == "runs" and method == "GET":
                    self._json({"items": crm.list_task_runs(task_id)})
                    return
                if action == "queries" and method == "GET":
                    task = crm.get_task(task_id)
                    self._json({"summary": crm.query_summary(task["keyword"], task["region"])})
                    return
                if action == "start" and method == "POST":
                    self._json({"item": crm.start_task(task_id)}, 202)
                    return
                if action == "cancel" and method == "POST":
                    self._json({"item": crm.cancel_task(task_id)})
                    return
                if not action and method == "PATCH":
                    self._json({"item": crm.update_task(task_id, self._read_json())})
                    return
                if not action and method == "DELETE":
                    crm.delete_task(task_id)
                    self._json({"ok": True})
                    return

            if path == "/api/staff" or path.startswith("/api/staff/"):
                if role != "admin":
                    raise crm.CRMError("只有管理员可以管理员工账号。", 403)
                if method == "GET" and path == "/api/staff":
                    self._json({"items": crm.list_staff()})
                    return
                if method == "POST" and path == "/api/staff":
                    body = self._read_json(); self._json({"item": crm.create_staff(str(body.get("username", "")), str(body.get("password", "")))}, 201)
                    return
                staff_id = path.removeprefix("/api/staff/")
                if method == "PATCH":
                    body = self._read_json(); self._json({"item": crm.update_staff(staff_id, active=body.get("active"), password=body.get("password"))}); return
                if method == "DELETE":
                    crm.delete_staff(staff_id)
                    return
            raise crm.CRMError("接口不存在。", 404)
        except crm.CRMError as exc:
            self._json({"error": str(exc)}, exc.status)
        except (ValueError, json.JSONDecodeError):
            self._json({"error": "请求参数格式错误。"}, 400)
        except Exception as exc:
            print(f"CRM API error: {type(exc).__name__}: {str(exc)[:300]}")
            self._json({"error": "服务器处理失败，请查看后端日志。"}, 500)

    def _read_json(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 2_000_000:
            raise crm.CRMError("请求体为空或超过限制。", 413)
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise crm.CRMError("请求体必须是 JSON 对象。")
        return value

    def _read_import_rows(self) -> list[dict[str, str]]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 10 * 1024 * 1024:
            raise crm.CRMError("导入文件为空或超过 10 MB。", 413)
        content_type = self.headers.get("Content-Type", "")
        if content_type.startswith("application/json"):
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(value, dict) or not isinstance(value.get("rows"), list):
                raise crm.CRMError("导入内容必须是 rows 数组。")
            return [item for item in value["rows"] if isinstance(item, dict)]
        if not content_type.startswith("multipart/form-data"):
            raise crm.CRMError("请上传 CSV/XLSX 文件，或提交 JSON rows 数组。")
        raw_body = self.rfile.read(length)
        message = BytesParser(policy=policy.default).parsebytes(
            (f"Content-Type: {content_type}\r\n"
             f"MIME-Version: 1.0\r\n\r\n").encode("utf-8") + raw_body
        )
        upload = next(
            (
                part for part in message.iter_attachments()
                if part.get_param("name", header="content-disposition") == "file"
                and part.get_filename()
            ),
            None,
        )
        if upload is None or not upload.get_filename():
            raise crm.CRMError("请选择 CSV 或 XLSX 文件。")
        try:
            return parse_import_bytes(str(upload.get_filename()), upload.get_payload(decode=True) or b"")
        except (ValueError, OSError, KeyError) as exc:
            raise crm.CRMError(f"导入文件解析失败：{exc}")

    def _cookie(self, name: str) -> str:
        for item in self.headers.get("Cookie", "").split(";"):
            key, _, value = item.strip().partition("=")
            if key == name:
                return value
        return ""

    def _require_user(self) -> dict[str, str]:
        access = self._cookie("waimao_access")
        if access:
            try:
                return crm.get_user(access)
            except crm.CRMError as exc:
                if exc.status != 401:
                    raise
        refresh = self._cookie("waimao_refresh")
        if not refresh:
            raise crm.CRMError("请先登录。", 401)
        session = crm.refresh_session(refresh)
        self._refreshed_cookies = self._session_cookies(session)
        return crm.get_user(session["access_token"])

    @staticmethod
    def _public_user(user: dict[str, str]) -> dict[str, str]:
        return {"id": user.get("id", ""), "username": user.get("username", ""), "role": user.get("crm_role", "employee")}

    @staticmethod
    def _session_cookies(session: dict[str, object]) -> list[str]:
        secure = "; Secure" if os.getenv("COOKIE_SECURE", "false").lower() == "true" else ""
        return [f"waimao_access={session['access_token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age={session.get('expires_in', 3600)}{secure}", f"waimao_refresh={session['refresh_token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000{secure}"]

    @staticmethod
    def _clear_session_cookies() -> list[str]:
        return ["waimao_access=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0", "waimao_refresh=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"]

    def end_headers(self) -> None:
        for cookie in getattr(self, "_refreshed_cookies", []):
            self.send_header("Set-Cookie", cookie)
        self._refreshed_cookies = []
        super().end_headers()

    def log_message(self, fmt: str, *args: object) -> None:
        print((fmt % args)[:500])


def main() -> None:
    load_dotenv()
    crm.init_database()
    os.environ.setdefault("COOKIE_SECURE", "false")
    crm.recover_interrupted_tasks()
    crm.worker.start()
    host, port = os.getenv("HOST", "0.0.0.0"), int(os.getenv("PORT", "8766"))
    server = ThreadingHTTPServer((host, port), Handler)
    backend = "supabase-postgres" if db.database_url() else "local-sqlite"
    collector = os.getenv("LOCAL_AGENT_MODE", "mock")
    print(f"外贸线索 CRM 已启动: http://{host}:{port}（数据库：{backend}，采集器：{collector}）")
    print(f"管理员账号：{os.getenv('ADMIN_USERNAME', 'admin')}（密码见 ADMIN_PASSWORD）。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        crm.worker.stop()
        server.server_close()


if __name__ == "__main__":
    main()
