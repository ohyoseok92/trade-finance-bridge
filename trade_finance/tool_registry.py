from __future__ import annotations

import time
from typing import Any, Callable

from .country_agent import assess_country_risk
from .fx_agent import analyze_fx_risk
from .lc_agent import review_lc
from .product_agent import match_products
from .audit import get_audit_logger
from .policy import authorize_tool
from .security import current_actor, current_request_id


TOOL_LABELS = {
    "analyze_fx_risk": "환리스크 분석",
    "assess_country_risk": "국가·시장 평가",
    "match_products": "금융상품·정책자금 매칭",
    "review_lc": "신용장 조건 검토",
}


TOOL_FUNCTIONS: dict[str, Callable[..., dict[str, Any]]] = {
    "analyze_fx_risk": analyze_fx_risk,
    "assess_country_risk": assess_country_risk,
    "match_products": match_products,
    "review_lc": review_lc,
}


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "analyze_fx_risk",
            "description": "거래 금액·통화·결제일을 기준으로 환노출, VaR와 헤지 비율을 정량 분석한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "notional_fx": {"type": "number", "description": "결제통화 기준 거래금액"},
                    "currency": {"type": "string", "enum": ["USD", "EUR", "JPY", "CNY"]},
                    "horizon_days": {"type": "integer", "minimum": 1, "maximum": 730},
                    "direction": {"type": "string", "enum": ["export", "import"]},
                    "loss_limit_krw": {"type": ["number", "null"]},
                },
                "required": ["notional_fx", "currency", "horizon_days", "direction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "assess_country_risk",
            "description": "상대국의 통화·교역·거시·회수 위험을 합산해 국가 리스크를 평가한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "country": {"type": "string", "enum": ["vn", "cn", "us", "jp", "id", "de"]},
                    "item": {"type": "string"},
                    "direction": {"type": "string", "enum": ["export", "import"]},
                },
                "required": ["country", "item", "direction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "match_products",
            "description": "사업자 유형과 거래조건에 맞는 무역금융·보증보험·헤지 상품을 필터링한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "biz_type": {"type": "string", "enum": ["sme", "solo"]},
                    "direction": {"type": "string", "enum": ["export", "import"]},
                    "amount": {"type": ["number", "null"]},
                    "country": {"type": ["string", "null"]},
                    "risk_grade": {"type": ["string", "null"]},
                    "payment_term": {"type": ["string", "null"]},
                    "has_export_record": {"type": ["boolean", "null"], "description": "수출실적 보유 여부"},
                    "business_age_years": {"type": ["number", "null"], "description": "업력(년)"},
                    "location": {"type": ["string", "null"], "description": "사업장 소재지"},
                    "industry_eligible": {"type": ["boolean", "null"], "description": "정책자금 지원 가능 업종 여부"},
                },
                "required": ["biz_type", "direction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "review_lc",
            "description": "신용장 MT700 조건을 요약하고 주요 누락·주의 조건을 안내한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "lc_text": {"type": ["string", "null"]},
                    "payment_term": {"type": ["string", "null"]},
                },
            },
        },
    },
]


def anthropic_tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "name": schema["function"]["name"],
            "description": schema["function"]["description"],
            "input_schema": schema["function"]["parameters"],
        }
        for schema in TOOL_SCHEMAS
    ]


def execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name not in TOOL_FUNCTIONS:
        raise ValueError(f"등록되지 않은 도구입니다: {name}")
    schema = next(item["function"] for item in TOOL_SCHEMAS if item["function"]["name"] == name)
    allowed = set(schema["parameters"].get("properties", {}))
    unknown = set(arguments) - allowed
    if unknown:
        raise ValueError("허용되지 않은 도구 인자: " + ", ".join(sorted(unknown)))

    actor = current_actor()
    request_id = current_request_id()
    authorize_tool(actor, name, arguments)
    audit = get_audit_logger()
    started = time.perf_counter()
    audit.record("tool.start", actor, request_id, "started", arguments, tool=name)
    try:
        result = TOOL_FUNCTIONS[name](**arguments)
    except Exception as exc:
        audit.record(
            "tool.finish", actor, request_id, "error", arguments,
            tool=name, error_type=exc.__class__.__name__, duration_ms=round((time.perf_counter() - started) * 1000),
        )
        raise
    audit.record(
        "tool.finish", actor, request_id, "success", result,
        tool=name, duration_ms=round((time.perf_counter() - started) * 1000),
    )
    return result
