import os
import unittest
from unittest.mock import patch

import crm


class SupabaseOwnAuthTests(unittest.TestCase):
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

        self.assertTrue(calls)
        self.assertTrue(all(resource in {"profiles", "sessions"} for _, resource in calls))


if __name__ == "__main__":
    unittest.main()
