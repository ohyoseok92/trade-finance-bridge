from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypedDict

from .schemas import AgentResponse

if TYPE_CHECKING:
    from .orchestrator import AgentSession, TradeFinanceOrchestrator


class WorkflowState(TypedDict, total=False):
    session: Any
    message: str
    force_all: bool
    response: AgentResponse
    llm_error: str


def build_langgraph_workflow(orchestrator: "TradeFinanceOrchestrator") -> Any | None:
    """LangGraph가 설치돼 있으면 실제 조건부 StateGraph를 구성한다."""
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError:
        return None

    graph = StateGraph(WorkflowState)

    def route(state: WorkflowState) -> str:
        return "llm" if orchestrator.gateway.available else "local"

    def llm_node(state: WorkflowState) -> dict[str, Any]:
        try:
            response = orchestrator._llm_turn(state["session"], state["message"])
            return {"response": response, "llm_error": ""}
        except Exception as exc:
            return {"llm_error": str(exc)}

    def after_llm(state: WorkflowState) -> str:
        return "local" if state.get("llm_error") else "persist"

    def local_node(state: WorkflowState) -> dict[str, Any]:
        response = orchestrator._local_turn(
            state["session"],
            state["message"],
            state["force_all"],
            fallback_error=state.get("llm_error") or None,
        )
        return {"response": response}

    def persist_node(state: WorkflowState) -> dict[str, Any]:
        session = state["session"]
        response = state["response"]
        session.history.append({"role": "user", "content": state["message"]})
        session.history.append({"role": "assistant", "content": response.answer})
        session.history = session.history[-16:]
        return {}

    graph.add_node("llm", llm_node)
    graph.add_node("local", local_node)
    graph.add_node("persist", persist_node)
    graph.add_conditional_edges(START, route, {"llm": "llm", "local": "local"})
    graph.add_conditional_edges("llm", after_llm, {"local": "local", "persist": "persist"})
    graph.add_edge("local", "persist")
    graph.add_edge("persist", END)
    return graph.compile()
