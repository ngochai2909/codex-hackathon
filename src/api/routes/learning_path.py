"""Route learning-path (T3.1) — trả lộ trình ôn ưu tiên + readiness của 1 môn."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from src.api.deps import get_current_user, get_db
from src.db.models import Course, User
from src.models.schemas import LearningPathItemOut, LearningPathOut
from src.services.learning_path import compute_learning_path

router = APIRouter(tags=["learning-path"])


@router.get("/courses/{course_id}/learning-path", response_model=LearningPathOut)
def get_learning_path(
    course_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> LearningPathOut:
    course = db.get(Course, course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy môn học")

    result = compute_learning_path(db, user.id, course)
    return LearningPathOut(
        readiness=result.readiness,
        days_until_exam=result.days_until_exam,
        phase=result.phase,
        phase_label=result.phase_label,
        strategy=result.strategy,
        items=[LearningPathItemOut(**vars(it)) for it in result.items],
    )
