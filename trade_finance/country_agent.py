from __future__ import annotations

import os
from typing import Any

from .comtrade_client import UNComtradeClient
from .data_go_kr_client import DataGoKrClient
from .schemas import COUNTRIES
from .world_bank_client import WorldBankClient


FALLBACK_PROFILES = {
    "vn": {"currency": 62, "trade": 41, "macro": 48, "recovery": 54, "buyer": 50},
    "cn": {"currency": 42, "trade": 58, "macro": 45, "recovery": 48, "buyer": 46},
    "us": {"currency": 34, "trade": 28, "macro": 24, "recovery": 22, "buyer": 25},
    "jp": {"currency": 55, "trade": 35, "macro": 23, "recovery": 25, "buyer": 27},
    "id": {"currency": 68, "trade": 46, "macro": 55, "recovery": 58, "buyer": 54},
    "de": {"currency": 31, "trade": 39, "macro": 20, "recovery": 23, "buyer": 24},
}
ITEM_ADJUSTMENTS = {"자동차부품": -2, "전자부품": 2, "기계류": 0, "화장품": 4, "식품·농수산": 7, "섬유·의류": 5}
MODEL_VERSION = "country-risk-signal-v2.0"
MODEL_WEIGHTS = {"currency": 0.30, "trade": 0.25, "macro": 0.20, "recovery": 0.15, "buyer": 0.10}
GRADE_CUTOFFS = {"A": "0 이상 30 미만", "B": "30 이상 45 미만", "C": "45 이상 60 미만", "D": "60 이상"}
WEIGHT_RATIONALE = {
    "currency": "원화 수취·지급액 변동에 직접 영향을 주어 가장 높은 비중",
    "trade": "해당 품목의 양국 수요 변화가 계약 지속 가능성에 직접 연결",
    "macro": "성장률과 물가로 상대국의 전반적 경기·가격 불안을 반영",
    "recovery": "경상수지와 외환보유 여력으로 외화 지급·회수 환경을 보조 판단",
    "buyer": "개별 신용정보가 없는 상태의 간접 신호이므로 가장 낮은 비중",
}


def _clamp(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 1)


def _value(indicators: dict[str, dict[str, Any]], key: str) -> float | None:
    item = indicators.get(key)
    return float(item["value"]) if item and item.get("value") is not None else None


def _macro_components(indicators: dict[str, dict[str, Any]], base: dict[str, float]) -> dict[str, float]:
    inflation = _value(indicators, "inflation")
    growth = _value(indicators, "gdp_growth")
    current_account = _value(indicators, "current_account")
    reserves = _value(indicators, "reserves_months")

    currency = base["currency"] if inflation is None else _clamp(20 + max(0, inflation - 2) * 7)
    growth_risk = base["macro"] if growth is None else _clamp(55 - growth * 7)
    inflation_risk = base["macro"] if inflation is None else _clamp(18 + max(0, inflation - 2) * 8)
    macro = _clamp(growth_risk * 0.55 + inflation_risk * 0.45)

    ca_risk = base["recovery"] if current_account is None else _clamp(38 - current_account * 5)
    reserve_risk = base["recovery"] if reserves is None else _clamp(72 - reserves * 8)
    recovery = _clamp(ca_risk * 0.55 + reserve_risk * 0.45)
    buyer = _clamp(base["buyer"] * 0.45 + macro * 0.30 + recovery * 0.25)
    return {"currency": currency, "macro": macro, "recovery": recovery, "buyer": buyer}


def _trade_risk(yoy_pct: float | None, fallback: float, item: str) -> float:
    if yoy_pct is None:
        return _clamp(fallback + ITEM_ADJUSTMENTS.get(item, 3))
    return _clamp(50 - yoy_pct * 1.4 + ITEM_ADJUSTMENTS.get(item, 3))


def assess_country_risk(
    country: str,
    item: str,
    direction: str,
    use_live_data: bool | None = None,
    world_bank_client: WorldBankClient | None = None,
    comtrade_client: UNComtradeClient | None = None,
    data_go_kr_client: DataGoKrClient | None = None,
) -> dict[str, Any]:
    code = country.lower()
    if code not in FALLBACK_PROFILES:
        raise ValueError(f"지원하지 않는 국가 코드입니다: {country}")
    if direction not in {"export", "import"}:
        raise ValueError("거래 방향은 export 또는 import여야 합니다.")
    if use_live_data is None:
        use_live_data = os.environ.get("LIVE_COUNTRY_DATA", "true").lower() not in {"0", "false", "off"}

    base = FALLBACK_PROFILES[code]
    indicators: dict[str, dict[str, Any]] = {}
    trade: dict[str, Any] = {}
    public_country_info: dict[str, Any] = {}
    public_client = data_go_kr_client or DataGoKrClient()
    public_data_configured = public_client.configured
    errors: list[str] = []
    if use_live_data:
        try:
            indicators = (world_bank_client or WorldBankClient()).latest_indicators(code)
        except Exception as exc:
            errors.append(f"World Bank: {exc}")
        try:
            trade = (comtrade_client or UNComtradeClient()).annual_trade(code, item, direction)
        except Exception as exc:
            errors.append(f"UN Comtrade: {exc}")
        if public_data_configured:
            try:
                public_country_info = public_client.country_info(code)
            except Exception as exc:
                errors.append(f"공공데이터포털 KOTRA: {exc}")

    macro = _macro_components(indicators, base)
    profile = {
        "currency": macro["currency"],
        "trade": _trade_risk(trade.get("yoy_pct"), base["trade"], item),
        "macro": macro["macro"],
        "recovery": macro["recovery"],
        "buyer": macro["buyer"],
    }
    if direction == "import":
        profile["recovery"] = _clamp(profile["recovery"] - 4)

    contributions = {
        key: round(profile[key] * weight, 2) for key, weight in MODEL_WEIGHTS.items()
    }
    score = round(sum(contributions.values()), 1)
    grade, label = ("A", "낮음") if score < 30 else (("B", "보통") if score < 45 else (("C", "주의") if score < 60 else ("D", "높음")))

    recommendations = []
    if direction == "export" and score >= 40:
        recommendations.append("바이어 신용조사와 단기수출보험 검토")
    if direction == "import" and score >= 45:
        recommendations.append("선급금 비중 축소 또는 지급보증 조건 검토")
    if profile["currency"] >= 55:
        recommendations.append("주요 결제통화 사용과 환헤지 병행")
    if trade.get("yoy_pct") is not None and trade["yoy_pct"] < -10:
        recommendations.append("최근 양국 교역 감소 원인과 품목 수요 재확인")
    if not recommendations:
        recommendations.append("표준 결제조건을 유지하되 거래 전 바이어 기본정보 확인")

    live_count = int(bool(indicators)) + int(bool(trade))
    data_mode = "live" if live_count == 2 else ("mixed" if live_count == 1 else "fallback")
    confidence = "medium" if live_count == 2 else ("low-medium" if live_count == 1 else "low")
    sources = []
    if indicators:
        sources.append({"name": "World Bank Open Data", "url": "https://data.worldbank.org/", "status": "live"})
    if trade:
        sources.append({"name": "UN Comtrade", "url": trade["source_url"], "status": "live"})
    if public_country_info:
        sources.append({
            "name": "공공데이터포털 KOTRA 국가정보",
            "url": public_country_info["source_url"],
            "status": "live",
        })
    if data_mode != "live":
        sources.append({"name": "내장 기준 프로파일", "url": "", "status": "fallback"})

    return {
        "country_code": code,
        "country_name": COUNTRIES[code],
        "item": item,
        "direction": direction,
        "score": score,
        "grade": grade,
        "label": label,
        "components": {
            "currency_volatility": profile["currency"],
            "trade_slowdown": profile["trade"],
            "macro_risk": profile["macro"],
            "recovery_risk": profile["recovery"],
            "buyer_credit_risk": profile["buyer"],
        },
        "indicators": list(indicators.values()),
        "trade_statistics": trade,
        "public_country_info": public_country_info,
        "public_data_status": "live" if public_country_info else (
            "key-ready" if not public_data_configured else "fallback"
        ),
        "recommendations": recommendations,
        "data_mode": data_mode,
        "sources": sources,
        "fetch_errors": errors,
        "data_notice": (
            "World Bank 거시지표와 UN Comtrade 한국-상대국 품목 통계를 실시간 반영했습니다."
            if data_mode == "live" else
            "일부 실데이터 조회가 실패해 내장 기준 프로파일을 함께 사용했습니다. 출처 상태를 확인하세요."
        ),
        "model_notice": "바이어 신용점수는 개별 신용조회가 아니라 거시·회수 지표를 결합한 사전 위험 신호입니다.",
        "model_card": {
            "version": MODEL_VERSION,
            "type": "expert-heuristic",
            "calibration_status": "통계적 부도확률 모형으로 보정되지 않음",
            "intended_use": "상담 초기의 추가 확인 필요 여부와 도구 호출 우선순위 결정",
            "prohibited_use": "여신 승인·거절, 한도 산정 또는 개별 바이어 신용등급 대체",
            "confidence": confidence,
            "weights": MODEL_WEIGHTS,
            "weight_rationale": WEIGHT_RATIONALE,
            "grade_cutoffs": GRADE_CUTOFFS,
            "weighted_contributions": contributions,
            "sensitivity_notice": "각 구성요소가 10점 변하면 종합점수는 해당 가중치에 따라 1~3점 변합니다.",
        },
    }
