"""Route courses — CRUD tối thiểu cho môn học (cần trước khi upload tài liệu)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.api.deps import get_current_user, get_db
from src.db.models import Concept, Course, Document, QuestionAttempt, User
from src.ingestion import storage
from src.models.schemas import CourseIn, CourseOut, CourseUpdate
from src.services.activity import log_activity
from src.services.learning_path import compute_learning_path

router = APIRouter(prefix="/courses", tags=["courses"])


def _course_out(db: Session, user: User, course: Course) -> CourseOut:
    """Dựng CourseOut kèm các trường tính sẵn cho thẻ môn (counts/flags/readiness).

    MVP: tính mỗi môn ~vài query; với số môn nhỏ là chấp nhận được.
    """
    cid = course.id
    concept_ids = select(Concept.id).where(Concept.course_id == cid)
    document_count = db.scalar(
        select(func.count()).select_from(Document).where(Document.course_id == cid)
    ) or 0
    processing = bool(db.scalar(
        select(func.count())
        .select_from(Document)
        .where(Document.course_id == cid, Document.status.in_(("pending", "processing")))
    ) or 0)
    concept_count = db.scalar(
        select(func.count()).select_from(Concept).where(Concept.course_id == cid)
    ) or 0
    attempts = db.scalar(
        select(func.count())
        .select_from(QuestionAttempt)
        .where(QuestionAttempt.user_id == user.id, QuestionAttempt.concept_id.in_(concept_ids))
    ) or 0
    readiness = compute_learning_path(db, user.id, course).readiness
    return CourseOut(
        id=course.id,
        name=course.name,
        category=course.category,
        exam_date=course.exam_date,
        target_grade=course.target_grade,
        created_at=course.created_at,
        document_count=document_count,
        concept_count=concept_count,
        has_documents=document_count > 0,
        has_diagnostic_done=attempts > 0,
        processing=processing,
        exam_confirmed=course.exam_confirmed_at is not None,
        readiness=readiness,
    )


@router.post("", response_model=CourseOut, status_code=status.HTTP_201_CREATED)
def create_course(
    body: CourseIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Course:
    course = Course(
        owner_id=user.id,
        name=body.name,
        category=body.category,
        exam_date=body.exam_date,
        target_grade=body.target_grade,
    )
    db.add(course)
    db.flush()
    log_activity(db, user.id, "course_created", course_id=course.id, detail={"name": course.name})
    db.commit()
    db.refresh(course)
    return _course_out(db, user, course)


@router.get("", response_model=list[CourseOut])
def list_courses(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[CourseOut]:
    courses = db.scalars(
        select(Course).where(Course.owner_id == user.id).order_by(Course.created_at.desc())
    )
    return [_course_out(db, user, c) for c in courses]


def _get_owned_course(course_id: int, user: User, db: Session) -> Course:
    course = db.get(Course, course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy môn học")
    return course


@router.get("/{course_id}", response_model=CourseOut)
def get_course(
    course_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> CourseOut:
    return _course_out(db, user, _get_owned_course(course_id, user, db))


@router.patch("/{course_id}", response_model=CourseOut)
def update_course(
    course_id: int,
    body: CourseUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> CourseOut:
    course = _get_owned_course(course_id, user, db)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(course, field, value)
    db.commit()
    db.refresh(course)
    return _course_out(db, user, course)


@router.delete("/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_course(
    course_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> None:
    course = _get_owned_course(course_id, user, db)
    # Dọn file vật lý của mọi tài liệu thuộc môn trước khi xóa (DB cascade lo phần row).
    for storage_path in db.scalars(
        select(Document.storage_path).where(Document.course_id == course_id)
    ):
        storage.delete_document(storage_path)
    db.delete(course)
    db.commit()
