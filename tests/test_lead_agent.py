import importlib.util
import os
import re
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from io import BytesIO
from unittest.mock import patch

import requests

from lead_agent import Lead, PageParser, _call_model_json, _extract_contacts, _plan_search_queries, _qualify_leads, _score, _select_contact_links, export_xlsx, load_dotenv, normalize_url


class LeadAgentTests(unittest.TestCase):
    def test_extracts_title_and_role_based_contacts(self):
        parser = PageParser()
        parser.feed("<title>Example Export Manufacturer</title><a href='mailto:sales@example.com'>Sales</a><a href='mailto:alice@example.com'>Alice</a><a href='tel:+861234567890'>Call</a>")
        email, phone = _extract_contacts(parser, "Office Phone: +86 1234 567 890")
        self.assertEqual(email, "sales@example.com")
        self.assertEqual(phone, "+861234567890")

    def test_extracts_chinese_contact_labels_and_body_email(self):
        parser = PageParser()
        parser.feed("<title>Example Trading</title>")
        email, phone = _extract_contacts(
            parser,
            "地址：杭州市上城区；联系电话：+86 20 1234 5678；邮箱：sales@example.com",
        )
        self.assertEqual(email, "sales@example.com")
        self.assertEqual(phone, "+862012345678")

    def test_contact_link_selection_is_model_driven_but_index_bounded(self):
        parser = PageParser()
        parser.feed("""
            <a href='/news'>新闻</a>
            <a href='/reach'>客户服务</a>
            <a href='/contact'>联系我们</a>
        """)
        with patch("lead_agent._call_model_json", return_value={"contact_link_indexes": [0, 99, "1"]}):
            selected = _select_contact_links(parser, "https://example.com/")
        self.assertEqual(selected, ["https://example.com/contact"])

    def test_score_requires_industry_or_export_signal(self):
        score, reason, evidence = _score("照明灯具制造，出口到欧洲", "照明出口企业", "照明")
        self.assertGreaterEqual(score, 20)
        self.assertIn("照明", reason)
        self.assertIn("出口到欧洲", evidence)

    def test_rejects_non_http_and_nonstandard_port(self):
        self.assertIsNone(normalize_url("file:///etc/passwd"))
        self.assertIsNone(normalize_url("https://example.com:8443"))

    def test_ai_evidence_must_be_verbatim_from_page(self):
        lead = Lead(
            company="Example Lighting", website="https://example.com", location="待核实",
            industry="照明", public_business_email="sales@example.com", public_business_phone="",
            score=25, score_reason="规则候选", evidence="LED lighting manufacturer exporting to Europe",
            source_url="https://example.com/about", contact_source_url="https://example.com/contact",
            collected_at="2026-10-25T00:00:00+00:00",
        )
        with patch("lead_agent._call_model_json", return_value={"items": [
            {"index": 0, "qualified": True, "export_signal": True, "score": 88, "industry": "LED lighting", "reason": "Has export activity", "evidence_quotes": ["exporting to Europe"]},
            {"index": 0, "qualified": True, "export_signal": True, "score": 99, "reason": "Invented claim", "evidence_quotes": ["ships 500 containers every month"]},
        ]}):
            results = _qualify_leads([lead], "照明", "")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].score, 88)
        self.assertEqual(results[0].evidence, "exporting to Europe")

    def test_search_planner_receives_specific_business_query_constraints(self):
        with patch("lead_agent._call_model_json", return_value={"queries": [
            "汽配 制造商 出口 官网",
            "汽配 外销 海外市场 联系我们",
            "auto parts manufacturer supplier export official website contact",
        ]}) as call_model:
            queries = _plan_search_queries("汽配", "广东")

        self.assertEqual(len(queries), 3)
        prompt, payload = call_model.call_args.args
        self.assertIn("制造商、工厂、供应商或品牌官网", prompt)
        self.assertIn("不要只生成‘外贸进出口’", prompt)
        self.assertEqual(payload["target_region"], "广东")
        self.assertIn("联系电话", payload["query_examples"][0])

    def test_general_trade_topic_is_planned_by_ai_without_manufacturer_assumption(self):
        with patch("lead_agent._call_model_json", return_value={"queries": [
            "进出口贸易公司 广东 进出口业务 公司 官网",
            "进出口贸易公司 广东 国际贸易 主营业务 联系我们",
            "import export trading company products official website",
        ]}) as call_model:
            queries = _plan_search_queries("进出口贸易公司", "广东")

        self.assertEqual(len(queries), 3)
        self.assertIn("进出口贸易公司 广东 进出口业务 公司 官网", queries)
        self.assertIn("import export trading company", queries[2])
        self.assertFalse(any("制造商" in query or "manufacturer" in query for query in queries))
        prompt, payload = call_model.call_args.args
        self.assertIn("企业类型，而不是具体产品", prompt)
        self.assertTrue(payload["general_trade_company_query"])

    def test_general_trade_topic_qualifies_explicit_trade_business_with_verbatim_evidence(self):
        lead = Lead(
            company="Example Trading", website="https://example.com", location="待核实",
            industry="进出口贸易公司", public_business_email="", public_business_phone="",
            score=30, score_reason="页面出现进出口业务信号",
            evidence="企业主营进出口贸易及国际供应链服务",
            source_url="https://example.com/about", contact_source_url="https://example.com/about",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        with patch("lead_agent._call_model_json", return_value={"items": [
            {"index": 0, "qualified": True, "export_signal": True, "score": 82,
             "is_trade_company": True, "is_logistics_provider": False,
             "has_explicit_import_export_business": True,
             "industry": "国际贸易", "reason": "页面明确经营进出口贸易",
             "evidence_quotes": ["主营进出口贸易"]},
        ]}) as call_model:
            results = _qualify_leads([lead], "进出口贸易公司", "")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].evidence, "主营进出口贸易")
        payload = call_model.call_args.args[1]
        self.assertTrue(payload["general_trade_company_query"])

    def test_general_trade_does_not_require_redundant_export_signal_flag(self):
        lead = Lead(
            company="Example Trading", website="https://example.com", location="待核实",
            industry="进出口贸易公司", public_business_email="sales@example.com", public_business_phone="",
            score=30, score_reason="页面出现业务信号", evidence="企业主营进出口贸易及国际供应链服务",
            source_url="https://example.com/about", contact_source_url="https://example.com/about",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        with patch("lead_agent._call_model_json", return_value={"items": [
            {"index": 0, "qualified": True, "is_trade_company": True,
             "is_logistics_provider": False, "has_explicit_import_export_business": True,
             "score": 80, "industry": "国际贸易", "reason": "页面明确经营进出口贸易",
             "evidence_quotes": ["企业主营 进出口贸易"]},
        ]}):
            results = _qualify_leads([lead], "进出口贸易公司", "")

        self.assertEqual(len(results), 1)

    def test_general_trade_keeps_page_evidence_when_ai_quote_format_differs(self):
        lead = Lead(
            company="Example Trading", website="https://example.com", location="待核实",
            industry="进出口贸易公司", public_business_email="sales@example.com", public_business_phone="",
            score=30, score_reason="页面出现业务信号", evidence="企业主营进出口贸易及国际供应链服务",
            source_url="https://example.com/about", contact_source_url="https://example.com/about",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        with patch("lead_agent._call_model_json", return_value={"items": [
            {"index": 0, "qualified": True, "is_logistics_provider": False,
             "score": 80, "industry": "国际贸易", "reason": "页面明确经营进出口贸易",
             "evidence_quotes": ["等价但未逐字复制的摘要"]},
        ]}):
            results = _qualify_leads([lead], "进出口贸易公司", "")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].evidence, lead.evidence)

    def test_general_trade_ai_review_reconsiders_candidates_without_rule_fallback(self):
        explicit = Lead(
            company="Example Trading", website="https://example.com", location="待核实",
            industry="进出口贸易公司", public_business_email="", public_business_phone="",
            score=30, score_reason="页面出现业务信号", evidence="主营进出口贸易及国际供应链服务",
            source_url="https://example.com/about", contact_source_url="https://example.com/about",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        unrelated = Lead(
            company="Example Logistics", website="https://logistics.example", location="待核实",
            industry="进出口贸易公司", public_business_email="", public_business_phone="",
            score=30, score_reason="页面出现相关词", evidence="提供仓储与国际运输服务",
            source_url="https://logistics.example/about", contact_source_url="https://logistics.example/about",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        trade_decision = {"index": 0, "qualified": True, "export_signal": True,
                          "is_trade_company": True, "is_logistics_provider": False,
                          "has_explicit_import_export_business": True,
                          "score": 76, "industry": "国际贸易", "reason": "原文说明经营进出口业务",
                          "evidence_quotes": ["主营进出口贸易"]}
        with patch("lead_agent._call_model_json", side_effect=[
            {"items": []}, {"items": [trade_decision]},
        ]) as call_model:
            results = _qualify_leads([explicit, unrelated], "进出口贸易公司", "")

        self.assertEqual([lead.company for lead in results], ["Example Trading"])
        self.assertIn("进出口贸易", results[0].evidence)
        self.assertEqual(results[0].score, 76)
        self.assertEqual(call_model.call_count, 2)
        self.assertIn("AI 线索复核", call_model.call_args.args[0])

    def test_general_trade_ai_cannot_qualify_logistics_only_candidate(self):
        lead = Lead(
            company="Example Logistics", website="https://logistics.example", location="待核实",
            industry="进出口贸易公司", public_business_email="", public_business_phone="",
            score=30, score_reason="页面出现相关词", evidence="提供仓储与国际运输服务",
            source_url="https://logistics.example/about", contact_source_url="https://logistics.example/about",
            collected_at="2026-10-26T00:00:00+00:00",
        )
        logistics_decision = {"index": 0, "qualified": True, "export_signal": True,
                              "is_trade_company": True, "is_logistics_provider": True,
                              "has_explicit_import_export_business": True, "score": 90,
                              "evidence_quotes": ["国际运输服务"]}
        with patch("lead_agent._call_model_json", side_effect=[
            {"items": [logistics_decision]}, {"items": [logistics_decision]},
        ]):
            results = _qualify_leads([lead], "进出口贸易公司", "")
        self.assertEqual(results, [])

    def test_reads_openai_sdk_configuration(self):
        with patch.dict("os.environ", {
            "OPENAI_API_KEY": "test-key",
            "OPENAI_MODEL": "gpt-4o-mini",
            "OPENAI_BASE_URL": "https://api.example.com/v1",
        }, clear=True):
            from lead_agent import _model_config
            config = _model_config()
        self.assertEqual(config["base_url"], "https://api.example.com/v1")
        self.assertEqual(config["model"], "openai/gpt-4o-mini")
        self.assertEqual(config["api_key"], "test-key")

    def test_litellm_completion_requests_json_and_parses_result(self):
        if importlib.util.find_spec("litellm") is None:
            self.skipTest("未安装 litellm Python 依赖")

        response = type("Response", (), {
            "choices": [type("Choice", (), {
                "message": type("Message", (), {"content": '{"queries":["照明 出口"]}'})(),
            })()],
        })()
        with patch.dict("os.environ", {"LITELLM_LOCAL_MODEL_COST_MAP": "True"}), \
             patch("lead_agent._model_config", return_value={
            "base_url": "https://api.example.com/v1",
            "model": "openai/gpt-4o-mini",
            "api_key": "test-key",
        }), patch("litellm.completion", return_value=response) as completion:
            result = _call_model_json("Return lowercase json.", {"topic": "照明"})

        request = completion.call_args.kwargs
        self.assertEqual(request["model"], "openai/gpt-4o-mini")
        self.assertEqual(request["api_key"], "test-key")
        self.assertEqual(request["api_base"], "https://api.example.com/v1")
        self.assertIn('"topic": "照明"', request["messages"][1]["content"])
        self.assertEqual(request["response_format"]["type"], "json_object")
        self.assertEqual(result, {"queries": ["照明 出口"]})

    def test_exports_a_valid_xlsx_with_configured_node_runtime(self):
        load_dotenv()
        node_bin = os.getenv("NODE_BIN", "node")
        node_modules = os.getenv("NODE_MODULES", "")
        if not os.path.isfile(node_bin) or not os.path.isdir(os.path.join(node_modules, "@oai", "artifact-tool")):
            self.skipTest("未配置可用的 Node.js 与 @oai/artifact-tool 集成运行时")

        lead = Lead(
            company="Example Lighting", website="https://example.com", location="待核实",
            industry="照明", public_business_email="sales@example.com", public_business_phone="",
            score=72, score_reason="出口信号与行业匹配", evidence="exports lighting products",
            source_url="https://example.com/about", contact_source_url="https://example.com/contact",
            collected_at="2026-10-25T00:00:00+00:00",
        )
        output = export_xlsx([lead], "照明", "广东")
        try:
            self.assertFalse(output.with_suffix(output.suffix + ".inspect.ndjson").exists())
            with zipfile.ZipFile(output) as workbook:
                self.assertIsNone(workbook.testzip())
                content = b"".join(workbook.read(name) for name in workbook.namelist())
            self.assertIn("Example Lighting".encode(), content)
            self.assertIn("企业名称".encode(), content)
        finally:
            output.unlink(missing_ok=True)

    def test_search_form_returns_downloadable_xlsx(self):
        load_dotenv()
        node_bin = os.getenv("NODE_BIN", "node")
        node_modules = os.getenv("NODE_MODULES", "")
        if not os.path.isfile(node_bin) or not os.path.isdir(os.path.join(node_modules, "@oai", "artifact-tool")):
            self.skipTest("未配置可用的 Node.js 与 @oai/artifact-tool 集成运行时")

        from app import Handler

        lead = Lead(
            company="Example Lighting", website="https://example.com", location="待核实",
            industry="照明", public_business_email="sales@example.com", public_business_phone="",
            score=72, score_reason="出口信号与行业匹配", evidence="exports lighting products",
            source_url="https://example.com/about", contact_source_url="https://example.com/contact",
            collected_at="2026-10-25T00:00:00+00:00",
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        output = None
        try:
            with patch("app.run_ai_lead_agent", return_value=([lead], ["照明 出口"], "test model")):
                response = requests.post(
                    f"http://127.0.0.1:{server.server_port}/search",
                    data={"topic": "照明", "region": "广东"}, timeout=10,
                )
            self.assertEqual(response.status_code, 200, response.text[:500])
            match = re.search(r'href="(/download/[^"]+\.xlsx)"', response.text)
            self.assertIsNotNone(match, response.text[:500])
            filename = match.group(1).removeprefix("/download/")
            from lead_agent import ROOT
            output = ROOT / "output" / filename
            download = requests.get(f"http://127.0.0.1:{server.server_port}{match.group(1)}", timeout=10)
            self.assertEqual(download.status_code, 200)
            with zipfile.ZipFile(BytesIO(download.content)) as workbook:
                self.assertIsNone(workbook.testzip())
                content = b"".join(workbook.read(name) for name in workbook.namelist())
            self.assertIn("Example Lighting".encode(), content)
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
            if output is not None:
                output.unlink(missing_ok=True)
                output.with_suffix(output.suffix + ".inspect.ndjson").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
