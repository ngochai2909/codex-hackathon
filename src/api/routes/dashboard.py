"""Route dashboard — thống kê tiến độ học tổng hợp theo môn."""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.api.deps import get_current_user, get_db
from src.db.models import (
    Concept,
    Course,
    LearningPath,
    PracticeSession,
    Question,
    QuestionAttempt,
    SkillState,
    User,
)
from src.services.mastery import reconcile

router = APIRouter(prefix="/courses", tags=["dashboard"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class ConceptProgress(BaseModel):
    concept_id: int
    concept_name: str
    # EMA mastery (dùng cho dashboard, không phải mastery gate)
    mastery: float
    skill_status: str                    # weak / learning / mastered
    total_attempts: int
    correct_attempts: int
    # Learning path
    learning_path_position: int | None
    # Practice v2 session
    practice_status: str                 # not_started / active / paused / passed
    practice_mastery_achieved: bool
    practice_window_score: float
    active_gap_count: int
    total_questions_practiced: int


class CourseSummary(BaseModel):
    total_concepts: int
    mastered_count: int                  # skill_status = mastered
    learning_count: int                  # skill_status = learning
    weak_count: int                      # skill_status = weak hoặc chưa làm
    passed_count: int                    # practice mastery_achieved = True
    overall_mastery: float               # trung bình EMA mastery
    days_until_exam: int | None


class DashboardOut(BaseModel):
    course_id: int
    course_name: str
    exam_date: date | None
    target_grade: str | None
    summary: CourseSummary
    concepts: list[ConceptProgress]


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------

@router.get("/{course_id}/dashboard", response_model=DashboardOut)
def get_dashboard(
    course_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> DashboardOut:
    """Tổng hợp tiến độ học: EMA mastery + practice v2 + learning path theo môn."""
    course = db.get(Course, course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy môn học")

    concepts = db.scalars(
        select(Concept).where(Concept.course_id == course_id)
    ).all()
    if not concepts:
        return DashboardOut(
            course_id=course_id,
            course_name=course.name,
            exam_date=course.exam_date,
            target_grade=course.target_grade,
            summary=CourseSummary(
                total_concepts=0,
                mastered_count=0,
                learning_count=0,
                weak_count=0,
                passed_count=0,
                overall_mastery=0.0,
                days_until_exam=_days_until(course.exam_date),
            ),
            concepts=[],
        )

    concept_ids = [c.id for c in concepts]

    # Batch-load skill states
    skill_map: dict[int, SkillState] = {
        s.concept_id: s
        for s in db.scalars(
            select(SkillState).where(
                SkillState.user_id == user.id,
                SkillState.concept_id.in_(concept_ids),
            )
        ).all()
    }

    # Batch-load practice sessions (lấy session mới nhất mỗi concept)
    all_sessions = db.scalars(
        select(PracticeSession).where(
            PracticeSession.user_id == user.id,
            PracticeSession.concept_id.in_(concept_ids),
        )
    ).all()
    session_map: dict[int, PracticeSession] = {}
    for sess in all_sessions:
        existing = session_map.get(sess.concept_id)
        if existing is None or sess.session_no > existing.session_no:
            session_map[sess.concept_id] = sess

    # Batch-load learning path positions
    path_map: dict[int, int] = {
        lp.concept_id: lp.position
        for lp in db.scalars(
            select(LearningPath).where(
                LearningPath.user_id == user.id,
                LearningPath.course_id == course_id,
            )
        ).all()
    }

    concept_rows: list[ConceptProgress] = []
    total_mastery = 0.0
    mastered_count = learning_count = weak_count = passed_count = 0

    for concept in sorted(concepts, key=lambda c: path_map.get(c.id, 9999)):
        skill = skill_map.get(concept.id)
        sess = session_map.get(concept.id)

        mastery = float(skill.mastery) if skill else 0.0
        skill_status = skill.status if skill else "weak"
        total_attempts = skill.total_attempts if skill else 0
        correct_attempts = skill.correct_attempts if skill else 0

        # Practice session state
        if sess is None:
            practice_status = "not_started"
        elif sess.mastery_achieved or sess.status == "passed":
            practice_status = "passed"
        elif sess.status == "active":
            practice_status = "active"
        else:
            practice_status = "paused"

        practice_mastery = sess.mastery_achieved if sess else False
        window_score = sess.window_score_percent if sess else 0.0
        active_gap_count = len(sess.active_gaps or []) if sess else 0
        total_practiced = sess.total_questions_in_session if sess else 0

        # Cửa ải là chuẩn: đã qua → mastery hiển thị tối thiểu 80%, status='mastered'.
        mastery, skill_status = reconcile(mastery, skill_status, practice_mastery)

        # Counters
        total_mastery += mastery
        if skill_status == "mastered":
            mastered_count += 1
        elif skill_status == "learning":
            learning_count += 1
        else:
            weak_count += 1
        if practice_mastery:
            passed_count += 1

        concept_rows.append(ConceptProgress(
            concept_id=concept.id,
            concept_name=concept.name,
            mastery=round(mastery, 4),
            skill_status=skill_status,
            total_attempts=total_attempts,
            correct_attempts=correct_attempts,
            learning_path_position=path_map.get(concept.id),
            practice_status=practice_status,
            practice_mastery_achieved=practice_mastery,
            practice_window_score=round(window_score, 4),
            active_gap_count=active_gap_count,
            total_questions_practiced=total_practiced,
        ))

    n = len(concepts)
    return DashboardOut(
        course_id=course_id,
        course_name=course.name,
        exam_date=course.exam_date,
        target_grade=course.target_grade,
        summary=CourseSummary(
            total_concepts=n,
            mastered_count=mastered_count,
            learning_count=learning_count,
            weak_count=weak_count,
            passed_count=passed_count,
            overall_mastery=round(total_mastery / n, 4) if n else 0.0,
            days_until_exam=_days_until(course.exam_date),
        ),
        concepts=concept_rows,
    )


def _days_until(exam_date: date | None) -> int | None:
    if exam_date is None:
        return None
    delta = exam_date - datetime.now(timezone.utc).date()
    return delta.days
