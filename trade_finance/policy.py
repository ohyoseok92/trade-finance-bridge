from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .security import Actor, AuthorizationError


@dataclass(frozen=True)
class ToolPolicy:
    required_scope: str
    allowed_roles: frozenset[str]
    allowed_purposes: frozenset[str]
    read_only: bool = True


READ_ROLES = frozenset({"system", "developer", "advisor", "risk_manager", "auditor"})
READ_PURPOSES = frozenset({"system", "demo", "customer_support", "risk_review", "product_advice", "document_review"})

TOOL_POLICIES = {
    "analyze_fx_risk": ToolPolicy("analysis:read", READ_ROLES, READ_PURPOSES),
    "assess_country_risk": ToolPolicy("country:read", READ_ROLES, READ_PURPOSES),
    "match_products": ToolPolicy("product:read", READ_ROLES, READ_PURPOSES),
    "review_lc": ToolPolicy("document:read", READ_ROLES, READ_PURPOSES),
}


def authorize_tool(actor: Actor, name: str, arguments: dict[str, Any]) -> None:
    policy = TOOL_POLICIES.get(name)
    if policy is None:
        raise AuthorizationError("보안 정책에 등록되지 않은 도구입니다.")
    if actor.role not in policy.allowed_roles:
        raise AuthorizationError("현재 역할로 이 도구를 사용할 수 없습니다.")
    if actor.purpose not in policy.allowed_purposes:
        raise AuthorizationError("현재 처리 목적에 허용되지 않은 도구입니다.")
    if policy.required_scope not in actor.scopes:
        raise AuthorizationError(f"필요 권한이 없습니다: {policy.required_scope}")
    if name == "analyze_fx_risk":
        amount = float(arguments.get("notional_fx", 0))
        if not 0 < amount <= 10_000_000_000:
            raise AuthorizationError("분석 가능 거래금액 범위를 벗어났습니다.")
