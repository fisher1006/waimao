import unittest
import zipfile

from lead_agent import (
    Lead,
    export_csv,
    export_xlsx,
    normalize_phone,
    parse_import_bytes,
    phone_candidates,
    plan_queries,
    qualify_text,
    validate_phone,
    _company_name,
    _copyright_name,
)


class LeadAgentTests(unittest.TestCase):
    def test_normalize_phone_strips_country_and_format_characters(self):
        self.assertEqual(normalize_phone("+86 138-0013-8000"), "13800138000")
        self.assertEqual(normalize_phone("0086 755 1234 5678"), "075512345678")
        self.assertEqual(normalize_phone("0755-1234 5678"), "075512345678")
        self.assertEqual(normalize_phone("(0769) 8888 6666"), "076988886666")

    def test_validate_phone_accepts_mobile_landline_and_400(self):
        self.assertEqual(validate_phone("13800138000"), "格式通过")
        self.assertEqual(validate_phone("075512345678"), "格式通过")
        self.assertEqual(validate_phone("4008566078"), "格式通过")
        self.assertEqual(validate_phone("12345"), "格式不通过")
        self.assertEqual(validate_phone(""), "格式不通过")

    def test_phone_candidates_deduplicates_and_filters_invalid(self):
        text = "电话 0755-12345678，手机 13800138000，传真 0755-12345678，编号 12345678"
        values = phone_candidates(text)
        self.assertIn("0755-12345678", values)
        self.assertIn("13800138000", values)
        self.assertEqual(len([value for value in values if normalize_phone(value) == "075512345678"]), 1)

    def test_qualify_text_accepts_export_and_manufacturing_signals(self):
        status, reason = qualify_text("本公司产品出口欧洲，年出口额两千万", "外贸")
        self.assertEqual(status, "通过")
        self.assertIn("出口", reason)

        status, reason = qualify_text("专业生产五金冲压件，支持来图定制", "")
        self.assertEqual(status, "通过")
        self.assertIn("生产", reason)

    def test_qualify_text_excludes_peer_service_providers(self):
        status, reason = qualify_text("我司提供国际物流、报关和货运代理服务", "外贸")
        self.assertEqual(status, "排除")
        self.assertIn("同行", reason)

    def test_qualify_text_marks_unrelated_pages_as_pending(self):
        status, _ = qualify_text("公司简介：我们是一家专注本地餐饮的企业", "外贸")
        self.assertEqual(status, "待判断")

    def test_company_name_prefers_legal_name_segment_in_title(self):
        self.assertEqual(
            _company_name("CNC加工-精密零件-东莞市盛浩五金科技有限公司"),
            "东莞市盛浩五金科技有限公司",
        )
        self.assertEqual(_company_name("首页 - 深圳市华联欧国际贸易有限公司 - 官方网站"), "深圳市华联欧国际贸易有限公司")
        self.assertEqual(_company_name("最新深圳市地区玩具厂"), "")

    def test_company_name_falls_back_to_copyright_owner(self):
        text = "首页 产品中心 联系我们 版权所有 © 2019 深圳市新能塑胶制品有限公司 粤ICP备123号"
        self.assertEqual(_copyright_name(text), "深圳市新能塑胶制品有限公司")

    def test_plan_queries_is_deterministic_per_round_and_varies_across_rounds(self):
        first = plan_queries("外贸", "深圳", 0, 4)
        again = plan_queries("外贸", "深圳", 0, 4)
        other = plan_queries("外贸", "深圳", 1, 4)
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)
        self.assertEqual(len(first), 4)
        self.assertTrue(all("深圳" in query for query in first))

    def test_plan_queries_respects_explicit_region(self):
        queries = plan_queries("家具", "佛山", 2, 3)
        self.assertTrue(all(query.startswith("佛山") for query in queries))

    def test_export_csv_contains_stable_lead_id(self):
        lead = Lead(
            company_name="测试企业有限公司", phone_raw="0755-12345678",
            phone_normalized="075512345678", website="https://example.com",
            discovery_channel="brave_search", collected_at="2026-10-28T00:00:00+00:00",
            updated_at="2026-10-28T00:00:00+00:00", id="lead-1",
        )
        data = export_csv([lead]).decode("utf-8-sig")
        self.assertIn("线索 ID", data)
        self.assertIn("lead-1", data)
        self.assertIn("测试企业有限公司", data)

    def test_export_xlsx_is_a_valid_workbook(self):
        lead = Lead(company_name="导出企业", phone_raw="13800138000", phone_normalized="13800138000")
        path = export_xlsx([lead.to_dict()], "测试", "全国")
        try:
            with zipfile.ZipFile(path) as archive:
                self.assertIn("xl/workbook.xml", archive.namelist())
        finally:
            path.unlink(missing_ok=True)

    def test_parse_import_csv_accepts_chinese_headers(self):
        payload = "线索 ID,联系电话,联系结果,联系备注\nlead-1,13800138000,有需求,下周回访\n".encode("utf-8-sig")
        rows = parse_import_bytes("feedback.csv", payload)
        self.assertEqual(rows[0]["线索 ID"], "lead-1")
        self.assertEqual(rows[0]["联系结果"], "有需求")

    def test_parse_import_rejects_unsupported_format(self):
        with self.assertRaises(ValueError):
            parse_import_bytes("feedback.txt", b"hello")


if __name__ == "__main__":
    unittest.main()
