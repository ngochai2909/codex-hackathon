"""Graph LangGraph cho pipeline BÓC ĐỀ (exam-driven, ADR-0007).

Luồng (MỐC 1 — happy path):
    START → extract_questions → (có câu?) → determine_answers → tag_questions → END
              └── (không câu) ───────────────────────────────────────────────→ END

MỐC 2 sẽ chèn thêm select_representative (EX6) + generate_supplementary (EX7) trước END.
Phần lưu DB nằm ở exam_pipeline.py (tách I/O khỏi orchestration — giống graph.py concept).
"""
from __future__ import annotations

from functools import lru_cache

from langgraph.graph import END, START, StateGraph

from src.agent.exam_nodes import determine_answers, extract_questions, tag_misconceptions, tag_questions
from src.agent.state import ExamState


def _route_after_extract(state: ExamState) -> str:
    """Có câu thì xác định đáp án; không thì dừng (khỏi tốn LLM)."""
    return "determine" if state.get("questions") else "end"


@lru_cache  # compile 1 lần, tái dùng cho mọi đề
def build_exam_graph():  # noqa: ANN201 — kiểu CompiledStateGraph nội bộ của langgraph
    g = StateGraph(ExamState)
    g.add_node("extract_questions", extract_questions)
    g.add_node("determine_answers", determine_answers)
    g.add_node("tag_questions", tag_questions)
    g.add_node("tag_misconceptions", tag_misconceptions)

    g.add_edge(START, "extract_questions")
    g.add_conditional_edges(
        "extract_questions",
        _route_after_extract,
        {"determine": "determine_answers", "end": END},
    )
    g.add_edge("determine_answers", "tag_questions")
    g.add_edge("tag_questions", "tag_misconceptions")
    g.add_edge("tag_misconceptions", END)
    return g.compile()
