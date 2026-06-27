"""Pipeline BÓC ĐỀ (async, Cách B): text đề → câu thật → lưu DB CẤP KỲ ÔN.

Worker gọi `await run_exam_pipeline(db, document, text)` sau khi convert đề ra text.

Cách B (ADR-0007): chủ đề (`concepts`) gộp ở CẤP MÔN — nhiều đề cùng chủ đề dùng CHUNG 1
concept (tìm-hoặc-tạo theo tên chuẩn hoá). Câu (`questions`) truy về đề gốc qua `document_id`.
Bộ câu đại diện KHÔNG chọn ở đây mà ở `services.representative.select_course_representatives`
(chạy cuối, trên TOÀN BỘ câu của môn) → câu lưu ở pipeline để `is_representative=False`.

Idempotent (reprocess 1 đề): chỉ xóa câu CỦA ĐỀ ĐÓ; dọn chủ đề thành rỗng; KHÔNG đụng câu/chủ
đề của đề khác. Lỗi giữa chừng / 0 câu → raise để worker đánh dấu document failed.
"""
from __future__ import annotations

import logging
import re

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.agent.exam_graph import build_exam_graph
from src.agent.state import ExamState
from src.db.models import Concept, Document, Question
from src.services.representative import select_course_representatives

logger = logging.getLogger("agent.exam_pipeline")


def _normalize_topic(name: str | None) -> str:
    """Khóa gộp chủ đề: gọn khoảng trắng + chữ thường. 'Vòng  Lặp ' == 'vòng lặp'."""
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def _prune_empty_concepts(db: Session, course_id: int) -> None:
    """Xóa chủ đề của môn không còn câu nào (vd reprocess đổi tên chủ đề)."""
    empty_ids = db.scalars(
        select(Concept.id)
        .outerjoin(Question, Question.concept_id == Concept.id)
        .where(Concept.course_id == course_id, Question.id.is_(None))
    ).all()
    if empty_ids:
        db.execute(delete(Concept).where(Concept.id.in_(empty_ids)))


async def run_exam_pipeline(db: Session, document: Document, text: str) -> None:
    """Điều phối: text đề → câu thật → lưu DB (chủ đề gộp cấp môn) → chọn lại bộ đại diện."""
    course_id = document.course_id

    # Idempotent: bóc lại đề này chỉ xóa câu CỦA ĐỀ NÀY (không đụng đề khác / chủ đề chung).
    db.execute(delete(Question).where(Question.document_id == document.id))

    state: ExamState = {
        "document_id": str(document.id),
        "course_id": str(course_id),
        "raw_text": text,
        "questions": [],
        "topics": [],
        "warnings": [],
        "errors": [],
    }
    state = await build_exam_graph().ainvoke(state)
    questions = state.get("questions", [])
    if not questions:
        _prune_empty_concepts(db, course_id)
        db.commit()
        raise RuntimeError(
            f"Không bóc được câu hỏi từ đề {document.id}. Lỗi: {state.get('errors')}"
        )

    # Tìm-hoặc-tạo chủ đề CẤP MÔN theo tên chuẩn hoá (gộp giữa các đề).
    existing = db.scalars(select(Concept).where(Concept.course_id == course_id)).all()
    by_norm: dict[str, Concept] = {_normalize_topic(c.name): c for c in existing}

    def _get_or_create_concept(topic_name: str) -> Concept:
        key = _normalize_topic(topic_name) or "chưa phân loại"
        concept = by_norm.get(key)
        if concept is None:
            concept = Concept(
                course_id=course_id,
                document_id=document.id,  # đề "khai sinh" chủ đề (chỉ để tham chiếu)
                name=(topic_name or "Chưa phân loại").strip() or "Chưa phân loại",
            )
            db.add(concept)
            db.flush()  # lấy concept.id
            by_norm[key] = concept
        return concept

    q_count = 0
    for q in questions:
        concept = _get_or_create_concept(q.get("topic") or "Chưa phân loại")
        db.add(
            Question(
                concept_id=concept.id,
                document_id=document.id,  # truy câu về đề gốc
                stem=q["stem"],
                choices=q["choices"],
                answer_index=q["answer_index"],
                cognitive_level=q.get("cognitive_level"),
                source=q.get("source", "original"),
                answer_source=q.get("answer_source", "ai"),
                answer_confidence=q.get("confidence", "medium"),
                choice_misconception_tags=q.get("choice_misconception_tags"),
                is_representative=False,  # bộ đại diện do select_course_representatives quyết
            )
        )
        q_count += 1

    # Flush câu hỏi TRƯỚC khi prune: session autoflush=False nên nếu không flush, prune sẽ thấy
    # các chủ đề vừa tạo là "rỗng" (câu còn pending) → xóa nhầm → vỡ FK lúc commit.
    db.flush()
    _prune_empty_concepts(db, course_id)
    db.commit()

    # Chọn lại bộ đại diện trên TOÀN BỘ câu của môn (gộp mọi đề). Idempotent.
    summary = await select_course_representatives(db, course_id)
    logger.info(
        "exam_pipeline: đề %s lưu %d câu. Bộ đại diện môn %s: %s. Cảnh báo: %s. Lỗi phụ: %s",
        document.id,
        q_count,
        course_id,
        summary,
        state.get("warnings"),
        state.get("errors"),
    )
