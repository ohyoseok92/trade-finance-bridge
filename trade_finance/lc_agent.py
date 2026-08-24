from __future__ import annotations

import datetime as dt
import re
from typing import Any


FIELD_NAMES = {
    "20": "신용장 번호",
    "31C": "개설일",
    "31D": "유효기일·장소",
    "32B": "통화·금액",
    "39A": "금액 허용오차",
    "40A": "신용장 형식",
    "41A": "사용 가능 은행",
    "42A": "지급인",
    "42C": "환어음 조건",
    "43P": "분할선적",
    "43T": "환적",
    "44A": "수취·발송 장소",
    "44B": "최종 도착지",
    "44E": "선적항",
    "44F": "양륙항",
    "44C": "최종 선적일",
    "45A": "물품 명세",
    "46A": "요구 서류",
    "47A": "추가 조건",
    "48": "서류 제시기간",
    "49": "확인 지시",
    "71B": "수수료 조건",
}
LC_RULE_VERSION = "mt700-advisory-v2.0"


def _extract_fields(text: str) -> dict[str, str]:
    supported = "20|31C|31D|32B|39A|40A|41A|42A|42C|43P|43T|44A|44B|44C|44E|44F|45A|46A|47A|48|49|71B"
    pattern = re.compile(rf":({supported}):", re.I)
    matches = list(pattern.finditer(text))
    fields: dict[str, str] = {}
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        fields[match.group(1).upper()] = " ".join(text[start:end].strip().split())
    return fields


def _swift_date(value: str) -> dt.date | None:
    match = re.match(r"\s*(\d{6})", value)
    if not match:
        return None
    try:
        return dt.datetime.strptime(match.group(1), "%y%m%d").date()
    except ValueError:
        return None


def review_lc(lc_text: str | None = None, payment_term: str | None = None) -> dict[str, Any]:
    text = (lc_text or "").strip()
    if not text:
        return {
            "status": "information_only",
            "summary": {},
            "issues": [
                {"severity": "info", "title": "신용장 전문 미첨부", "detail": "MT700 전문을 붙여넣으면 주요 조건과 유의사항을 자동 점검합니다."}
            ],
            "checklist": ["유효기일", "최종 선적일", "요구 서류", "분할선적·환적", "추가 조건"],
            "notice": "본 결과는 정보 제공용이며 은행의 서류심사 또는 법률검토를 대체하지 않습니다.",
            "rule_version": LC_RULE_VERSION,
        }

    fields = _extract_fields(text)
    summary = {FIELD_NAMES[key]: value for key, value in fields.items() if value}
    issues = []
    required = {"31D": "유효기일", "32B": "통화·금액", "44C": "최종 선적일", "46A": "요구 서류"}
    for key, label in required.items():
        if key not in fields:
            issues.append({"severity": "warning", "title": f"{label} 확인 필요", "detail": f"전문에서 {label} 필드를 찾지 못했습니다."})

    expiry = _swift_date(fields.get("31D", ""))
    latest_shipment = _swift_date(fields.get("44C", ""))
    if expiry and latest_shipment and expiry < latest_shipment:
        issues.append({
            "severity": "high",
            "title": "유효기일·선적일 순서 충돌",
            "detail": "신용장 유효기일이 최종 선적일보다 빠릅니다. 조건 변경 필요 여부를 확인하세요.",
        })
    if "48" not in fields:
        issues.append({
            "severity": "warning",
            "title": "서류 제시기간 확인 필요",
            "detail": "필드 48을 찾지 못했습니다. 선적 후 서류 제시 가능 기간을 원문과 개설은행에서 확인하세요.",
        })

    soft_clause_terms = ["APPLICANT APPROVAL", "ACCEPTABLE TO APPLICANT", "BUYER APPROVAL"]
    upper = text.upper()
    if any(term in upper for term in soft_clause_terms):
        issues.append({"severity": "high", "title": "매입자 재량 조건 가능성", "detail": "수익자가 통제하기 어려운 승인 조건이 포함됐는지 원문을 확인하세요."})
    if "ALL BANKING CHARGES" in upper and "BENEFICIARY" in upper:
        issues.append({"severity": "warning", "title": "은행 수수료 부담", "detail": "수익자 부담 수수료의 범위와 금액을 확인하세요."})
    if "71B" in fields and "BENEFICIARY" in fields["71B"].upper():
        issues.append({"severity": "warning", "title": "수수료 조건 확인", "detail": "필드 71B의 수익자 부담 비용과 해외은행 공제 가능액을 확인하세요."})
    if fields.get("43P", "").upper() in {"NOT ALLOWED", "PROHIBITED"}:
        issues.append({"severity": "info", "title": "분할선적 불가", "detail": "생산·선적 일정이 1회 선적 조건을 충족하는지 확인하세요."})
    if fields.get("43T", "").upper() in {"NOT ALLOWED", "PROHIBITED"}:
        issues.append({"severity": "info", "title": "환적 불가", "detail": "예정 운송경로가 환적 금지 조건을 충족하는지 선사와 확인하세요."})
    applicant_document_terms = [
        "CERTIFICATE ISSUED BY APPLICANT",
        "CERTIFICATE SIGNED BY APPLICANT",
        "INSPECTION CERTIFICATE ISSUED BY APPLICANT",
    ]
    if any(term in upper for term in applicant_document_terms):
        issues.append({
            "severity": "high",
            "title": "매입자 발행 서류 요구",
            "detail": "수익자가 독립적으로 확보하기 어려운 매입자 발행·서명 서류가 요구되는지 확인하세요.",
        })
    if "SANCTION" in upper or "BOYCOTT" in upper:
        issues.append({
            "severity": "warning",
            "title": "제재·보이콧 조항 수동검토",
            "detail": "제재 관련 포괄 문구의 적용 범위는 거래은행 준법부서의 별도 확인이 필요합니다.",
        })
    if fields.get("49", "").upper() in {"WITHOUT", "UNCONFIRMED"}:
        issues.append({
            "severity": "info",
            "title": "무확인 신용장",
            "detail": "개설은행·국가 위험을 고려해 확인 추가 필요성과 비용을 비교하세요.",
        })
    if not issues:
        issues.append({"severity": "info", "title": "기본 필드 확인", "detail": "주요 필드가 식별되었습니다. 원본 조건과 선적서류의 일치 여부를 별도로 확인하세요."})

    return {
        "status": "reviewed",
        "payment_term": payment_term or "lc",
        "summary": summary,
        "issues": issues,
        "checklist": [
            "유효기일과 최종 선적일 순서", "선적 후 서류 제시기간", "상업송장·포장명세서",
            "운송·보험·원산지 서류", "분할선적·환적", "수수료·확인 지시", "추가 조건의 이행 통제 가능성",
        ],
        "rule_version": LC_RULE_VERSION,
        "coverage": "MT700 주요 필드 존재 여부, 날짜 논리, 운송 제한, 비용·확인, 매입자 통제조건 키워드",
        "notice": "규칙 기반 1차 정보제공 결과이며 UCP 600 해석, 제재 판단, 은행의 원본 서류심사를 대체하지 않습니다.",
    }
