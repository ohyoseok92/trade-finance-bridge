from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


COUNTRIES = {
    "vn": "베트남",
    "cn": "중국",
    "us": "미국",
    "jp": "일본",
    "id": "인도네시아",
    "de": "독일",
}


@dataclass
class TransactionContext:
    biz_type: Optional[str] = None
    direction: Optional[str] = None
    country: Optional[str] = None
    item: Optional[str] = None
    payment_term: Optional[str] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    horizon_days: Optional[int] = None
    loss_limit_krw: Optional[float] = None
    lc_text: Optional[str] = None
    has_export_record: Optional[bool] = None
    business_age_years: Optional[float] = None
    location: Optional[str] = None
    industry_eligible: Optional[bool] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TransactionContext":
        data = data or {}
        allowed = cls.__dataclass_fields__.keys()
        values = {key: data.get(key) for key in allowed if data.get(key) is not None}
        if "amount" in values:
            values["amount"] = float(values["amount"])
        if "horizon_days" in values:
            values["horizon_days"] = int(values["horizon_days"])
        if "loss_limit_krw" in values:
            values["loss_limit_krw"] = float(values["loss_limit_krw"])
        if "business_age_years" in values:
            values["business_age_years"] = float(values["business_age_years"])
        for key in ("has_export_record", "industry_eligible"):
            if key in values and isinstance(values[key], str):
                values[key] = values[key].lower() in {"true", "1", "yes"}
        if "currency" in values:
            values["currency"] = str(values["currency"]).upper()
        return cls(**values)

    def merge(self, data: dict[str, Any] | "TransactionContext" | None) -> None:
        if isinstance(data, TransactionContext):
            data = data.to_dict(include_none=True)
        for key, value in (data or {}).items():
            if key in self.__dataclass_fields__ and value is not None and value != "":
                setattr(self, key, value)

    def to_dict(self, include_none: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if include_none:
            return data
        return {key: value for key, value in data.items() if value is not None}

    def missing_for_fx(self) -> list[str]:
        labels = {
            "direction": "수출/수입 구분",
            "amount": "거래 금액",
            "currency": "결제 통화",
            "horizon_days": "결제 예정일",
        }
        return [label for key, label in labels.items() if getattr(self, key) is None]


@dataclass
class ToolCallTrace:
    tool: str
    label: str
    status: str = "completed"
    reason: str = ""


@dataclass
class AgentResponse:
    session_id: str
    answer: str
    mode: str
    transaction: dict[str, Any]
    results: dict[str, Any] = field(default_factory=dict)
    trace: list[dict[str, Any]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    used_tools: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
