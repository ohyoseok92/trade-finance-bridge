from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any


CATALOG_PATH = Path(__file__).resolve().parent / "data" / "policy_programs.json"


def load_catalog() -> list[dict[str, Any]]:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise RuntimeError("정책상품 카탈로그 형식이 올바르지 않습니다.")
    return data


def _evaluate(
    product: dict[str, Any],
    amount: float | None,
    risk_grade: str | None,
    payment_term: str | None,
    has_export_record: bool | None,
    industry_eligible: bool | None,
) -> tuple[str, list[str]]:
    reasons: list[str] = []
    fit = "적합"

    if product.get("required_export_record"):
        if has_export_record is False:
            return "부적합", ["수출실적 요건을 충족하지 못합니다."]
        if has_export_record is None:
            fit = "조건 확인"
            reasons.append("수출실적 보유 여부 확인 필요")
        else:
            reasons.append("수출실적 요건 입력값 충족")

    if product.get("industry_check"):
        if industry_eligible is False:
            return "부적합", ["정책자금 지원 제외업종에 해당합니다."]
        if industry_eligible is None:
            fit = "조건 확인"
            reasons.append("정책자금 지원 제외업종 여부 확인 필요")

    terms = product.get("payment_terms")
    if terms and payment_term not in terms:
        fit = "검토"
        reasons.append(f"현재 결제조건({payment_term or '미입력'})과 직접 일치하지 않음")

    minimum = product.get("minimum_amount_usd")
    if minimum and amount is not None and amount < float(minimum):
        fit = "제한 가능"
        reasons.append(f"거래금액이 일반적인 최소 검토금액 USD {minimum:,.0f} 미만")

    preferred = product.get("risk_preferred")
    if preferred and risk_grade and risk_grade not in preferred:
        if fit == "적합":
            fit = "검토"
        reasons.append(f"현재 국가위험 {risk_grade}등급에서는 보험 필요성이 상대적으로 낮음")

    if not reasons:
        reasons.append("입력된 사업자 유형과 거래방향에 부합")
    return fit, reasons


def match_products(
    biz_type: str,
    direction: str,
    amount: float | None = None,
    country: str | None = None,
    risk_grade: str | None = None,
    payment_term: str | None = None,
    has_export_record: bool | None = None,
    business_age_years: float | None = None,
    location: str | None = None,
    industry_eligible: bool | None = None,
) -> dict[str, Any]:
    if biz_type not in {"sme", "solo"}:
        raise ValueError("사업자 유형은 sme 또는 solo여야 합니다.")
    if direction not in {"export", "import"}:
        raise ValueError("거래 방향은 export 또는 import여야 합니다.")
    amount = float(amount) if amount is not None else None

    matched: list[dict[str, Any]] = []
    excluded = 0
    for raw in load_catalog():
        if direction not in raw.get("directions", []):
            continue
        if biz_type not in raw.get("biz_types", []):
            continue
        product = deepcopy(raw)
        fit, eligibility = _evaluate(
            product, amount, risk_grade, payment_term, has_export_record, industry_eligible
        )
        product["fit"] = fit
        product["eligibility_reasons"] = eligibility
        if fit == "부적합":
            excluded += 1
        matched.append(product)

    priority = {"적합": 0, "조건 확인": 1, "검토": 2, "제한 가능": 3, "부적합": 4}
    matched.sort(key=lambda item: (priority.get(item["fit"], 9), not item.get("official", False), item["name"]))
    top = [item["name"] for item in matched if item["fit"] in {"적합", "조건 확인"}][:3]
    return {
        "biz_type": biz_type,
        "direction": direction,
        "country": country,
        "risk_grade": risk_grade,
        "eligibility_input": {
            "has_export_record": has_export_record,
            "business_age_years": business_age_years,
            "location": location,
            "industry_eligible": industry_eligible,
        },
        "products": matched,
        "excluded_count": excluded,
        "top_recommendations": top,
        "catalog_source": str(CATALOG_PATH.name),
        "verification_notice": "공식 공고·기관 안내를 기준으로 1차 필터링했습니다. 최종 지원 여부와 금융한도는 신청기관 심사에서 확정됩니다.",
    }
