from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from trade_finance.config import load_dotenv


def main() -> int:
    parser = argparse.ArgumentParser(description="외부 데이터와 실제 LLM tool-calling 연결 점검")
    parser.add_argument("--skip-llm", action="store_true", help="과금 가능한 LLM 실호출은 생략")
    args = parser.parse_args()
    load_dotenv()

    from fx_risk_engine import get_market_data
    from trade_finance.data_go_kr_client import DataGoKrClient
    from trade_finance.llm_gateway import LlmGateway

    market = get_market_data("USD")
    print(json.dumps({
        "market": "ok",
        "fx_source": market.source,
        "krw_rate_source": "ECOS" if market.rate_source.startswith("ECOS") else "REFERENCE",
        "foreign_rate_source": market.rate_source.split("+")[-1],
        "foreign_rate_as_of": market.foreign_rate_asof or None,
    }, ensure_ascii=False))

    public_data = DataGoKrClient()
    if public_data.configured:
        try:
            country_info = public_data.country_info("vn")
            print(json.dumps({
                "data_go_kr_kotra": "ok",
                "country": country_info["country_code"],
                "records": country_info["record_count"],
                "source": country_info["source"],
            }, ensure_ascii=False))
        except Exception as exc:
            print(json.dumps({
                "data_go_kr_kotra": "failed",
                "error_type": exc.__class__.__name__,
            }, ensure_ascii=False))
    else:
        print(json.dumps({"data_go_kr_kotra": "key-ready"}, ensure_ascii=False))

    gateway = LlmGateway()
    if args.skip_llm:
        print(json.dumps({"llm": "skipped", "provider": gateway.provider}, ensure_ascii=False))
        return 0
    if not gateway.available:
        print(json.dumps({"llm": "failed", "reason": "API 키 미설정"}, ensure_ascii=False))
        return 2
    try:
        plan = gateway.plan(
            "수출입 금융 분석 요청에 필요한 등록 도구만 선택하세요. 숫자는 만들지 마세요.",
            [],
            "베트남 자동차부품 10만 달러 수출의 환리스크와 국가위험을 분석해줘",
        )
    except Exception as exc:
        print(json.dumps({
            "llm": "failed",
            "provider": gateway.provider,
            "error_type": exc.__class__.__name__,
            "health": gateway.health(),
        }, ensure_ascii=False))
        return 2
    print(json.dumps({
        "llm": "ok",
        "provider": plan.provider,
        "tool_calls": [call["name"] for call in plan.tool_calls],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
