"""Graph LangGraph cho pipeline xử lý tài liệu.

Luồng:
    START → extract_concepts → (có concept?) → generate_questions → validate_questions
              └── (không) ──────────────────────────────────────────────────────→ END
    validate_questions → (đủ câu hợp lệ?) → END
                       └── (0 câu hợp lệ & còn lượt) ──→ generate_questions (sinh lại)

Node lấy từ src/agent/nodes.py — đều async (LangGraph tự await). Phần lưu DB + embedding
KHÔNG nằm trong graph (xem src/agent/pipeline.py) để dễ test và tách I/O khỏi orchestration.
"""
from __future__ import annotations

from functools import lru_cache

from langgraph.graph import END, START, StateGraph

from src.agent.nodes import extract_concepts, generate_questions, validate_questions
from src.agent.state import PipelineState

# Chặn vòng lặp sinh lại: tối đa 2 lượt generate (1 lần thử lại nếu KHÔNG ra câu hợp lệ nào).
_MAX_GENERATIONS = 2


def _route_after_extract(state: PipelineState) -> str:
    """Có concept thì sinh câu hỏi, không thì dừng (khỏi tốn LLM)."""
    return "generate" if state.get("concepts") else "end"


def _route_after_validate(state: PipelineState) -> str:
    """Sinh lại nếu KHÔNG còn câu hợp lệ nào và chưa hết lượt; ngược lại kết thúc."""
    has_valid = bool(state.get("questions"))
    can_retry = state.get("regen_count", 0) < _MAX_GENERATIONS
    return "regenerate" if (not has_valid and can_retry) else "end"


@lru_cache  # compile 1 lần, tái dùng cho mọi tài liệu
def build_graph():  # noqa: ANN201 — kiểu CompiledStateGraph nội bộ của langgraph
    g = StateGraph(PipelineState)
    g.add_node("extract_concepts", extract_concepts)
    g.add_node("generate_questions", generate_questions)
    g.add_node("validate_questions", validate_questions)

    g.add_edge(START, "extract_concepts")
    g.add_conditional_edges(
        "extract_concepts",
        _route_after_extract,
        {"generate": "generate_questions", "end": END},
    )
    g.add_edge("generate_questions", "validate_questions")
    g.add_conditional_edges(
        "validate_questions",
        _route_after_validate,
        {"regenerate": "generate_questions", "end": END},
    )
    return g.compile()
