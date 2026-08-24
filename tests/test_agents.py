from __future__ import annotations

import os
import json
import sys
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

os.environ["TRADE_FINANCE_SKIP_DOTENV"] = "true"
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("ECOS_API_KEY", None)
os.environ["LIVE_COUNTRY_DATA"] = "false"

from fx_risk_engine import fetch_ecos_series, parse_us_treasury_3m
from trade_finance.country_agent import assess_country_risk
from trade_finance.comtrade_client import UNComtradeClient
from trade_finance.data_go_kr_client import DataGoKrClient
from trade_finance.fx_agent import analyze_fx_risk
from trade_finance.lc_agent import review_lc
from trade_finance.nlp import parse_user_text
from trade_finance.orchestrator import TradeFinanceOrchestrator
from trade_finance.llm_gateway import LlmPlan
from trade_finance.product_agent import match_products
from trade_finance.world_bank_client import WorldBankClient


class SpecialistAgentTests(unittest.TestCase):
    def test_fx_agent_returns_quantitative_report(self) -> None:
        result = analyze_fx_risk(100_000, "USD", 60, "export", 10_000_000)
        self.assertEqual(result["currency"], "USD")
        self.assertGreater(result["var95_loss_krw"], 0)
        self.assertGreaterEqual(result["recommended_hedge_ratio"], 0)
        self.assertLessEqual(result["recommended_hedge_ratio"], 1)
        self.assertEqual(len(result["distribution"]), 32)

    def test_country_agent_grades_supported_country(self) -> None:
        result = assess_country_risk("vn", "자동차부품", "export", use_live_data=False)
        self.assertIn(result["grade"], {"A", "B", "C", "D"})
        self.assertEqual(len(result["components"]), 5)
        self.assertTrue(result["recommendations"])
        self.assertEqual(result["model_card"]["type"], "expert-heuristic")
        self.assertEqual(sum(result["model_card"]["weights"].values()), 1.0)
        self.assertIn("여신 승인", result["model_card"]["prohibited_use"])

    def test_products_apply_small_business_constraint(self) -> None:
        result = match_products("solo", "export", 20_000, "vn", "C", "tt")
        hedge = next(item for item in result["products"] if item["category"] == "헤지")
        self.assertEqual(hedge["fit"], "제한 가능")

    def test_policy_fund_uses_export_record_eligibility(self) -> None:
        eligible = match_products("sme", "export", 500_000, "vn", "C", "lc", True)
        item = next(product for product in eligible["products"] if product["id"] == "mss-global-market-2026")
        self.assertEqual(item["fit"], "적합")
        self.assertTrue(item["official"])
        rejected = match_products("sme", "export", 500_000, "vn", "C", "lc", False)
        item = next(product for product in rejected["products"] if product["id"] == "mss-global-market-2026")
        self.assertEqual(item["fit"], "부적합")


class ExternalDataClientTests(unittest.TestCase):
    def test_ecos_key_is_read_at_call_time(self) -> None:
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                rows = [{"DATA_VALUE": str(index)} for index in range(1, 31)]
                return json.dumps({"StatisticSearch": {"row": rows}}).encode("utf-8")

        with patch.dict(os.environ, {"ECOS_API_KEY": "runtime-key"}), patch(
            "fx_risk_engine.urllib.request.urlopen", return_value=FakeResponse()
        ):
            series = fetch_ecos_series("731Y001", "0000001")
        self.assertIsNotNone(series)
        self.assertEqual(len(series), 30)

    def test_world_bank_parser_returns_latest_non_null_value(self) -> None:
        def fake_fetcher(url, **kwargs):
            code = url.rsplit("/", 1)[-1]
            return [{"page": 1}, [{"date": "2025", "value": 4.2}, {"date": "2024", "value": 3.8}]]

        values = WorldBankClient(fetcher=fake_fetcher).latest_indicators("vn")
        self.assertEqual(values["gdp_growth"]["value"], 4.2)
        self.assertEqual(values["gdp_growth"]["year"], "2025")

    def test_comtrade_parser_calculates_yoy(self) -> None:
        def fake_fetcher(url, **kwargs):
            return {"data": [
                {"period": 2025, "primaryValue": 120_000_000},
                {"period": 2024, "primaryValue": 100_000_000},
            ]}

        trade = UNComtradeClient(fetcher=fake_fetcher).annual_trade("vn", "자동차부품", "export")
        self.assertEqual(trade["yoy_pct"], 20.0)
        self.assertEqual(trade["hs_code"], "8708")

    def test_data_go_kr_kotra_request_and_parser(self) -> None:
        def fake_fetcher(url, **kwargs):
            self.assertTrue(url.endswith("/natnInfo/natnInfo"))
            self.assertEqual(kwargs["params"]["serviceKey"], "encoded/key")
            self.assertEqual(kwargs["params"]["type"], "json")
            self.assertEqual(kwargs["params"]["isoWd2CntCd"], "VN")
            return {
                "response": {
                    "header": {"resultCode": "00"},
                    "body": {"items": {"item": [{
                        "natnInfoSj": "시장 환경",
                        "natnInfoCn": "현지 시장 정보",
                        "updtDt": "2026-07-01",
                    }]}}
                }
            }

        client = DataGoKrClient(fetcher=fake_fetcher)
        client.api_key = "encoded%2Fkey"
        result = client.country_info("vn")
        self.assertEqual(result["record_count"], 1)
        self.assertEqual(result["highlights"][0]["title"], "시장 환경")
        self.assertEqual(result["data_mode"], "live")

    def test_country_agent_marks_injected_sources_live(self) -> None:
        def wb_fetcher(url, **kwargs):
            return [{}, [{"date": "2025", "value": 4.0}, {"date": "2024", "value": 3.0}]]

        def trade_fetcher(url, **kwargs):
            return {"data": [
                {"period": 2025, "primaryValue": 110},
                {"period": 2024, "primaryValue": 100},
            ]}

        result = assess_country_risk(
            "vn", "자동차부품", "export", True,
            WorldBankClient(fetcher=wb_fetcher), UNComtradeClient(fetcher=trade_fetcher),
        )
        self.assertEqual(result["data_mode"], "live")
        self.assertEqual(len(result["indicators"]), 5)

    def test_country_agent_uses_configured_public_data_client(self) -> None:
        def public_fetcher(url, **kwargs):
            return {"response": {"header": {"resultCode": "00"}, "body": {
                "items": {"item": [{"natnInfoSj": "투자 환경", "natnInfoCn": "요약"}]}
            }}}

        client = DataGoKrClient(fetcher=public_fetcher)
        client.api_key = "test-key"
        result = assess_country_risk(
            "vn", "자동차부품", "export", True,
            WorldBankClient(fetcher=lambda *args, **kwargs: []),
            UNComtradeClient(fetcher=lambda *args, **kwargs: {"data": []}),
            client,
        )
        self.assertEqual(result["public_data_status"], "live")
        self.assertEqual(result["public_country_info"]["record_count"], 1)
        self.assertTrue(any(source["name"].startswith("공공데이터포털") for source in result["sources"]))

    def test_us_treasury_three_month_parser_uses_latest_observation(self) -> None:
        payload = b"""<?xml version='1.0' encoding='utf-8'?>
        <feed xmlns='http://www.w3.org/2005/Atom' xmlns:d='http://schemas.microsoft.com/ado/2007/08/dataservices'>
          <entry><content><d:NEW_DATE>2026-07-21T00:00:00</d:NEW_DATE><d:BC_3MONTH>3.81</d:BC_3MONTH></content></entry>
          <entry><content><d:NEW_DATE>2026-07-22T00:00:00</d:NEW_DATE><d:BC_3MONTH>3.89</d:BC_3MONTH></content></entry>
        </feed>"""
        observation = parse_us_treasury_3m(payload)
        self.assertIsNotNone(observation)
        self.assertEqual(observation[0], "2026-07-22")
        self.assertAlmostEqual(observation[1], 0.0389)

    def test_comtrade_failure_is_bound_to_submitted_year(self) -> None:
        failed_year = date.today().year - 2

        def fake_fetcher(url, **kwargs):
            year = kwargs["params"]["period"]
            time.sleep(0.002 * (date.today().year - year))
            if year == failed_year:
                raise RuntimeError("period unavailable")
            return {"data": [{"period": year, "primaryValue": 100 + year}]}

        trade = UNComtradeClient(fetcher=fake_fetcher).annual_trade("vn", "자동차부품", "export")
        self.assertEqual(trade["failed_periods"], [failed_year])


class FakeGateway:
    provider = "openai"
    available = True
    required = False

    def health(self):
        return {"provider": self.provider, "available": True, "required": False, "configured": {"openai": True, "anthropic": False}}

    def plan(self, system, history, user_message):
        return LlmPlan("openai", {}, [{"id": "call-1", "name": "assess_country_risk", "arguments": {"country": "vn", "item": "자동차부품", "direction": "export"}}], "", [])

    def synthesize(self, system, plan, tool_results):
        return "실데이터와 기준 지표를 이용해 국가 위험을 분석했습니다."


class LlmOrchestrationTests(unittest.TestCase):
    def test_llm_tool_call_path_is_executed(self) -> None:
        agent = TradeFinanceOrchestrator(gateway=FakeGateway())
        response = agent.chat("베트남 자동차부품 수출 위험을 분석해줘")
        self.assertEqual(response["mode"], "llm:openai")
        self.assertEqual(response["used_tools"], ["assess_country_risk"])

    def test_lc_agent_extracts_mt700_fields(self) -> None:
        text = ":31D:260930 SEOUL\n:32B:USD500000,\n:44C:260815\n:46A:COMMERCIAL INVOICE"
        result = review_lc(text, "lc")
        self.assertEqual(result["status"], "reviewed")
        self.assertIn("통화·금액", result["summary"])

    def test_lc_agent_detects_expiry_before_shipment(self) -> None:
        text = ":31D:260101 SEOUL\n:32B:USD500000,\n:44C:260815\n:46A:COMMERCIAL INVOICE\n:48:21 DAYS"
        result = review_lc(text, "lc")
        titles = {issue["title"] for issue in result["issues"]}
        self.assertIn("유효기일·선적일 순서 충돌", titles)

    def test_natural_language_parser(self) -> None:
        result = parse_user_text("베트남에 자동차부품 50만 달러를 90일 후 수출합니다")
        self.assertEqual(result["country"], "vn")
        self.assertEqual(result["amount"], 500_000)
        self.assertEqual(result["horizon_days"], 90)
        self.assertEqual(result["direction"], "export")


class OrchestratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = TradeFinanceOrchestrator()

    def test_state_graph_backend_is_exposed(self) -> None:
        self.assertIn(self.agent.health()["state"], {"langgraph-stategraph", "native-stategraph"})

    def test_full_form_runs_dynamic_tool_set(self) -> None:
        response = self.agent.analyze({
            "biz_type": "sme",
            "direction": "export",
            "country": "vn",
            "item": "자동차부품",
            "payment_term": "lc",
            "amount": 100_000,
            "currency": "USD",
            "horizon_days": 60,
            "loss_limit_krw": 10_000_000,
        })
        self.assertEqual(response["mode"], "local-demo")
        self.assertEqual(
            set(response["used_tools"]),
            {"analyze_fx_risk", "assess_country_risk", "match_products", "review_lc"},
        )
        self.assertIn("권장 헤지 비율", response["answer"])

    def test_partial_natural_language_runs_available_tool_and_asks(self) -> None:
        response = self.agent.chat("베트남에 자동차부품을 수출하려는데 국가 위험을 알려줘")
        self.assertIn("assess_country_risk", response["used_tools"])
        self.assertNotIn("analyze_fx_risk", response["used_tools"])

    def test_follow_up_reuses_session_context(self) -> None:
        first = self.agent.analyze({
            "biz_type": "sme", "direction": "import", "country": "us",
            "item": "전자부품", "payment_term": "tt", "amount": 80_000,
            "currency": "USD", "horizon_days": 30,
        })
        second = self.agent.chat("헤지를 하지 않으면 위험이 얼마야?", first["session_id"])
        self.assertIn("analyze_fx_risk", second["used_tools"])
        self.assertEqual(second["transaction"]["direction"], "import")


if __name__ == "__main__":
    unittest.main()
