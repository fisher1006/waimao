from __future__ import annotations

import html
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import crm
from lead_agent import Lead, export_xlsx, load_dotenv, run_ai_lead_agent

ROOT = Path(__file__).resolve().parent


def page(message: str = "", leads: list | None = None, download: str = "", agent_model: str = "", queries: list[str] | None = None) -> str:
    rows = ""
    if leads:
        rows = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(value or ''))}</td>" for value in (
                lead.company, lead.location, lead.website, lead.public_business_email,
                lead.public_business_phone, f"{lead.score} / 100", lead.score_reason, lead.source_url,
            )) + "</tr>" for lead in leads
        )
    table = f"""<div class="table-wrap"><table><thead><tr><th>企业</th><th>搜索地区（未核验）</th><th>官网</th><th>公开业务邮箱</th><th>公开电话</th><th>分数</th><th>依据</th><th>来源</th></tr></thead><tbody>{rows}</tbody></table></div>""" if leads else ""
    download_link = f'<a class="download" href="{html.escape(download)}">下载 Excel</a>' if download else ""
    note = f'<div class="notice">{html.escape(message)}</div>' if message else ""
    agent_info = ""
    if agent_model:
        workflow = "；".join(queries or []) or "用户提供网址"
        agent_info = f'<p class="agent-info">本次调用模型：{html.escape(agent_model)} · 查询计划：{html.escape(workflow)}</p>'
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>公开企业线索 Demo</title>
<style>
:root{{color-scheme:light;--ink:#172b29;--muted:#64716f;--line:#dce4e1;--green:#235347;--pale:#f3f7f5;--orange:#d86f36}}
*{{box-sizing:border-box}}body{{margin:0;background:#fff;color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}header{{height:58px;border-bottom:1px solid var(--line);display:flex;align-items:center;padding:0 28px;font-weight:650}}header span{{margin-left:10px;color:var(--muted);font-weight:400}}main{{max-width:1180px;margin:32px auto;padding:0 24px}}h1{{font-size:24px;margin:0 0 6px}}p{{color:var(--muted);margin:0 0 24px}}form{{border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:22px 0;display:grid;grid-template-columns:2fr 1fr 140px;gap:14px;align-items:end}}label{{display:block;font-size:12px;font-weight:600;margin-bottom:6px}}input,textarea{{width:100%;padding:10px 11px;border:1px solid #c8d3cf;border-radius:4px;font:inherit}}button,.download{{background:var(--green);color:white;border:0;border-radius:4px;padding:11px 16px;font:inherit;font-weight:600;cursor:pointer;text-decoration:none;text-align:center}}.advanced{{grid-column:1/-1}}textarea{{height:76px;resize:vertical}}small{{display:block;color:var(--muted);margin-top:6px}}.notice{{margin:20px 0;padding:12px 14px;background:#fff7ef;border-left:3px solid var(--orange)}}.results{{margin-top:26px;display:flex;align-items:center;justify-content:space-between}}h2{{font-size:17px;margin:0}}.table-wrap{{overflow:auto;margin-top:12px;border:1px solid var(--line)}}table{{width:100%;border-collapse:collapse;min-width:1100px}}th,td{{padding:10px 11px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top;max-width:260px;overflow-wrap:anywhere}}th{{background:var(--pale);font-size:12px;position:sticky;top:0}}@media(max-width:720px){{main{{padding:0 16px;margin:24px auto}}form{{grid-template-columns:1fr}}.advanced{{grid-column:auto}}header{{padding:0 16px}}}}
.agent-info{{font-size:12px;margin:8px 0 14px!important}}
</style><header>公开企业线索 <span>国际物流 / 报关 · AI Agent Demo</span></header><main><h1>从公开网页发现企业线索</h1><p>AI 规划搜索词并分析网页证据，程序负责合规抓取、联系方式提取与 Excel 导出。</p>
{note}{agent_info}<form method="post" action="/search"><div><label for="topic">行业 / 产品关键词</label><input id="topic" name="topic" placeholder="例如：汽配、照明、家具、五金工具" required></div><div><label for="region">目标地区</label><input id="region" name="region" placeholder="例如：广东、宁波"></div><button type="submit">搜索公开网页</button><div class="advanced"><label for="urls">公开网页 URL（可选）</label><textarea id="urls" name="urls" placeholder="一行一个公开企业官网或展会目录页面。填入后由 AI 分析这些页面，不调用搜索 API。"></textarea><small>最多处理 10 个网页；联系方式只取网页明确公开的公司业务联系方式。网页摘录会发送至当前配置的模型服务分析。</small></div></form>
<div class="results"><h2>本次候选线索：{len(leads or [])} 家</h2>{download_link}</div>{table}</main></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_PATCH(self) -> None:
        request_path = urlsplit(self.path).path
        if request_path.startswith("/api/"):
            self._api_request("PATCH", request_path)
            return
        self.send_error(404)

    def do_DELETE(self) -> None:
        request_path = urlsplit(self.path).path
        if request_path.startswith("/api/"):
            self._api_request("DELETE", request_path)
            return
        self.send_error(404)

    def do_GET(self) -> None:
        request_path = urlsplit(self.path).path
        if request_path.startswith("/api/"):
            self._api_request("GET", request_path)
            return
        if request_path == "/" or request_path == "/crm":
            target = ROOT / "static" / "crm.html"
            self._send(target.read_text(encoding="utf-8"))
            return
        if request_path.startswith("/download/"):
            name = unquote(request_path.removeprefix("/download/"))
            target = (ROOT / "output" / name).resolve()
            if target.parent != (ROOT / "output").resolve() or not target.is_file():
                self.send_error(404)
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name, safe='')}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._send(page())

    def do_POST(self) -> None:
        request_path = urlsplit(self.path).path
        if request_path.startswith("/api/"):
            self._api_request("POST", request_path)
            return
        if self.path != "/search":
            self.send_error(404)
            return
        length = min(int(self.headers.get("Content-Length", "0")), 20000)
        form = parse_qs(self.rfile.read(length).decode("utf-8", errors="replace"))
        topic = form.get("topic", [""])[0].strip()[:100]
        region = form.get("region", [""])[0].strip()[:60]
        urls = [line.strip() for line in form.get("urls", [""])[0].splitlines() if line.strip()][:10]
        if not topic:
            self._send(page("请填写行业或产品关键词。"), status=400)
            return
        try:
            leads, queries, model = run_ai_lead_agent(topic, region, 10, urls)
            if not leads:
                self._send(page("本次未找到同时具备行业匹配、可核验公开证据的候选企业。可换更具体的产品词，或粘贴企业官网网址。", agent_model=model, queries=queries))
                return
            output = export_xlsx(leads, topic, region)
            self._send(page("完成。每条线索的 AI 引用均已由程序核对原文；请人工核实后再联系。", leads, "/download/" + output.name, model, queries))
        except Exception as exc:
            self._send(page(str(exc)), status=400)

    def _send(self, body: str, status: int = 200, content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, body: object, status: int = 200, cookies: list[str] | None = None) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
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
                user = self._require_user()
                self._json({"user": self._public_user(user)})
                return

            if method == "POST" and path == "/api/auth/logout":
                crm.revoke_session(self._cookie("waimao_access"), self._cookie("waimao_refresh"))
                self._json({"ok": True}, cookies=self._clear_session_cookies())
                return

            user = self._require_user()
            role = user["crm_role"]
            user_id = user["id"]

            if method == "GET" and path == "/api/leads":
                params = parse_qs(urlsplit(self.path).query)
                try:
                    page = int(params.get("page", ["1"])[0])
                    page_size = int(params.get("page_size", ["20"])[0])
                except ValueError as exc:
                    raise crm.CRMError("分页参数必须是整数。") from exc
                self._json(crm.list_leads_page(
                    params.get("q", [""])[0], params.get("status", [""])[0],
                    params.get("result", [""])[0], page, page_size,
                ))
                return
            if method == "GET" and path == "/api/leads/export":
                params = parse_qs(urlsplit(self.path).query)
                rows = crm.list_all_leads(
                    params.get("q", [""])[0], params.get("status", [""])[0],
                    params.get("result", [""])[0],
                )
                leads = [Lead(
                    company=row.get("company_name", ""), website=row.get("website", ""),
                    location="", industry=row.get("industry", ""),
                    public_business_email=row.get("business_email", ""),
                    public_business_phone=row.get("phone", ""), score=0,
                    score_reason=row.get("reason", ""), evidence=row.get("summary", ""),
                    source_url=row.get("source_url", ""), contact_source_url="",
                    collected_at=row.get("collected_at", ""),
                ) for row in rows]
                output = export_xlsx(leads, "CRM线索", "")
                data = output.read_bytes()
                output.unlink(missing_ok=True)
                filename = output.name
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename, safe='')}")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if method == "GET" and path == "/api/stats":
                self._json(crm.dashboard_stats())
                return
            if method == "POST" and path == "/api/leads":
                self._json({"item": crm.create_lead(self._read_json(), user_id)}, 201)
                return
            if path.startswith("/api/leads/"):
                lead_id = path.removeprefix("/api/leads/")
                if "/" in lead_id or not lead_id:
                    raise crm.CRMError("请求地址无效。", 404)
                if method == "PATCH":
                    self._json({"item": crm.update_lead(lead_id, self._read_json(), user_id)})
                    return
                if method == "DELETE":
                    if role != "admin":
                        raise crm.CRMError("只有管理员可以删除线索。", 403)
                    crm.delete_lead(lead_id)
                    self._json({"ok": True})
                    return

            if path.startswith("/api/tasks") or path == "/api/staff" or path.startswith("/api/staff/"):
                if role != "admin":
                    raise crm.CRMError("只有管理员可以管理采集任务和员工账号。", 403)
                if method == "GET" and path == "/api/staff":
                    self._json({"items": crm.list_staff()})
                    return
                if method == "GET" and path == "/api/tasks":
                    self._json({"items": crm.list_tasks()})
                    return
                if method == "POST" and path == "/api/tasks":
                    self._json({"item": crm.create_task(self._read_json(), user_id)}, 201)
                    return
                if method == "POST" and path == "/api/staff":
                    body = self._read_json()
                    self._json({"item": crm.create_staff(str(body.get("username", "")), str(body.get("password", "")))}, 201)
                    return
                if path.startswith("/api/staff/"):
                    staff_id = path.removeprefix("/api/staff/")
                    if "/" in staff_id or not staff_id:
                        raise crm.CRMError("请求地址无效。", 404)
                    if method == "PATCH":
                        body = self._read_json()
                        active = body.get("active") if "active" in body else None
                        if active is not None and not isinstance(active, bool):
                            raise crm.CRMError("启用状态必须是布尔值。")
                        self._json({"item": crm.update_staff(
                            staff_id, active=active, password=body.get("password")
                        )})
                        return
                    if method == "DELETE":
                        crm.delete_staff(staff_id)
                        self._json({"ok": True})
                        return
                parts = path.strip("/").split("/")
                if len(parts) in {3, 4} and parts[1] == "tasks":
                    task_id = parts[2]
                    action = parts[3] if len(parts) == 4 else ""
                    if action == "runs" and method == "GET":
                        self._json({"items": crm.list_task_runs(task_id)})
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
            raise crm.CRMError("接口不存在。", 404)
        except crm.CRMError as exc:
            self._json({"error": str(exc)}, exc.status)
        except (ValueError, json.JSONDecodeError):
            self._json({"error": "请求 JSON 格式错误。"}, 400)
        except Exception as exc:
            print(f"CRM API error: {type(exc).__name__}: {str(exc)[:300]}")
            self._json({"error": "服务器处理失败，请查看后端日志。"}, 500)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 100_000:
            raise crm.CRMError("请求体为空或超过限制。", 413)
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise crm.CRMError("请求体必须是 JSON 对象。")
        return value

    def _cookie(self, name: str) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return ""

    @staticmethod
    def _public_user(user: dict) -> dict:
        return {"id": user.get("id"), "username": user.get("username"), "role": user.get("crm_role")}

    @staticmethod
    def _session_cookies(session: dict) -> list[str]:
        secure = "; Secure" if os.getenv("COOKIE_SECURE", "true").lower() == "true" else ""
        age = int(session.get("expires_in", 3600))
        return [
            f"waimao_access={session['access_token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}",
            f"waimao_refresh={session['refresh_token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000{secure}",
        ]

    @staticmethod
    def _clear_session_cookies() -> list[str]:
        secure = "; Secure" if os.getenv("COOKIE_SECURE", "true").lower() == "true" else ""
        return [f"waimao_access=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{secure}",
                f"waimao_refresh=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{secure}"]

    def _require_user(self) -> dict:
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
        user = crm.get_user(session["access_token"])
        # API 响应同时续期，前端下一次请求即可使用新 token。
        self._refreshed_cookies = self._session_cookies(session)
        return user

    def log_message(self, fmt: str, *args: object) -> None:
        print((fmt % args)[:500])

    def end_headers(self) -> None:
        for cookie in getattr(self, "_refreshed_cookies", []):
            self.send_header("Set-Cookie", cookie)
        self._refreshed_cookies = []
        super().end_headers()


def main() -> None:
    load_dotenv()
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8766"))
    server = ThreadingHTTPServer((host, port), Handler)
    if crm._database_mode() == "local":
        crm.init_local_database()
        os.environ.setdefault("COOKIE_SECURE", "false")
        crm.recover_interrupted_tasks()
        crm.worker.start()
    elif crm._database_mode() == "supabase":
        crm.init_supabase_database()
        crm.recover_interrupted_tasks()
        crm.worker.start()
    mode = crm._database_mode()
    collector = os.getenv("LOCAL_AGENT_MODE", "mock" if mode == "local" else "live").strip().lower()
    print(f"外贸线索 CRM 已启动: http://{host}:{port}（数据库：{mode}，采集器：{collector}）")
    if mode == "local":
        print("本地管理员账号：admin / ChangeMe123!；本地模拟数据仅用于流程验证，非真实企业线索。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        crm.worker.stop()
        server.server_close()


if __name__ == "__main__":
    main()
