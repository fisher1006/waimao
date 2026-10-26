import os
import unittest
from unittest.mock import patch

import crm


class SupabaseOwnAuthTests(unittest.TestCase):
    def test_task_lead_save_splits_new_insert_and_existing_update(self):
        existing = {
            "id": "existing-id", "website_domain": "old.example",
            "business_email": "old@example.com", "phone": "010-1234", "task_id": "old-task",
        }
        calls = []

        def fake_db(method, resource, *, query=None, body=None, prefer_return=False, resolution=""):
            calls.append({"method": method, "resource": resource, "query": query or {}, "body": body,
                          "resolution": resolution})
            if resource == "leads" and method == "GET":
                return [existing] if query.get("website_domain") == "eq.old.example" else []
            if resource == "leads" and method in {"PATCH", "POST"}:
                return []
            raise AssertionError(f"unexpected fake database operation: {method} {resource}")

        payload = [
            {"id": "new-id", "task_id": "new-task", "company_name": "旧域名更新", "website": "https://old.example",
             "website_domain": "old.example", "business_email": "", "phone": "",
             "summary": "summary", "source_url": "https://old.example/about", "industry": "照明",
             "collected_at": "2026-10-26T00:00:00+00:00"},
            {"id": "fresh-id", "task_id": "new-task", "company_name": "新域名", "website": "https://fresh.example",
             "website_domain": "fresh.example", "business_email": "fresh@example.com", "phone": "",
             "summary": "summary", "source_url": "https://fresh.example/about", "industry": "照明",
             "collected_at": "2026-10-26T00:00:00+00:00"},
        ]
        with patch.object(crm, "_db", side_effect=fake_db):
            crm._save_task_leads("new-task", payload)

        patch_calls = [call for call in calls if call["method"] == "PATCH"]
        self.assertEqual(len(patch_calls), 1)
        self.assertEqual(patch_calls[0]["query"], {"id": "eq.existing-id"})
        self.assertNotIn("id", patch_calls[0]["body"])
        self.assertNotIn("task_id", patch_calls[0]["body"])
        self.assertEqual(patch_calls[0]["body"]["business_email"], "old@example.com")
        self.assertEqual(patch_calls[0]["body"]["phone"], "010-1234")

        post_calls = [call for call in calls if call["method"] == "POST"]
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(len(post_calls[0]["body"]), 1)
        self.assertEqual(post_calls[0]["body"][0]["website_domain"], "fresh.example")
        self.assertEqual(len({frozenset(item) for item in post_calls[0]["body"]}), 1)

    def test_supabase_mode_uses_username_password_and_database_sessions(self):
        state = {"profiles": [], "sessions": []}
        calls = []

        def fake_db(method, resource, *, query=None, body=None, prefer_return=False, resolution=""):
            calls.append((method, resource))
            query = query or {}
            if resource == "profiles" and method == "GET":
                rows = list(state["profiles"])
                for key, expression in query.items():
                    if key in {"select", "limit", "order"}:
                        continue
                    if expression.startswith("eq."):
                        rows = [row for row in rows if str(row.get(key)) == expression[3:]]
                return rows[: int(query.get("limit", "500"))]
            if resource == "profiles" and method == "POST":
                state["profiles"].append(dict(body))
                return [dict(body)]
            if resource == "profiles" and method == "PATCH":
                rows = list(state["profiles"])
                for key, expression in query.items():
                    if key in {"select", "limit", "order"}:
                        continue
                    if expression.startswith("eq."):
                        rows = [row for row in rows if str(row.get(key)) == expression[3:]]
                for row in rows:
                    row.update(body)
                return rows if prefer_return else None
            if resource == "profiles" and method == "DELETE":
                for key, expression in query.items():
                    if expression.startswith("eq."):
                        state["profiles"] = [
                            row for row in state["profiles"] if str(row.get(key)) != expression[3:]
                        ]
                return None
            if resource == "sessions" and method == "GET":
                rows = list(state["sessions"])
                for key, expression in query.items():
                    if key in {"select", "limit", "order"}:
                        continue
                    if expression.startswith("eq."):
                        rows = [row for row in rows if str(row.get(key)) == expression[3:]]
                return rows[: int(query.get("limit", "500"))]
            if resource == "sessions" and method == "POST":
                state["sessions"].append(dict(body))
                return [dict(body)]
            if resource == "sessions" and method == "DELETE":
                for key, expression in query.items():
                    if expression.startswith("eq."):
                        state["sessions"] = [
                            row for row in state["sessions"] if str(row.get(key)) != expression[3:]
                        ]
                return None
            if resource in {"tasks", "leads"} and method == "PATCH":
                return None
            raise AssertionError(f"unexpected fake database operation: {method} {resource}")

        with patch.dict(os.environ, {
            "CRM_DATABASE": "supabase",
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SECRET_KEY": "sb_secret_test",
            "SUPABASE_ADMIN_USERNAME": "admin",
            "SUPABASE_ADMIN_PASSWORD": "123456",
        }, clear=False), patch.object(crm, "_db", side_effect=fake_db):
            crm.init_supabase_database()
            admin_session = crm.login("admin", "123456")
            self.assertEqual(crm.get_user(admin_session["access_token"])["crm_role"], "admin")

            employee = crm.create_staff("sales01", "123456")
            self.assertEqual(employee["username"], "sales01")
            employee_session = crm.login("sales01", "123456")
            self.assertEqual(crm.get_user(employee_session["access_token"])["username"], "sales01")

            refreshed = crm.refresh_session(employee_session["refresh_token"])
            with self.assertRaises(crm.CRMError):
                crm.get_user(employee_session["access_token"])
            self.assertEqual(crm.get_user(refreshed["access_token"])["username"], "sales01")
            crm.revoke_session(access_token=refreshed["access_token"])
            with self.assertRaises(crm.CRMError):
                crm.get_user(refreshed["access_token"])

            employee_session = crm.login("sales01", "123456")
            crm.update_staff(employee["id"], active=False)
            self.assertFalse(any(row["user_id"] == employee["id"] for row in state["sessions"]))
            with self.assertRaises(crm.CRMError):
                crm.get_user(employee_session["access_token"])
            with self.assertRaises(crm.CRMError):
                crm.login("sales01", "123456")

            crm.update_staff(employee["id"], active=True)
            employee_session = crm.login("sales01", "123456")
            crm.update_staff(employee["id"], password="newpass123")
            self.assertFalse(any(row["user_id"] == employee["id"] for row in state["sessions"]))
            with self.assertRaises(crm.CRMError):
                crm.get_user(employee_session["access_token"])
            with self.assertRaises(crm.CRMError):
                crm.login("sales01", "123456")
            employee_session = crm.login("sales01", "newpass123")

            self.assertTrue(any(row["user_id"] == employee["id"] for row in state["profiles"]))
            final_session = crm.login("sales01", "newpass123")
            self.assertEqual(crm.get_user(final_session["access_token"])["username"], "sales01")
            crm.delete_staff(employee["id"])
            self.assertFalse(any(row["user_id"] == employee["id"] for row in state["profiles"]))
            with self.assertRaises(crm.CRMError):
                crm.login("sales01", "newpass123")

        self.assertTrue(calls)
        self.assertTrue(all(resource in {"profiles", "sessions", "tasks", "leads"}
                            for _, resource in calls))


if __name__ == "__main__":
    unittest.main()
