import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import requests

import crm
from app import Handler
from lead_agent import Lead


def make_lead(company: str, domain: str, phone: str, query: str = "", **overrides) -> Lead:
    return Lead(
        company_name=company,
        phone_raw=phone,
        phone_normalized=phone,
        website=f"https://{domain}",
        website_domain=domain,
        industry="照明",
        discovery_channel="brave_search",
        discovery_source_url=f"https://{domain}/about",
        contact_source_url=f"https://{domain}/contact",
        business_evidence="测试证据",
        qualification_status="通过",
        qualification_reason="测试",
        source_query=query,
        collected_at="2026-10-29T00:00:00+00:00",
        updated_at="2026-10-29T00:00:00+00:00",
        **overrides,
    )


def collect_result(leads, queries=None):
    queries = queries or ["测试查询 有限公司 官网"]
    return leads, {
        "search_queries": queries,
        "search_results": 1,
        "pages_fetched": 1,
        "qualified_count": 1,
        "contactable_count": len(leads),
        "reject_reasons": {},
        "fetched_domains": [lead.website_domain for lead in leads],
        "query_yields": {queries[0]: len(leads)},
    }


class LocalCrmFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "CRM_SQLITE_PATH": str(Path(self.temp_dir.name) / "crm.sqlite3"),
            "ADMIN_USERNAME": "admin",
            "ADMIN_PASSWORD": "TestPassword123!",
            "LOCAL_AGENT_MODE": "mock",
            "AI_ENABLED": "0",
            "COOKIE_SECURE": "false",
            "CRM_AUTO_RETRY_MINUTES": "30",
        })
        self.env.start()
        os.environ.pop("SUPABASE_DB_URL", None)
        crm.init_database()
        self.worker = crm.TaskWorker(poll_seconds=0.02)
        self.worker.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = requests.Session()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.worker.stop()
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        self.env.stop()
        self.temp_dir.cleanup()

    def login(self, username="admin", password="TestPassword123!") -> requests.Session:
        session = requests.Session()
        response = session.post(self.base_url + "/api/auth/login", json={
            "username": username, "password": password,
        }, timeout=5)
        self.assertEqual(response.status_code, 200, response.text)
        self.client = session
        return session

    def create_task(self, **overrides):
        payload = {"name": "测试任务", "keyword": "照明", "target_count": 2}
        payload.update(overrides)
        response = self.client.post(self.base_url + "/api/tasks", json=payload, timeout=5)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["item"]

    def wait_task(self, task_id: str, states=("completed", "failed", "cancelled"), timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = self.client.get(self.base_url + "/api/tasks", timeout=5)
            task = next(item for item in response.json()["items"] if item["id"] == task_id)
            if task["status"] in states:
                return task
            time.sleep(0.03)
        self.fail("任务未在测试期限内结束")

    def test_admin_runs_mock_task_and_employee_can_view_leads(self):
        session = self.login()
        task = self.create_task(target_count=3)
        self.assertEqual(session.post(self.base_url + f"/api/tasks/{task['id']}/start", json={}, timeout=5).status_code, 202)
        task = self.wait_task(task["id"])
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["progress_count"], 3)

        leads = session.get(self.base_url + "/api/leads", timeout=5).json()
        self.assertEqual(leads["total"], 3)
        page = session.get(self.base_url + "/api/leads?page=2&page_size=2", timeout=5).json()
        self.assertEqual((page["page"], page["page_size"], page["total"], page["total_pages"]), (2, 2, 3, 2))
        self.assertEqual(len(page["items"]), 1)

        exported = session.get(self.base_url + "/api/leads/export?format=csv", timeout=30)
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertIn("线索 ID", exported.content.decode("utf-8-sig"))

        employee = session.post(self.base_url + "/api/staff", json={"username": "sales01", "password": "123456"}, timeout=5)
        self.assertEqual(employee.status_code, 201, employee.text)
        staff = self.login("sales01", "123456")
        self.assertEqual(staff.get(self.base_url + "/api/tasks", timeout=5).status_code, 403)
        self.assertEqual(staff.get(self.base_url + "/api/staff", timeout=5).status_code, 403)
        self.assertEqual(staff.get(self.base_url + "/api/leads", timeout=5).json()["total"], 3)

    def test_lead_requires_valid_phone_and_employee_cannot_delete(self):
        session = self.login()
        missing_phone = session.post(self.base_url + "/api/leads", json={
            "company_name": "无电话企业", "website": "https://no-phone.example",
        }, timeout=5)
        self.assertEqual(missing_phone.status_code, 400)

        created = session.post(self.base_url + "/api/leads", json={
            "company_name": "删除权限测试有限公司", "phone_raw": "0755-12345678",
            "website": "https://delete-permission.example",
        }, timeout=5)
        self.assertEqual(created.status_code, 201, created.text)
        lead_id = created.json()["item"]["id"]

        session.post(self.base_url + "/api/staff", json={"username": "delete-check", "password": "123456"}, timeout=5)
        staff = self.login("delete-check", "123456")
        updated = staff.patch(self.base_url + f"/api/leads/{lead_id}", json={
            "contact_status": "已联系", "contact_result": "号码无效", "contact_note": "无人接听",
        }, timeout=5)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["item"]["contact_note"], "无人接听")
        self.assertEqual(staff.delete(self.base_url + f"/api/leads/{lead_id}", timeout=5).status_code, 403)
        self.assertEqual(session.delete(self.base_url + f"/api/leads/{lead_id}", timeout=5).status_code, 200)

        stats = session.get(self.base_url + "/api/stats", timeout=5).json()
        self.assertEqual(stats["total"], 0)

    def test_nul_bytes_are_stripped_before_storage(self):
        session = self.login()
        created = session.post(self.base_url + "/api/leads", json={
            "company_name": "测试\u0000企业有限公司", "phone_raw": "13800138000",
            "website": "https://nul.example", "business_evidence": "证据\u0000内容",
        }, timeout=5)
        self.assertEqual(created.status_code, 201, created.text)
        item = created.json()["item"]
        self.assertEqual(item["company_name"], "测试企业有限公司")
        self.assertEqual(item["business_evidence"], "证据内容")

    def test_export_import_updates_current_result_without_duplicates(self):
        session = self.login()
        created = session.post(self.base_url + "/api/leads", json={
            "company_name": "回填测试有限公司", "phone_raw": "13800138000",
            "website": "https://feedback.example", "discovery_channel": "brave_search",
        }, timeout=5).json()["item"]

        exported = session.get(self.base_url + "/api/leads/export?format=csv", timeout=30)
        self.assertIn(created["id"], exported.content.decode("utf-8-sig"))

        updated = session.post(self.base_url + "/api/leads/import", json={"rows": [{
            "线索 ID": created["id"], "联系结果": "有需求", "联系备注": "下周回访",
        }]}, timeout=5)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["updated"], 1)
        lead = session.get(self.base_url + "/api/leads", timeout=5).json()["items"][0]
        self.assertEqual((lead["contact_status"], lead["contact_result"], lead["contact_note"]), ("已联系", "有需求", "下周回访"))

        unmatched = session.post(self.base_url + "/api/leads/import", json={"rows": [{
            "联系电话": "13900000000", "联系结果": "无需求",
        }]}, timeout=5)
        self.assertEqual(unmatched.json()["unmatched"], 1)
        self.assertEqual(session.get(self.base_url + "/api/leads", timeout=5).json()["total"], 1)

        custom = session.post(self.base_url + "/api/leads/import", json={"rows": [{
            "线索 ID": created["id"], "联系结果": "已加微信",
        }]}, timeout=5)
        self.assertEqual(custom.json()["updated"], 1)
        lead = session.get(self.base_url + "/api/leads", timeout=5).json()["items"][0]
        self.assertEqual(lead["contact_result_custom"], "已加微信")

    def test_task_runs_keep_keyword_snapshot_and_counts(self):
        session = self.login()
        task = self.create_task(name="关键词快照", keyword="泛行业关键词 A", target_count=2)
        session.post(self.base_url + f"/api/tasks/{task['id']}/start", json={}, timeout=5)
        first = self.wait_task(task["id"])
        self.assertEqual(first["status"], "completed", first)

        edited = session.patch(self.base_url + f"/api/tasks/{task['id']}", json={
            "keyword": "泛行业关键词 B", "target_count": 4,
        }, timeout=5)
        self.assertEqual(edited.status_code, 200, edited.text)
        session.post(self.base_url + f"/api/tasks/{task['id']}/start", json={}, timeout=5)
        second = self.wait_task(task["id"])
        self.assertEqual(second["progress_count"], 4, second)

        runs = session.get(self.base_url + f"/api/tasks/{task['id']}/runs", timeout=5).json()["items"]
        self.assertEqual(len(runs), 2)
        self.assertEqual({run["keyword"] for run in runs}, {"泛行业关键词 A", "泛行业关键词 B"})
        self.assertTrue(all(run["status"] == "completed" for run in runs))
        # 目标任务按累计口径：第一次 2 条后，第二次只补剩余 2 条
        self.assertEqual({run["keyword"]: run["inserted_count"] for run in runs}, {
            "泛行业关键词 A": 2, "泛行业关键词 B": 2,
        })

    def test_same_keyword_tasks_share_query_frontier_without_repeating(self):
        session = self.login()
        first = self.create_task(name="A", keyword="进出口贸易", target_count=6)
        session.post(self.base_url + f"/api/tasks/{first['id']}/start", json={}, timeout=5)
        self.wait_task(first["id"])
        second = self.create_task(name="B", keyword="进出口贸易", target_count=6)
        session.post(self.base_url + f"/api/tasks/{second['id']}/start", json={}, timeout=5)
        self.wait_task(second["id"])

        run_a = session.get(self.base_url + f"/api/tasks/{first['id']}/runs", timeout=5).json()["items"][0]
        run_b = session.get(self.base_url + f"/api/tasks/{second['id']}/runs", timeout=5).json()["items"][0]
        queries_a = set(__import__("json").loads(run_a["search_queries"]))
        queries_b = set(__import__("json").loads(run_b["search_queries"]))
        self.assertTrue(queries_a and queries_b)
        self.assertFalse(queries_a & queries_b)

    def test_repeated_existing_domain_stops_after_empty_round_limit(self):
        session = self.login()
        session.post(self.base_url + "/api/leads", json={
            "company_name": "已存在企业有限公司", "phone_raw": "13800138000",
            "website": "https://repeat.example",
        }, timeout=5)
        task = self.create_task(target_count=1)
        repeated = make_lead("重复企业有限公司", "repeat.example", "13800138000")
        with patch.dict(os.environ, {"CRM_MAX_EMPTY_ROUNDS": "3"}), \
                patch.object(crm, "collect_for_queries", return_value=collect_result([repeated])) as collect:
            session.post(self.base_url + f"/api/tasks/{task['id']}/start", json={}, timeout=5)
            result = self.wait_task(task["id"])
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("连续 3 轮没有新增线索", result["error_message"])
        self.assertEqual(collect.call_count, 3)

    def test_balance_error_fails_without_retry_loop(self):
        session = self.login()
        task = self.create_task(target_count=1)
        with patch.object(crm, "collect_for_queries", side_effect=RuntimeError("Insufficient account balance")) as collect:
            session.post(self.base_url + f"/api/tasks/{task['id']}/start", json={}, timeout=5)
            result = self.wait_task(task["id"])
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("余额不足", result["error_message"])
        self.assertEqual(collect.call_count, 1)

    def test_auto_task_queues_once_per_day_and_records_run_date(self):
        session = self.login()
        task = self.create_task(target_count=1, daily_target=1, auto_run=1)
        self.assertEqual(task["daily_target"], 1)
        self.assertEqual(task["auto_run"], 1)
        self.worker.stop()

        scheduler = crm.TaskWorker()
        scheduler._last_schedule_check = 0
        scheduler._schedule()
        queued = crm.get_task(task["id"])
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(queued["target_count"], 1)

        self.worker.start()
        session.post(self.base_url + f"/api/tasks/{task['id']}/start", json={}, timeout=5)
        done = self.wait_task(task["id"])
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["last_run_date"], crm._today())


if __name__ == "__main__":
    unittest.main()
