"""Route diagnostic — nộp câu trả lời, nhận phản hồi, cập nhật mastery.

Luồng:
    POST /diagnostic/submit  ->  ghi QuestionAttempt + cập nhật SkillState
    GET  /diagnostic/skill-state/{course_id}  ->  trạng thái mastery theo course
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from src.agent.tutor_nodes import aexplain
from src.api.deps import get_current_user, get_db
from src.db.models import Concept, Course, PracticeSession, Question, QuestionAttempt, SkillState, User
from src.services.activity import XP_MASTERED, log_activity, xp_for_answer
from src.services.mastery import achieved_concept_ids, reconcile

logger = logging.getLogger("api.diagnostic")

router = APIRouter(prefix="/diagnostic", tags=["diagnostic"])

# Ngưỡng mastery (0-1): tích lũy theo công thức EMA đơn giản
_MASTERY_CORRECT_DELTA = 0.15
_MASTERY_WRONG_DELTA = 0.10
_MASTERY_LEARNING_THRESHOLD = 0.4
_MASTERY_MASTERED_THRESHOLD = 0.75


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class SubmitAnswerIn(BaseModel):
    question_id: int
    selected_index: int
    elapsed_ms: int | None = None  # thời gian làm câu (FE đo) → tính "phút ôn"


class SubmitAnswerOut(BaseModel):
    is_correct: bool
    correct_index: int
    citation: dict | None = None
    mastery: float
    status: str  # weak / learning / mastered
    # XII.4 "luồng riêng": True khi user làm đúng TOÀN BỘ câu đại diện → mastery ngay
    diagnostic_mastery: bool = False


class SkillStateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    concept_id: int
    concept_name: str
    mastery: float
    status: str
    total_attempts: int
    correct_attempts: int
    correct_streak: int
    last_practiced_at: datetime | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _update_skill_state(
    db: Session,
    user_id,
    concept_id: int,
    is_correct: bool,
) -> SkillState:
    """Cập nhật SkillState với EMA, an toàn khi có submit đồng thời.

    Tránh race của check-then-insert: INSERT ... ON CONFLICT DO NOTHING để đảm bảo
    dòng tồn tại, rồi SELECT ... FOR UPDATE khóa dòng cho read-modify-write.
    """
    db.execute(
        pg_insert(SkillState)
        .values(user_id=user_id, concept_id=concept_id)
        .on_conflict_do_nothing(index_elements=["user_id", "concept_id"])
    )
    skill = db.scalar(
        select(SkillState)
        .where(SkillState.user_id == user_id, SkillState.concept_id == concept_id)
        .with_for_update()
    )

    skill.total_attempts += 1
    if is_correct:
        skill.correct_attempts += 1
        skill.correct_streak += 1
        new_mastery = float(skill.mastery) + _MASTERY_CORRECT_DELTA * (1 - float(skill.mastery))
    else:
        skill.correct_streak = 0
        new_mastery = float(skill.mastery) - _MASTERY_WRONG_DELTA * float(skill.mastery)

    skill.mastery = round(max(0.0, min(1.0, new_mastery)), 4)
    skill.last_practiced_at = datetime.now(timezone.utc)

    # Cập nhật status dựa trên ngưỡng
    if float(skill.mastery) >= _MASTERY_MASTERED_THRESHOLD:
        skill.status = "mastered"
    elif float(skill.mastery) >= _MASTERY_LEARNING_THRESHOLD:
        skill.status = "learning"
    else:
        skill.status = "weak"

    return skill


def _set_diagnostic_mastery(db: Session, user_id, concept_id: int) -> None:
    """XII.4: đặt mastery_achieved = True trên PracticeSession hiện tại (hoặc tạo mới).

    Chỉ gọi khi user hoàn thành tất cả câu is_representative mà không sai câu nào.
    Không commit — caller chịu trách nhiệm commit.
    """
    sess = db.scalar(
        select(PracticeSession)
        .where(
            PracticeSession.user_id == user_id,
            PracticeSession.concept_id == concept_id,
        )
        .order_by(PracticeSession.session_no.desc())
        .with_for_update()
    )

    if sess is None:
        db.add(PracticeSession(
            user_id=user_id,
            concept_id=concept_id,
            session_no=1,
            mastery_achieved=True,
            status="passed",
        ))
    elif not sess.mastery_achieved:
        sess.mastery_achieved = True
        sess.status = "passed"


def _check_diagnostic_mastery(
    db: Session,
    user_id,
    concept_id: int,
    current_question_id: int,
    current_is_correct: bool,
) -> bool:
    """XII.4: Kiểm tra xem user đã làm đúng TOÀN BỘ câu is_representative của concept chưa.

    Gộp kết quả câu HIỆN TẠI (chưa commit) với lịch sử câu khác trong DB.
    Trả về True chỉ khi tất cả câu đại diện đều có lần trả lời đúng gần nhất.
    """
    rep_q_ids: list[int] = list(db.scalars(
        select(Question.id).where(
            Question.concept_id == concept_id,
            Question.is_representative.is_(True),
        )
    ).all())

    if not rep_q_ids:
        return False

    # Lấy toàn bộ attempt lịch sử (thứ tự mới nhất trước), lọc theo câu đại diện
    past_attempts = db.scalars(
        select(QuestionAttempt)
        .where(
            QuestionAttempt.user_id == user_id,
            QuestionAttempt.question_id.in_(rep_q_ids),
        )
        .order_by(QuestionAttempt.created_at.desc())
    ).all()

    # Kết quả gần nhất per question (từ DB, chưa gồm câu hiện tại)
    latest: dict[int, bool] = {}
    for a in past_attempts:
        if a.question_id not in latest:
            latest[a.question_id] = a.is_correct

    # Ghi đè bằng kết quả câu hiện tại (chưa commit vào DB)
    latest[current_question_id] = current_is_correct

    return len(latest) == len(rep_q_ids) and all(latest.values())


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/submit", response_model=SubmitAnswerOut)
def submit_answer(
    body: SubmitAnswerIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SubmitAnswerOut:
    """Nộp câu trả lời, ghi attempt, cập nhật mastery, trả về kết quả."""
    question = db.get(Question, body.question_id)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")

    # Kiểm tra ownership qua concept -> course
    concept = db.get(Concept, question.concept_id)
    if concept is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy concept")
    course = db.get(Course, concept.course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Không có quyền truy cập")

    if not (0 <= body.selected_index < len(question.choices)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"selected_index ngoài phạm vi (0..{len(question.choices) - 1})",
        )

    is_correct = body.selected_index == question.answer_index

    # Ghi attempt
    attempt = QuestionAttempt(
        user_id=user.id,
        question_id=question.id,
        concept_id=question.concept_id,
        selected_index=body.selected_index,
        is_correct=is_correct,
    )
    db.add(attempt)

    # Cập nhật skill state
    skill = _update_skill_state(db, user.id, question.concept_id, is_correct)

    # Gamification: ghi hoạt động trả lời (XP + thời gian).
    log_activity(
        db, user.id, "answer",
        course_id=concept.course_id, concept_id=question.concept_id,
        xp=xp_for_answer(is_correct),
        duration_seconds=round((body.elapsed_ms or 0) / 1000),
        detail={"is_correct": is_correct, "concept": concept.name, "phase": "diagnostic"},
    )

    # XII.4 "luồng riêng": làm đúng hết câu đại diện → mastery ngay, không cần luyện
    diagnostic_mastery = False
    if question.is_representative and _check_diagnostic_mastery(
        db, user.id, question.concept_id, question.id, is_correct
    ):
        diagnostic_mastery = True
        _set_diagnostic_mastery(db, user.id, question.concept_id)
        log_activity(
            db, user.id, "mastered",
            course_id=concept.course_id, concept_id=question.concept_id,
            xp=XP_MASTERED, detail={"concept": concept.name},
        )
        logger.info(
            "XII.4 luồng riêng: user=%s concept=%s → mastery_achieved=True",
            user.id, question.concept_id,
        )

    db.commit()

    return SubmitAnswerOut(
        is_correct=is_correct,
        correct_index=question.answer_index,
        citation=question.citation,
        mastery=float(skill.mastery),
        status=skill.status,
        diagnostic_mastery=diagnostic_mastery,
    )


class ExplainIn(BaseModel):
    question_id: int
    selected_index: int


class _ChoiceAnalysis(BaseModel):
    index: int
    why: str


class ExplainOut(BaseModel):
    is_correct: bool
    correct_index: int
    explanation: str
    choice_analysis: list[_ChoiceAnalysis] = []


@router.post("/explain", response_model=ExplainOut)
async def explain_answer(
    body: ExplainIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ExplainOut:
    """Gia sư giải thích 1 câu (M0 xem lại bài thi). Đúng/sai từ DB; lời giải do LLM (aexplain)."""
    question = db.get(Question, body.question_id)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    concept = db.get(Concept, question.concept_id)
    course = db.get(Course, concept.course_id) if concept else None
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")

    is_correct = body.selected_index == question.answer_index
    explanation, analysis = await aexplain(
        question.stem, list(question.choices), question.answer_index, body.selected_index
    )
    return ExplainOut(
        is_correct=is_correct,
        correct_index=question.answer_index,
        explanation=explanation,
        choice_analysis=[_ChoiceAnalysis(**a) for a in analysis],
    )


@router.get("/skill-state/{course_id}", response_model=list[SkillStateOut])
def get_skill_state(
    course_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[SkillStateOut]:
    """Trả về trạng thái mastery của user cho tất cả concept trong course."""
    course = db.get(Course, course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy môn học")

    concepts = db.scalars(
        select(Concept).where(Concept.course_id == course_id)
    ).all()

    concept_map = {c.id: c for c in concepts}
    if not concept_map:
        return []

    skill_states = db.scalars(
        select(SkillState).where(
            SkillState.user_id == user.id,
            SkillState.concept_id.in_(concept_map.keys()),
        )
    ).all()

    # Trả về tất cả concepts, kể cả chưa có skill_state (mặc định weak/0)
    result: list[SkillStateOut] = []
    practiced_concept_ids = {s.concept_id for s in skill_states}
    # Cửa ải là chuẩn: đã qua → mastery hiển thị tối thiểu 80%, status='mastered'.
    achieved = achieved_concept_ids(db, user.id, list(concept_map.keys()))

    for s in skill_states:
        concept = concept_map.get(s.concept_id)
        m, st = reconcile(float(s.mastery), s.status, s.concept_id in achieved)
        result.append(
            SkillStateOut(
                concept_id=s.concept_id,
                concept_name=concept.name if concept else "",
                mastery=m,
                status=st,
                total_attempts=s.total_attempts,
                correct_attempts=s.correct_attempts,
                correct_streak=s.correct_streak,
                last_practiced_at=s.last_practiced_at,
            )
        )

    # Thêm concept chưa làm bài nào
    for concept_id, concept in concept_map.items():
        if concept_id not in practiced_concept_ids:
            result.append(
                SkillStateOut(
                    concept_id=concept_id,
                    concept_name=concept.name,
                    mastery=0.0,
                    status="weak",
                    total_attempts=0,
                    correct_attempts=0,
                    correct_streak=0,
                    last_practiced_at=None,
                )
            )

    result.sort(key=lambda x: x.mastery)  # yếu nhất trước
    return result
