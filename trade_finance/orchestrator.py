from __future__ import annotations

import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass, field
from typing import Any, Iterator

from .bank_runtime import BankSettings
from .llm_gateway import LlmGateway
from .nlp import detect_intents, parse_user_text
from .schemas import AgentResponse, ToolCallTrace, TransactionContext
from .security import PrivacyGuard, current_actor
from .session_store import EncryptedSessionStore
from .tool_registry import TOOL_LABELS, execute_tool
from .workflow import build_langgraph_workflow


SYSTEM_PROMPT = """당신은 중소기업·개인사업자를 위한 수출입 금융 오케스트레이터다.
사용자의 거래 맥락을 판단하고 필요한 전문 도구만 동적으로 호출한다.

원칙:
1. 환율 수치 계산은 analyze_fx_risk, 국가 평가는 assess_country_risk, 상품 정보는 match_products,
   신용장 조건은 review_lc를 사용한다. 도구 결과를 추측하거나 숫자를 만들지 않는다.
2. 정량 분석에 핵심 정보가 빠졌으면 맥락상 꼭 필요한 것만 자연스럽게 되묻는다.
3. 신용장 도구는 L/C 거래 또는 MT700 검토 요청에서만 호출한다.
4. 결과를 종합할 때 핵심 위험, 근거, 사용자가 다음에 확인할 행동을 짧고 명확하게 설명한다.
5. 도구가 반환한 data_mode, 공식 출처와 자격 판정 근거를 구분해서 설명한다.
6. 한국어로 답하고, 사용자가 이해하기 쉬운 금액과 비율을 쓴다.
"""


@dataclass
class AgentSession:
    session_id: str
    transaction: TransactionContext = field(default_factory=TransactionContext)
    results: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, str]] = field(default_factory=list)


class SessionStore:
    def __init__(self, settings: BankSettings) -> None:
        self.backend = EncryptedSessionStore(settings)
        self._locks: dict[str, threading.RLock] = {}
        self._lock = threading.RLock()

    @contextmanager
    def locked(self, session_id: str | None) -> Iterator[AgentSession]:
        session_id = session_id or uuid.uuid4().hex
        owner_id = current_actor().subject_id
        with self._lock:
            session_lock = self._locks.setdefault(session_id, threading.RLock())
        with session_lock:
            with self.backend.lock(session_id):
                payload = self.backend.load(session_id, owner_id)
                if payload:
                    session = AgentSession(
                        session_id=session_id,
                        transaction=TransactionContext.from_dict(payload.get("transaction")),
                        results=payload.get("results", {}),
                        history=payload.get("history", []),
                    )
                else:
                    session = AgentSession(session_id=session_id)
                yield session
                self.backend.save(session_id, owner_id, {
                    "transaction": session.transaction.to_dict(include_none=True),
                    "results": session.results,
                    "history": session.history[-16:],
                })

    def reset(self, session_id: str) -> None:
        owner_id = current_actor().subject_id
        self.backend.load(session_id, owner_id)
        self.backend.delete(session_id)


class TradeFinanceOrchestrator:
    """대화 상태를 유지하며 LLM 또는 로컬 폴백으로 전문 도구를 조율한다."""

    def __init__(self, gateway: LlmGateway | None = None, settings: BankSettings | None = None) -> None:
        self.settings = settings or BankSettings.from_env()
        self.gateway = gateway or LlmGateway()
        self.sessions = SessionStore(self.settings)
        self.privacy = PrivacyGuard(self.settings.pii_token_key)
        self.workflow = build_langgraph_workflow(self)

    def health(self) -> dict[str, Any]:
        llm = self.gateway.health()
        return {
            "status": "degraded" if llm["required"] and not llm["available"] else "ok",
            "llm_mode": self.gateway.provider,
            "llm": llm,
            "state": "langgraph-stategraph" if self.workflow else "native-stategraph",
            "tools": list(TOOL_LABELS),
            "data_sources": {
                "world_bank": "live-with-fallback",
                "un_comtrade": "public-preview-with-fallback",
                "policy_catalog": "official-sources",
                "ecos": "configured" if bool(os.environ.get("ECOS_API_KEY")) else "key-required",
                "data_go_kr_kotra": "configured" if bool(os.environ.get("DATA_GO_KR_API_KEY")) else "key-ready",
            },
            "bank_controls": {
                **self.settings.public_status(),
                "session_backend_active": self.sessions.backend.backend_name,
                "pii_redaction": "enabled",
                "tool_policy": "deny-by-default",
                "audit_chain": "enabled",
            },
        }

    def reset(self, session_id: str) -> None:
        self.sessions.reset(session_id)

    def analyze(self, transaction: dict[str, Any], session_id: str | None = None) -> dict[str, Any]:
        with self.sessions.locked(session_id) as session:
            session.transaction.merge(TransactionContext.from_dict(transaction))
            return self._turn(session, "입력한 거래를 전체 분석해 주세요.", force_all=True)

    def chat(
        self,
        message: str,
        session_id: str | None = None,
        transaction: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not message.strip():
            raise ValueError("질문을 입력해 주세요.")
        self.privacy.validate_user_text(message)
        with self.sessions.locked(session_id) as session:
            session.transaction.merge(TransactionContext.from_dict(transaction))
            session.transaction.merge(parse_user_text(message))
            return self._turn(session, message, force_all=False)

    def _turn(self, session: AgentSession, message: str, force_all: bool) -> dict[str, Any]:
        if self.gateway.required and not self.gateway.available:
            raise RuntimeError("REQUIRE_LLM=true이지만 OPENAI_API_KEY 또는 ANTHROPIC_API_KEY가 없습니다.")
        if self.workflow:
            state = self.workflow.invoke({"session": session, "message": message, "force_all": force_all})
            response = state["response"]
        else:
            if self.gateway.available:
                try:
                    response = self._llm_turn(session, message)
                except Exception as exc:
                    response = self._local_turn(session, message, force_all, fallback_error=str(exc))
            else:
                response = self._local_turn(session, message, force_all)
            session.history.append({"role": "user", "content": message})
            session.history.append({"role": "assistant", "content": response.answer})
            session.history = session.history[-16:]
        payload = response.to_dict()
        payload["answer"] = self.privacy.protect_output(payload["answer"])
        payload["transaction"] = self.privacy.sanitize(payload["transaction"])
        payload["results"] = self.privacy.sanitize(payload["results"])
        return payload

    def _llm_turn(self, session: AgentSession, message: str) -> AgentResponse:
        safe_transaction = self.privacy.sanitize(session.transaction.to_dict())
        safe_history = self.privacy.sanitize(session.history)
        safe_message = self.privacy.redact_text(message)
        context_prompt = SYSTEM_PROMPT + "\n현재 누적 거래정보(개인정보 가명처리됨):\n" + json.dumps(safe_transaction, ensure_ascii=False)
        plan = self.gateway.plan(context_prompt, safe_history, safe_message)
        if not plan.tool_calls:
            answer = plan.text or "거래 방향, 금액, 통화와 결제 예정일을 알려주세요."
            return AgentResponse(
                session_id=session.session_id,
                answer=answer,
                mode=f"llm:{plan.provider}",
                transaction=session.transaction.to_dict(),
                results=session.results,
                missing=session.transaction.missing_for_fx(),
            )

        trace: list[dict[str, Any]] = []
        tool_results: list[dict[str, Any]] = []
        used_tools = []
        country_result = session.results.get("assess_country_risk")
        for call in plan.tool_calls[:4]:
            name = call["name"]
            arguments = self._enrich_arguments(name, call.get("arguments", {}), session, country_result)
            self._merge_tool_arguments(session.transaction, name, arguments)
            try:
                result = execute_tool(name, arguments)
                session.results[name] = result
                if name == "assess_country_risk":
                    country_result = result
                status, reason = "completed", "LLM이 현재 질문에 필요하다고 판단"
            except Exception as exc:
                result = {"error": str(exc)}
                status, reason = "error", str(exc)
            trace.append(ToolCallTrace(name, TOOL_LABELS.get(name, name), status, reason).__dict__)
            tool_results.append({"id": call["id"], "name": name, "result": result})
            used_tools.append(name)

        answer = self.gateway.synthesize(context_prompt, plan, self.privacy.sanitize(tool_results))
        if not answer:
            answer = self._compose_answer(session.results, used_tools, session.transaction.missing_for_fx())
        return AgentResponse(
            session_id=session.session_id,
            answer=answer,
            mode=f"llm:{plan.provider}",
            transaction=session.transaction.to_dict(),
            results=session.results,
            trace=trace,
            missing=session.transaction.missing_for_fx(),
            used_tools=used_tools,
        )

    def _local_turn(
        self,
        session: AgentSession,
        message: str,
        force_all: bool,
        fallback_error: str | None = None,
    ) -> AgentResponse:
        calls, missing = self._local_plan(session.transaction, message, force_all)
        trace: list[dict[str, Any]] = []
        used_tools: list[str] = []
        country_result = session.results.get("assess_country_risk")

        independent = [(index, call) for index, call in enumerate(calls) if call[0] != "match_products"]
        deferred = [(index, call) for index, call in enumerate(calls) if call[0] == "match_products"]
        outcomes: dict[int, tuple[str, dict[str, Any], str, str]] = {}
        if independent:
            with ThreadPoolExecutor(max_workers=min(3, len(independent)), thread_name_prefix="bank-tool") as pool:
                futures = {}
                for index, (name, arguments, reason) in independent:
                    args = self._enrich_arguments(name, arguments, session, country_result)
                    context = copy_context()
                    futures[pool.submit(context.run, self._execute_local_tool, name, args, reason)] = index
                for future in as_completed(futures):
                    outcomes[futures[future]] = future.result()

        for index, (name, arguments, reason) in deferred:
            country_result = outcomes.get(
                next((item_index for item_index, call in independent if call[0] == "assess_country_risk"), -1),
                ("", country_result or {}, "", ""),
            )[1]
            args = self._enrich_arguments(name, arguments, session, country_result)
            outcomes[index] = self._execute_local_tool(name, args, reason)

        for index, (name, _, _) in enumerate(calls):
            _, result, status, reason = outcomes[index]
            session.results[name] = result
            trace.append(ToolCallTrace(name, TOOL_LABELS[name], status, reason).__dict__)
            used_tools.append(name)

        answer = self._compose_answer(session.results, used_tools, missing)
        mode = "local-demo"
        if fallback_error:
            mode = "local-fallback"
            trace.insert(0, ToolCallTrace("llm", "LLM 오케스트레이터", "error", "API 호출 실패로 로컬 판단기로 전환").__dict__)
        return AgentResponse(
            session_id=session.session_id,
            answer=answer,
            mode=mode,
            transaction=session.transaction.to_dict(),
            results=session.results,
            trace=trace,
            missing=missing,
            used_tools=used_tools,
        )

    @staticmethod
    def _execute_local_tool(name: str, arguments: dict[str, Any], reason: str) -> tuple[str, dict[str, Any], str, str]:
        try:
            return name, execute_tool(name, arguments), "completed", reason
        except Exception as exc:
            return name, {"error": str(exc)}, "error", exc.__class__.__name__

    def _local_plan(
        self, transaction: TransactionContext, message: str, force_all: bool
    ) -> tuple[list[tuple[str, dict[str, Any], str]], list[str]]:
        intents = detect_intents(message)
        if force_all or "all" in intents or not intents:
            intents = {"fx", "country", "products", "lc"}

        calls: list[tuple[str, dict[str, Any], str]] = []
        missing: list[str] = []
        data = transaction.to_dict(include_none=True)

        fx_missing = transaction.missing_for_fx()
        if "fx" in intents:
            if fx_missing:
                missing.extend(fx_missing)
            else:
                calls.append(("analyze_fx_risk", {
                    "notional_fx": data["amount"], "currency": data["currency"],
                    "horizon_days": data["horizon_days"], "direction": data["direction"],
                    "loss_limit_krw": data["loss_limit_krw"],
                }, "금액·통화·결제시점이 있어 정량 환리스크 분석을 선택"))

        country_fields = [data["country"], data["item"], data["direction"]]
        if "country" in intents and all(country_fields):
            calls.append(("assess_country_risk", {
                "country": data["country"], "item": data["item"], "direction": data["direction"],
            }, "상대국과 품목이 있어 국가·시장 위험 평가를 선택"))
        elif "country" in intents:
            if not data["country"]:
                missing.append("거래 상대국")
            if not data["item"]:
                missing.append("거래 품목")

        if "products" in intents and data["biz_type"] and data["direction"]:
            calls.append(("match_products", {
                "biz_type": data["biz_type"], "direction": data["direction"],
                "amount": data["amount"], "country": data["country"],
                "risk_grade": None, "payment_term": data["payment_term"],
                "has_export_record": data["has_export_record"],
                "business_age_years": data["business_age_years"],
                "location": data["location"],
                "industry_eligible": data["industry_eligible"],
            }, "사업자 유형과 거래방향에 맞춰 상품 필터링을 선택"))
        elif "products" in intents:
            if not data["biz_type"]:
                missing.append("사업자 유형")
            if not data["direction"]:
                missing.append("수출/수입 구분")

        if "lc" in intents and (data["payment_term"] == "lc" or data["lc_text"]):
            calls.append(("review_lc", {
                "lc_text": data["lc_text"], "payment_term": data["payment_term"],
            }, "신용장 거래이므로 조건 안내 도구를 선택"))

        return calls, list(dict.fromkeys(missing))

    @staticmethod
    def _enrich_arguments(
        name: str,
        arguments: dict[str, Any],
        session: AgentSession,
        country_result: dict[str, Any] | None,
    ) -> dict[str, Any]:
        args = {key: value for key, value in arguments.items() if value is not None}
        tx = session.transaction
        defaults = {
            "analyze_fx_risk": {
                "notional_fx": tx.amount, "currency": tx.currency, "horizon_days": tx.horizon_days,
                "direction": tx.direction, "loss_limit_krw": tx.loss_limit_krw,
            },
            "assess_country_risk": {"country": tx.country, "item": tx.item, "direction": tx.direction},
            "match_products": {
                "biz_type": tx.biz_type, "direction": tx.direction, "amount": tx.amount,
                "country": tx.country, "payment_term": tx.payment_term,
                "risk_grade": (country_result or {}).get("grade"),
                "has_export_record": tx.has_export_record,
                "business_age_years": tx.business_age_years,
                "location": tx.location,
                "industry_eligible": tx.industry_eligible,
            },
            "review_lc": {"lc_text": tx.lc_text, "payment_term": tx.payment_term},
        }.get(name, {})
        for key, value in defaults.items():
            if key not in args and value is not None:
                args[key] = value
        return args

    @staticmethod
    def _merge_tool_arguments(transaction: TransactionContext, name: str, args: dict[str, Any]) -> None:
        mappings = {
            "notional_fx": "amount", "currency": "currency", "horizon_days": "horizon_days",
            "direction": "direction", "loss_limit_krw": "loss_limit_krw", "country": "country",
            "item": "item", "biz_type": "biz_type", "payment_term": "payment_term", "lc_text": "lc_text",
            "has_export_record": "has_export_record", "business_age_years": "business_age_years",
            "location": "location", "industry_eligible": "industry_eligible",
        }
        transaction.merge({mappings[key]: value for key, value in args.items() if key in mappings})

    @staticmethod
    def _compose_answer(results: dict[str, Any], used_tools: list[str], missing: list[str]) -> str:
        parts = []
        fx = results.get("analyze_fx_risk") if "analyze_fx_risk" in used_tools else None
        if fx and "error" not in fx:
            ratio = fx["recommended_hedge_ratio"] * 100
            parts.append(
                f"현재 환율 기준 노출액은 {fx['current_krw'] / 100_000_000:,.2f}억원이고, "
                f"95% 기준 예상 손실은 약 {fx['var95_loss_krw'] / 10_000:,.0f}만원입니다. "
                f"손실 한도 기준 권장 헤지 비율은 {ratio:.0f}%이며 {fx['hedge_direction']} 방향입니다."
            )
            if fx["small_transaction_constraint"]:
                parts.append("거래 규모가 작아 선물환 최소 계약금액을 확인하고 외화예금·분할환전도 함께 비교해야 합니다.")

        country = results.get("assess_country_risk") if "assess_country_risk" in used_tools else None
        if country and "error" not in country:
            parts.append(
                f"{country['country_name']}의 거래 리스크는 {country['grade']}등급({country['label']}, {country['score']:.1f}점)입니다. "
                + ", ".join(country["recommendations"]) + f". 데이터 모드는 {country.get('data_mode', 'fallback')}입니다."
            )

        products = results.get("match_products") if "match_products" in used_tools else None
        if products and "error" not in products:
            names = ", ".join(products.get("top_recommendations", [])) or "조건 확인 후 상품 선정"
            parts.append(f"공식 공고 기준 우선 검토할 항목은 {names}입니다. 조건 확인 항목은 신청 전에 증빙으로 검증해야 합니다.")

        lc = results.get("review_lc") if "review_lc" in used_tools else None
        if lc and "error" not in lc:
            if lc["status"] == "information_only":
                parts.append("신용장 전문이 없어 기본 체크리스트만 제시했습니다. MT700 조건을 입력하면 주요 필드와 주의조건을 다시 점검할 수 있습니다.")
            else:
                warning_count = sum(1 for item in lc["issues"] if item["severity"] in {"warning", "high"})
                parts.append(f"신용장 주요 조건을 추출했고, 우선 확인할 주의 항목은 {warning_count}건입니다.")

        if missing:
            parts.append("정량 분석을 더 정확히 하려면 " + ", ".join(missing[:4]) + "을 알려주세요.")
        if not parts:
            parts.append("거래 상황을 조금 더 알려주세요. 사업자 유형, 수출·수입 구분, 상대국, 금액과 결제 시점부터 확인하겠습니다.")
        return "\n\n".join(parts)
