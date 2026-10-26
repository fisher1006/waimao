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


class LocalCrmFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "CRM_DATABASE": "local",
            "CRM_SQLITE_PATH": str(Path(self.temp_dir.name) / "crm.sqlite3"),
            "LOCAL_ADMIN_USERNAME": "admin",
            "LOCAL_ADMIN_PASSWORD": "TestPassword123!",
            "LOCAL_AGENT_MODE": "mock",
            "COOKIE_SECURE": "false",
        })
        self.env.start()
        crm.init_local_database()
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

    def test_admin_runs_task_employee_updates_lead_and_session_is_revoked(self):
        login = self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5)
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json()["user"]["role"], "admin")

        created = self.client.post(self.base_url + "/api/tasks", json={
            "name": "照明线索", "keyword": "照明出口", "target_count": 3,
        }, timeout=5)
        self.assertEqual(created.status_code, 201, created.text)
        task = created.json()["item"]
        started = self.client.post(self.base_url + f"/api/tasks/{task['id']}/start", json={}, timeout=5)
        self.assertEqual(started.status_code, 202, started.text)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            tasks = self.client.get(self.base_url + "/api/tasks", timeout=5).json()["items"]
            task = next(item for item in tasks if item["id"] == task["id"])
            if task["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.03)
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["progress_count"], 3)

        leads_response = self.client.get(self.base_url + "/api/leads", timeout=5)
        self.assertEqual(leads_response.status_code, 200, leads_response.text)
        leads = leads_response.json()["items"]
        self.assertEqual(len(leads), 3)
        self.assertTrue(all(lead["website"].endswith(".example") for lead in leads))

        page = self.client.get(self.base_url + "/api/leads?page=2&page_size=2", timeout=5)
        self.assertEqual(page.status_code, 200, page.text)
        page_data = page.json()
        self.assertEqual((page_data["page"], page_data["page_size"], page_data["total"], page_data["total_pages"]), (2, 2, 3, 2))
        self.assertEqual(len(page_data["items"]), 1)
        exported = self.client.get(self.base_url + "/api/leads/export?q=照明", timeout=30)
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertIn("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", exported.headers["Content-Type"])
        self.assertTrue(exported.content.startswith(b"PK"))

        employee = self.client.post(self.base_url + "/api/staff", json={
            "username": "sales01", "password": "123456",
        }, timeout=5)
        self.assertEqual(employee.status_code, 201, employee.text)
        staff_list = self.client.get(self.base_url + "/api/staff", timeout=5)
        self.assertEqual(staff_list.status_code, 200, staff_list.text)
        self.assertEqual([item["username"] for item in staff_list.json()["items"]], ["sales01"])
        staff_client = requests.Session()
        staff_login = staff_client.post(self.base_url + "/api/auth/login", json={
            "username": "sales01", "password": "123456",
        }, timeout=5)
        self.assertEqual(staff_login.status_code, 200, staff_login.text)
        self.assertEqual(staff_client.get(self.base_url + "/api/tasks", timeout=5).status_code, 403)
        self.assertEqual(staff_client.get(self.base_url + "/api/staff", timeout=5).status_code, 403)

        lead = leads[0]
        updated = staff_client.patch(self.base_url + f"/api/leads/{lead['id']}", json={
            "status": "已联系", "result": "无效", "reason": "无人接听",
        }, timeout=5)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["item"]["reason"], "无人接听")
        self.assertEqual(staff_client.delete(self.base_url + f"/api/leads/{lead['id']}", timeout=5).status_code, 403)
        stats = staff_client.get(self.base_url + "/api/stats", timeout=5).json()
        self.assertEqual((stats["total"], stats["contacted"], stats["invalid"]), (3, 1, 1))

        staff_id = staff_list.json()["items"][0]["id"]
        disabled = self.client.patch(self.base_url + f"/api/staff/{staff_id}", json={
            "active": False,
        }, timeout=5)
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(staff_client.get(self.base_url + "/api/auth/session", timeout=5).status_code, 401)
        self.assertEqual(staff_client.post(self.base_url + "/api/auth/login", json={
            "username": "sales01", "password": "123456",
        }, timeout=5).status_code, 401)

        enabled = self.client.patch(self.base_url + f"/api/staff/{staff_id}", json={
            "active": True,
        }, timeout=5)
        self.assertEqual(enabled.status_code, 200, enabled.text)
        staff_login = staff_client.post(self.base_url + "/api/auth/login", json={
            "username": "sales01", "password": "123456",
        }, timeout=5)
        self.assertEqual(staff_login.status_code, 200, staff_login.text)
        changed = self.client.patch(self.base_url + f"/api/staff/{staff_id}", json={
            "password": "newpass123",
        }, timeout=5)
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(staff_client.get(self.base_url + "/api/auth/session", timeout=5).status_code, 401)
        self.assertEqual(staff_client.post(self.base_url + "/api/auth/login", json={
            "username": "sales01", "password": "123456",
        }, timeout=5).status_code, 401)
        new_staff_login = staff_client.post(self.base_url + "/api/auth/login", json={
            "username": "sales01", "password": "newpass123",
        }, timeout=5)
        self.assertEqual(new_staff_login.status_code, 200, new_staff_login.text)

        deleted = self.client.delete(self.base_url + f"/api/staff/{staff_id}", timeout=5)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(staff_client.post(self.base_url + "/api/auth/login", json={
            "username": "sales01", "password": "newpass123",
        }, timeout=5).status_code, 401)

        too_short = self.client.post(self.base_url + "/api/staff", json={
            "username": "short-password", "password": "12345",
        }, timeout=5)
        self.assertEqual(too_short.status_code, 400, too_short.text)

        self.assertEqual(self.client.post(self.base_url + "/api/auth/logout", json={}, timeout=5).status_code, 200)
        self.assertEqual(self.client.get(self.base_url + "/api/tasks", timeout=5).status_code, 401)

    def test_employee_cannot_delete_lead_but_admin_can(self):
        self.assertEqual(self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5).status_code, 200)
        created = self.client.post(self.base_url + "/api/leads", json={
            "company_name": "删除权限测试", "website": "https://delete-permission.example",
        }, timeout=5)
        self.assertEqual(created.status_code, 201, created.text)
        lead_id = created.json()["item"]["id"]

        employee = self.client.post(self.base_url + "/api/staff", json={
            "username": "delete-check", "password": "123456",
        }, timeout=5)
        self.assertEqual(employee.status_code, 201, employee.text)
        staff_client = requests.Session()
        self.assertEqual(staff_client.post(self.base_url + "/api/auth/login", json={
            "username": "delete-check", "password": "123456",
        }, timeout=5).status_code, 200)
        self.assertEqual(staff_client.delete(self.base_url + f"/api/leads/{lead_id}", timeout=5).status_code, 403)
        self.assertEqual(self.client.delete(self.base_url + f"/api/leads/{lead_id}", timeout=5).status_code, 200)
        self.assertFalse(any(item["id"] == lead_id for item in self.client.get(
            self.base_url + "/api/leads", timeout=5
        ).json()["items"]))

    def test_task_progress_counts_only_newly_inserted_domains(self):
        login = self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5)
        self.assertEqual(login.status_code, 200, login.text)
        shared_domain_leads = [
            Lead(
                company=f"重复域名企业 {index}", website="https://same.example", location="",
                industry="照明", public_business_email="sales@same.example", public_business_phone="",
                score=20, score_reason="测试", evidence="测试", source_url="https://same.example/about",
                contact_source_url="", collected_at="2026-10-25T00:00:00+00:00",
            )
            for index in range(2)
        ]
        created = self.client.post(self.base_url + "/api/tasks", json={
            "name": "去重计数测试", "keyword": "照明", "target_count": 2,
        }, timeout=5)
        self.assertEqual(created.status_code, 201, created.text)
        task_id = created.json()["item"]["id"]
        with patch.object(crm.TaskWorker, "_mock_leads", return_value=shared_domain_leads):
            started = self.client.post(self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5)
            self.assertEqual(started.status_code, 202, started.text)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                response = self.client.get(self.base_url + "/api/tasks", timeout=5)
                task = next(item for item in response.json()["items"] if item["id"] == task_id)
                if task["status"] == "running" and task["progress_count"] == 1:
                    break
                time.sleep(0.03)
            self.assertEqual(task["status"], "running", task)
        self.assertEqual(task["progress_count"], 1)
        cancelled = self.client.post(self.base_url + f"/api/tasks/{task_id}/cancel", json={}, timeout=5)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            task = next(item for item in self.client.get(self.base_url + "/api/tasks", timeout=5).json()["items"] if item["id"] == task_id)
            if task["status"] == "cancelled":
                break
            time.sleep(0.03)
        self.assertEqual(task["status"], "cancelled", task)
        leads = self.client.get(self.base_url + "/api/leads", timeout=5).json()["items"]
        self.assertEqual(sum(item["website_domain"] == "same.example" for item in leads), 1)

    def test_each_task_run_keeps_keyword_snapshot_and_counts(self):
        login = self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5)
        self.assertEqual(login.status_code, 200, login.text)
        created = self.client.post(self.base_url + "/api/tasks", json={
            "name": "关键词快照测试", "keyword": "泛行业关键词 A", "target_count": 2,
        }, timeout=5)
        self.assertEqual(created.status_code, 201, created.text)
        task_id = created.json()["item"]["id"]

        def wait_for_terminal():
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                task = next(item for item in self.client.get(
                    self.base_url + "/api/tasks", timeout=5
                ).json()["items"] if item["id"] == task_id)
                if task["status"] in {"completed", "failed", "cancelled"}:
                    return task
                time.sleep(0.03)
            self.fail("任务未在测试期限内结束")

        self.assertEqual(self.client.post(
            self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5
        ).status_code, 202)
        first = wait_for_terminal()
        self.assertEqual(first["progress_count"], 2)

        edited = self.client.patch(self.base_url + f"/api/tasks/{task_id}", json={
            "keyword": "泛行业关键词 B", "target_count": 4,
        }, timeout=5)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.client.post(
            self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5
        ).status_code, 202)
        second = wait_for_terminal()
        self.assertEqual(second["progress_count"], 4)

        runs = self.client.get(self.base_url + f"/api/tasks/{task_id}/runs", timeout=5)
        self.assertEqual(runs.status_code, 200, runs.text)
        records = runs.json()["items"]
        self.assertEqual(len(records), 2)
        self.assertEqual({record["keyword"] for record in records}, {
            "泛行业关键词 A", "泛行业关键词 B",
        })
        self.assertTrue(all(record["status"] == "completed" for record in records))
        inserted_by_keyword = {record["keyword"]: record["inserted_count"] for record in records}
        self.assertEqual(inserted_by_keyword, {"泛行业关键词 A": 2, "泛行业关键词 B": 4})

    def test_historical_task_leads_do_not_count_as_current_run_insertions(self):
        self.assertEqual(self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5).status_code, 200)
        task_id = self.client.post(self.base_url + "/api/tasks", json={
            "name": "历史线索不计入本轮", "keyword": "工业照明", "target_count": 1,
        }, timeout=5).json()["item"]["id"]
        old = self.client.post(self.base_url + "/api/leads", json={
            "company_name": "历史企业", "website": "https://old-run.example",
        }, timeout=5)
        self.assertEqual(old.status_code, 201, old.text)
        crm._db("PATCH", "leads", query={"id": f"eq.{old.json()['item']['id']}"},
                body={"task_id": task_id})

        lead = Lead(
            company="本轮新企业", website="https://new-run.example", location="",
            industry="工业照明", public_business_email="sales@new-run.example",
            public_business_phone="", score=20, score_reason="测试", evidence="测试",
            source_url="https://new-run.example/about", contact_source_url="",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        with patch.dict(os.environ, {"LOCAL_AGENT_MODE": "live"}), patch.object(
            crm, "run_ai_lead_agent_detailed", return_value=(
                [lead], ["工业照明制造商"], "TEST_MODEL",
                {"search_results": 3, "pages_fetched": 2, "qualified": 1},
            ),
        ) as collect:
            started = self.client.post(self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5)
            self.assertEqual(started.status_code, 202, started.text)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                task = next(item for item in self.client.get(
                    self.base_url + "/api/tasks", timeout=5
                ).json()["items"] if item["id"] == task_id)
                if task["status"] in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(0.03)

        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["progress_count"], 1)
        self.assertEqual(collect.call_count, 1)
        run = self.client.get(self.base_url + f"/api/tasks/{task_id}/runs", timeout=5).json()["items"][0]
        self.assertEqual(run["inserted_count"], 1)
        self.assertEqual(run["search_queries"], ["工业照明制造商"])
        self.assertEqual(run["model"], "TEST_MODEL")
        self.assertEqual(run["search_results"], 3)

    def test_repeated_existing_domains_stop_after_empty_round_limit(self):
        self.assertEqual(self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5).status_code, 200)
        task_id = self.client.post(self.base_url + "/api/tasks", json={
            "name": "重复域名停止测试", "keyword": "工业照明", "target_count": 1,
        }, timeout=5).json()["item"]["id"]
        existing = self.client.post(self.base_url + "/api/leads", json={
            "company_name": "已存在企业", "website": "https://repeat.example",
        }, timeout=5)
        self.assertEqual(existing.status_code, 201, existing.text)

        lead = Lead(
            company="重复企业", website="https://repeat.example", location="",
            industry="工业照明", public_business_email="sales@repeat.example",
            public_business_phone="", score=20, score_reason="测试", evidence="测试",
            source_url="https://repeat.example/about", contact_source_url="",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        with patch.dict(os.environ, {"LOCAL_AGENT_MODE": "live", "CRM_MAX_EMPTY_ROUNDS": "3"}), patch.object(
            crm, "run_ai_lead_agent_detailed", return_value=(
                [lead], ["工业照明制造商"], "TEST_MODEL",
                {"search_results": 1, "pages_fetched": 1, "qualified": 1, "contactable": 1},
            ),
        ) as collect:
            started = self.client.post(self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5)
            self.assertEqual(started.status_code, 202, started.text)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                task = next(item for item in self.client.get(
                    self.base_url + "/api/tasks", timeout=5
                ).json()["items"] if item["id"] == task_id)
                if task["status"] in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(0.03)

        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["progress_count"], 0)
        self.assertIn("连续 3 轮没有新增线索", task["error_message"])
        self.assertIn("已存在 3 条", task["error_message"])
        self.assertIn("新增入库 0 条", task["error_message"])
        self.assertEqual(collect.call_count, 3)
        run = self.client.get(self.base_url + f"/api/tasks/{task_id}/runs", timeout=5).json()["items"][0]
        self.assertEqual(run["existing_count"], 3)
        self.assertEqual(run["inserted_count"], 0)
        self.assertEqual(run["contactable_count"], 3)

    def test_cancelled_run_does_not_block_immediate_retry(self):
        self.assertEqual(self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5).status_code, 200)
        task_id = self.client.post(self.base_url + "/api/tasks", json={
            "name": "取消后重跑", "keyword": "工业照明", "target_count": 1,
        }, timeout=5).json()["item"]["id"]

        entered_first_call = threading.Event()
        release_first_call = threading.Event()
        call_count = 0

        def collect(keyword, region, target_count):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                entered_first_call.set()
                self.assertTrue(release_first_call.wait(timeout=5))
                raise RuntimeError("旧运行已取消")
            now = "2026-10-26T00:00:00+00:00"
            lead = Lead(
                company="重跑企业", website="https://retry.example", location="",
                industry=keyword, public_business_email="sales@retry.example", public_business_phone="",
                score=10, score_reason="测试", evidence="测试", source_url="https://retry.example/about",
                contact_source_url="", collected_at=now,
            )
            return [lead], [], "TEST_MODEL", {"search_results": 1, "pages_fetched": 1, "qualified": 1}

        with patch.dict(os.environ, {"LOCAL_AGENT_MODE": "live"}), patch.object(
            crm, "run_ai_lead_agent_detailed", side_effect=collect
        ):
            started = self.client.post(self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5)
            self.assertEqual(started.status_code, 202, started.text)
            self.assertTrue(entered_first_call.wait(timeout=5))
            cancelled = self.client.post(
                self.base_url + f"/api/tasks/{task_id}/cancel", json={}, timeout=5
            )
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            restarted = self.client.post(
                self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5
            )
            self.assertEqual(restarted.status_code, 202, restarted.text)
            release_first_call.set()

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                task = next(item for item in self.client.get(
                    self.base_url + "/api/tasks", timeout=5
                ).json()["items"] if item["id"] == task_id)
                if task["status"] in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(0.03)

        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(call_count, 2)
        runs = self.client.get(self.base_url + f"/api/tasks/{task_id}/runs", timeout=5).json()["items"]
        self.assertEqual({run["status"] for run in runs}, {"cancelled", "completed"})

    def test_insufficient_provider_balance_fails_without_retry_loop(self):
        self.assertEqual(self.client.post(self.base_url + "/api/auth/login", json={
            "username": "admin", "password": "TestPassword123!",
        }, timeout=5).status_code, 200)
        task_id = self.client.post(self.base_url + "/api/tasks", json={
            "name": "余额错误停止重试", "keyword": "工业照明", "target_count": 1,
        }, timeout=5).json()["item"]["id"]
        with patch.dict(os.environ, {"LOCAL_AGENT_MODE": "live"}), patch.object(
            crm, "run_ai_lead_agent_detailed", side_effect=RuntimeError("Insufficient account balance")
        ) as collect:
            self.assertEqual(self.client.post(
                self.base_url + f"/api/tasks/{task_id}/start", json={}, timeout=5
            ).status_code, 202)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                task = next(item for item in self.client.get(
                    self.base_url + "/api/tasks", timeout=5
                ).json()["items"] if item["id"] == task_id)
                if task["status"] in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(0.03)

        self.assertEqual(task["status"], "failed", task)
        self.assertIn("余额不足", task["error_message"])
        self.assertEqual(collect.call_count, 1)
        run = self.client.get(self.base_url + f"/api/tasks/{task_id}/runs", timeout=5).json()["items"][0]
        self.assertEqual(run["status"], "failed")


if __name__ == "__main__":
    unittest.main()
