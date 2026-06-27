"""Service GIA SƯ: bắt bệnh (gom câu sai → lỗ hổng) cho pha Giảng.

Logic LLM nằm ở agent/tutor_nodes.py; ở đây chỉ truy DB + ghép dữ liệu.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.agent.tutor_nodes import detect_gaps_llm
from src.db.models import Concept, Question, QuestionAttempt

# Số câu sai gần nhất dùng để bắt bệnh (đủ để rút lỗ hổng, không tốn token).
_MAX_WRONG = 12


async def detect_gaps(db: Session, user_id, concept: Concept) -> list[str]:
    """Gom câu user làm SAI trong chủ đề → danh sách lỗ hổng (qua LLM). Chưa sai câu nào → []."""
    rows = db.execute(
        select(Question, QuestionAttempt.selected_index)
        .join(QuestionAttempt, QuestionAttempt.question_id == Question.id)
        .where(
            QuestionAttempt.user_id == user_id,
            QuestionAttempt.concept_id == concept.id,
            QuestionAttempt.is_correct.is_(False),
        )
        .order_by(QuestionAttempt.created_at.desc())
        .limit(_MAX_WRONG)
    ).all()
    if not rows:
        return []

    items: list[str] = []
    seen_q: set[int] = set()
    for q, selected in rows:
        if q.id in seen_q:  # 1 câu sai nhiều lần → lấy 1
            continue
        seen_q.add(q.id)
        choices = "\n".join(f"  [{i}] {c}" for i, c in enumerate(q.choices))
        correct = q.answer_index
        items.append(
            f"Câu: {q.stem}\n{choices}\nĐáp án đúng: [{correct}] · Người học chọn: [{selected}]"
        )
    return await detect_gaps_llm(items)
