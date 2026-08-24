from __future__ import annotations

import re
from typing import Any


COUNTRY_ALIASES = {
    "베트남": "vn", "vietnam": "vn", "vn": "vn",
    "중국": "cn", "china": "cn", "cn": "cn",
    "미국": "us", "usa": "us", "미합중국": "us", "us": "us",
    "일본": "jp", "japan": "jp", "jp": "jp",
    "인도네시아": "id", "indonesia": "id", "id": "id",
    "독일": "de", "germany": "de", "de": "de",
}

ITEMS = ["자동차부품", "전자부품", "기계류", "화장품", "식품·농수산", "섬유·의류"]


def _number(raw: str) -> float:
    return float(raw.replace(",", ""))


def parse_user_text(text: str) -> dict[str, Any]:
    lower = text.lower()
    parsed: dict[str, Any] = {}

    if "수출" in text or "export" in lower:
        parsed["direction"] = "export"
    elif "수입" in text or "import" in lower:
        parsed["direction"] = "import"

    if "개인사업" in text or "소상공인" in text:
        parsed["biz_type"] = "solo"
    elif "중소기업" in text or "법인" in text:
        parsed["biz_type"] = "sme"

    for alias, code in COUNTRY_ALIASES.items():
        if alias in lower:
            parsed["country"] = code
            break

    for item in ITEMS:
        if item in text:
            parsed["item"] = item
            break
    if "부품" in text and "item" not in parsed:
        parsed["item"] = "자동차부품"

    currency_map = {"달러": "USD", "usd": "USD", "유로": "EUR", "eur": "EUR", "엔": "JPY", "jpy": "JPY", "위안": "CNY", "cny": "CNY"}
    for token, code in currency_map.items():
        if token in lower:
            parsed["currency"] = code
            break

    amount_match = re.search(r"([\d,.]+)\s*(만|백만|천만)?\s*(달러|usd|유로|eur|엔|jpy|위안|cny)", lower)
    if amount_match:
        value = _number(amount_match.group(1))
        multiplier = {None: 1, "만": 10_000, "백만": 1_000_000, "천만": 10_000_000}[amount_match.group(2)]
        parsed["amount"] = value * multiplier

    day_match = re.search(r"(\d+)\s*일", text)
    month_match = re.search(r"(\d+)\s*(?:개월|달)", text)
    if day_match:
        parsed["horizon_days"] = int(day_match.group(1))
    elif month_match:
        parsed["horizon_days"] = int(month_match.group(1)) * 30

    loss_match = re.search(r"손실[^\d]{0,8}([\d,.]+)\s*(만|억)?원", text)
    if loss_match:
        multiplier = {None: 1, "만": 10_000, "억": 100_000_000}[loss_match.group(2)]
        parsed["loss_limit_krw"] = _number(loss_match.group(1)) * multiplier

    if "신용장" in text or "l/c" in lower or "mt700" in lower:
        parsed["payment_term"] = "lc"
    elif "t/t" in lower or "송금" in text:
        parsed["payment_term"] = "tt"
    elif "d/a" in lower or "d/p" in lower:
        parsed["payment_term"] = "da"

    return parsed


def detect_intents(text: str) -> set[str]:
    lower = text.lower()
    intents = set()
    if any(word in lower for word in ["환율", "환리스크", "헤지", "var", "손실", "선물환"]):
        intents.add("fx")
    if any(word in lower for word in ["국가", "시장", "나라", "거시", "교역", "바이어"]):
        intents.add("country")
    if any(word in lower for word in ["상품", "정책자금", "금융", "보험", "보증", "추천"]):
        intents.add("products")
    if any(word in lower for word in ["신용장", "l/c", "mt700", "서류"]):
        intents.add("lc")
    if any(word in lower for word in ["분석", "준비", "도와", "전체", "리포트"]):
        intents.add("all")
    return intents

