"""Route exam-driven (Cách B, ADR-0007): preview + xác nhận bóc đề CẤP KỲ ÔN, reprocess 1 đề.

B4 (xác nhận) ở cấp môn vì chủ đề & bộ câu đại diện gộp từ nhiều đề. Reprocess vẫn theo từng đề.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.api.deps import get_current_user, get_db, get_owned_course
from src.db.models import Concept, Course, Document, Question, User
from src.models.schemas import (
    ExamCountsOut,
    ExamExtractionOut,
    ExamQuestionOut,
    ExamTopicOut,
    UploadAccepted,
)
from src.worker.queue import enqueue_process_document

router = APIRouter(tags=["exam"])


def _aggregate_status(statuses: list[str]) -> str:
    """Gộp trạng thái nhiều đề của môn cho màn Analyzing/Review."""
    if not statuses:
        return "pending"
    if any(s in ("pending", "processing") for s in statuses):
        return "processing"
    if all(s == "failed" for s in statuses):
        return "failed"
    return "done"  # có ít nhất 1 đề xong


@router.get("/courses/{course_id}/exam-extraction", response_model=ExamExtractionOut)
def get_course_exam_extraction(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
) -> ExamExtractionOut:
    """Preview bóc đề CẢ kỳ ôn (B4): chủ đề đã gộp + bộ câu đại diện + nhãn nguồn/mức tư duy."""
    statuses = list(db.scalars(select(Document.status).where(Document.course_id == course.id)))

    topic_rows = db.execute(
        select(Concept.id, Concept.name, func.count(Question.id))
        .outerjoin(Question, Question.concept_id == Concept.id)
        .where(Concept.course_id == course.id)
        .group_by(Concept.id, Concept.name)
        .order_by(Concept.id.asc())
    ).all()
    topics = [
        ExamTopicOut(concept_id=cid, name=name, question_count=cnt) for cid, name, cnt in topic_rows
    ]

    rep = list(
        db.scalars(
            select(Question)
            .join(Concept, Question.concept_id == Concept.id)
            .where(Concept.course_id == course.id, Question.is_representative.is_(True))
            .order_by(Question.concept_id.asc(), Question.id.asc())
        )
    )
    questions = [
        ExamQuestionOut(
            id=q.id,
            concept_id=q.concept_id,
            stem=q.stem,
            choices=q.choices,
            answer_index=None,  # KHÔNG lộ đáp án ở màn xác nhận (tránh spoil bài chẩn đoán)
            cognitive_level=q.cognitive_level,
            source=q.source,
            answer_source=q.answer_source,
            answer_confidence=q.answer_confidence,
        )
        for q in rep
    ]
    counts = ExamCountsOut(
        total_extracted=sum(t.question_count for t in topics),
        total_representative=len(questions),
        topics=len(topics),
        generated=sum(1 for q in rep if q.source == "generated"),
    )
    return ExamExtractionOut(
        status=_aggregate_status(statuses),
        topics=topics,
        questions=questions,
        counts=counts,
        warnings=[],  # TODO(M3): persist cảnh báo "đã bỏ N câu" để hiện ở đây
    )


@router.post("/courses/{course_id}/confirm", status_code=status.HTTP_204_NO_CONTENT)
def confirm_course_extraction(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
) -> None:
    """B4: xác nhận bộ câu đại diện → mở cổng cho diagnostic (set courses.exam_confirmed_at)."""
    has_rep = db.scalar(
        select(Question.id)
        .join(Concept, Question.concept_id == Concept.id)
        .where(Concept.course_id == course.id, Question.is_representative.is_(True))
        .limit(1)
    )
    if not has_rep:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Chưa có bộ câu đại diện để xác nhận (đề chưa bóc xong?)",
        )
    course.exam_confirmed_at = datetime.now(timezone.utc)
    db.commit()


@router.post(
    "/documents/{document_id}/reprocess",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reprocess_document(
    document_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> UploadAccepted:
    """Bóc lại 1 đề (người dùng thấy sai). Reset trạng thái + enqueue lại; hủy xác nhận cũ của môn."""
    doc = db.get(Document, document_id)
    if doc is None or doc.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu")
    doc.status = "pending"
    doc.error = None
    # Bóc lại → bộ đại diện sẽ đổi → hủy xác nhận cũ để người dùng xác nhận lại.
    course = db.get(Course, doc.course_id)
    if course is not None:
        course.exam_confirmed_at = None
    db.commit()

    await enqueue_process_document(doc.id)
    return UploadAccepted(document_id=doc.id, status=doc.status)
