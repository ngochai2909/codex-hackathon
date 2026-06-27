"""Route TEST ĐẦU RA — đo lại năng lực sau khi hết lộ trình, so với test đầu vào.

Cấu trúc giống test đầu vào (số câu/chủ đề = số câu đại diện), nhưng câu MỚI do AI sinh.
Bắt buộc mọi chủ đề (có câu đại diện) đã qua cửa ải (mastery_achieved) mới mở được.
KHÔNG cập nhật SkillState/EMA — bài đo lường thuần, chỉ ghi QuestionAttempt để chấm điểm.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agent.tutor_nodes import LLMUnavailable, generate_practice
from src.api.deps import get_current_user, get_db, get_owned_course
from src.db.models import (
    Concept,
    Course,
    FinalTestSession,
    PracticeSession,
    Question,
    QuestionAttempt,
    SkillState,
    User,
)
from src.services.activity import XP_TEST, log_activity
from src.services.final_test import compute_comparison
from src.services.learning_path import (
    PHASE_SPRINT,
    SPRINT_FOCUS_MASTERY,
    _phase,
    days_until_exam,
)

logger = logging.getLogger("api.final_test")

router = APIRouter(prefix="/courses/{course_id}/final-test", tags=["final-test"])

_LLM_BUSY = "Gia sư AI đang bận, vui lòng thử lại sau ít phút."


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class EligibilityOut(BaseModel):
    eligible: bool
    concepts_total: int
    concepts_passed: int
    pending_concepts: list[str]
    phase: str = "foundation"  # sprint | accelerate | foundation — quyết định ngưỡng mở thi


class FinalTestQuestion(BaseModel):
    question_id: int
    concept_id: int
    concept_name: str
    stem: str
    choices: list[str]
    cognitive_level: int


class FinalTestSessionOut(BaseModel):
    session_id: int
    session_no: int
    status: str
    questions: list[FinalTestQuestion]


class SubmitIn(BaseModel):
    question_id: int
    selected_index: int


class SubmitOut(BaseModel):
    is_correct: bool
    correct_index: int


class ScoreBlock(BaseModel):
    correct: int
    total: int
    score_percent: float


class ConceptComparison(BaseModel):
    concept_id: int
    concept_name: str
    diagnostic: ScoreBlock
    final: ScoreBlock
    delta_percent: float


class OverallComparison(BaseModel):
    diagnostic_percent: float
    final_percent: float
    delta_percent: float
    diagnostic_correct: int
    diagnostic_total: int
    final_correct: int
    final_total: int


class ResultOut(BaseModel):
    session_id: int
    session_no: int
    status: str
    per_concept: list[ConceptComparison]
    overall: OverallComparison


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _representative_concepts(db: Session, course_id: int) -> dict[int, tuple[str, int]]:
    """{concept_id: (concept_name, số câu is_representative)} cho các chủ đề có câu đại diện."""
    rows = db.execute(
        select(Concept.id, Concept.name, func.count(Question.id))
        .join(Question, Question.concept_id == Concept.id)
        .where(Concept.course_id == course_id, Question.is_representative.is_(True))
        .group_by(Concept.id, Concept.name)
    ).all()
    return {cid: (name, count) for cid, name, count in rows}


def _passed_concept_ids(db: Session, user_id, concept_ids: list[int]) -> set[int]:
    """Concept đã qua cửa ải: PracticeSession (session_no lớn nhất) có mastery_achieved=True."""
    if not concept_ids:
        return set()
    sessions = db.scalars(
        select(PracticeSession).where(
            PracticeSession.user_id == user_id,
            PracticeSession.concept_id.in_(concept_ids),
        )
    ).all()
    latest: dict[int, PracticeSession] = {}
    for s in sessions:
        cur = latest.get(s.concept_id)
        if cur is None or s.session_no > cur.session_no:
            latest[s.concept_id] = s
    return {cid for cid, s in latest.items() if s.mastery_achieved}


def _check_eligibility(db: Session, user_id, course_id: int) -> EligibilityOut:
    rep = _representative_concepts(db, course_id)
    concept_ids = list(rep.keys())
    passed = _passed_concept_ids(db, user_id, concept_ids)

    # Ngưỡng mở thi theo PHA ngày thi (tái dùng ngưỡng learning_path → một nguồn sự thật).
    course = db.get(Course, course_id)
    phase = _phase(days_until_exam(course.exam_date if course else None, date.today()))

    if phase == PHASE_SPRINT and concept_ids:
        # Cấp tốc (≤3 ngày): KHÔNG bắt qua hết — chỉ cần vá xong chủ đề YẾU NẶNG (<40%).
        # Chủ đề mastery ≥ 0.4 (hoặc đã qua cửa ải) coi như tạm đủ để vào thi.
        mastery = {
            cid: float(m)
            for cid, m in db.execute(
                select(SkillState.concept_id, SkillState.mastery).where(
                    SkillState.user_id == user_id,
                    SkillState.concept_id.in_(concept_ids),
                )
            ).all()
        }
        ok = {
            cid
            for cid in concept_ids
            if cid in passed or mastery.get(cid, 0.0) >= SPRINT_FOCUS_MASTERY
        }
    else:
        # Còn nhiều thời gian: giữ kỷ luật — phải qua cửa ải HẾT.
        ok = set(passed)

    pending = [rep[cid][0] for cid in concept_ids if cid not in ok]
    # Sát ngày thi (Cấp tốc): LUÔN cho thi để đo lực — pending chỉ để FE cảnh báo "nên ôn trước",
    # KHÔNG chặn. Còn nhiều thời gian thì giữ kỷ luật: phải làm xong (không còn pending) mới mở.
    eligible = bool(concept_ids) and (phase == PHASE_SPRINT or not pending)
    return EligibilityOut(
        eligible=eligible,
        concepts_total=len(concept_ids),
        concepts_passed=len(ok),
        pending_concepts=pending,
        phase=phase,
    )


def _session_questions(db: Session, sess: FinalTestSession) -> list[FinalTestQuestion]:
    """Bộ câu của phiên (ẩn answer_index), giữ thứ tự question_ids."""
    qids = list(sess.question_ids or [])
    if not qids:
        return []
    rows = db.execute(
        select(Question, Concept.name)
        .join(Concept, Question.concept_id == Concept.id)
        .where(Question.id.in_(qids))
    ).all()
    by_id = {q.id: (q, cname) for q, cname in rows}
    out: list[FinalTestQuestion] = []
    for qid in qids:
        item = by_id.get(qid)
        if item is None:
            continue
        q, cname = item
        out.append(FinalTestQuestion(
            question_id=q.id,
            concept_id=q.concept_id,
            concept_name=cname,
            stem=q.stem,
            choices=list(q.choices),
            cognitive_level=q.cognitive_level or 2,
        ))
    return out


def _diagnostic_baseline(db: Session, user_id, course_id: int) -> dict[int, tuple[int, int]]:
    """Điểm test đầu vào: với câu is_representative, lấy attempt SỚM NHẤT của user.

    {concept_id: (correct, total)} — total = số câu đại diện của concept.
    """
    rep_rows = db.execute(
        select(Question.id, Question.concept_id)
        .join(Concept, Question.concept_id == Concept.id)
        .where(Concept.course_id == course_id, Question.is_representative.is_(True))
    ).all()
    if not rep_rows:
        return {}

    qid_to_concept = {qid: cid for qid, cid in rep_rows}
    totals: dict[int, int] = {}
    for _, cid in rep_rows:
        totals[cid] = totals.get(cid, 0) + 1

    # Attempt sớm nhất per question (asc theo created_at, id → giữ bản ghi đầu tiên).
    earliest: dict[int, bool] = {}
    for a in db.scalars(
        select(QuestionAttempt)
        .where(
            QuestionAttempt.user_id == user_id,
            QuestionAttempt.question_id.in_(list(qid_to_concept.keys())),
        )
        .order_by(QuestionAttempt.created_at.asc(), QuestionAttempt.id.asc())
    ).all():
        if a.question_id not in earliest:
            earliest[a.question_id] = a.is_correct

    correct: dict[int, int] = {cid: 0 for cid in totals}
    for qid, is_ok in earliest.items():
        if is_ok:
            correct[qid_to_concept[qid]] += 1

    return {cid: (correct.get(cid, 0), totals[cid]) for cid in totals}


def _final_scores(db: Session, user_id, sess: FinalTestSession) -> dict[int, tuple[int, int]]:
    """Điểm test đầu ra: với câu trong session, lấy attempt của user, group theo concept."""
    qids = list(sess.question_ids or [])
    if not qids:
        return {}
    q_rows = db.execute(
        select(Question.id, Question.concept_id).where(Question.id.in_(qids))
    ).all()
    qid_to_concept = {qid: cid for qid, cid in q_rows}

    totals: dict[int, int] = {}
    for cid in qid_to_concept.values():
        totals[cid] = totals.get(cid, 0) + 1

    # Attempt mới nhất per question trong phiên (asc → bản ghi sau đè bản trước).
    latest: dict[int, bool] = {}
    for a in db.scalars(
        select(QuestionAttempt)
        .where(
            QuestionAttempt.user_id == user_id,
            QuestionAttempt.question_id.in_(qids),
        )
        .order_by(QuestionAttempt.created_at.asc(), QuestionAttempt.id.asc())
    ).all():
        latest[a.question_id] = a.is_correct

    correct: dict[int, int] = {cid: 0 for cid in totals}
    for qid, is_ok in latest.items():
        if is_ok:
            correct[qid_to_concept[qid]] += 1

    return {cid: (correct.get(cid, 0), totals[cid]) for cid in totals}


def _build_result(db: Session, user_id, course_id: int, sess: FinalTestSession) -> ResultOut:
    diagnostic = _diagnostic_baseline(db, user_id, course_id)
    final = _final_scores(db, user_id, sess)
    names = {
        cid: name
        for cid, name in db.execute(
            select(Concept.id, Concept.name).where(Concept.course_id == course_id)
        ).all()
    }
    cmp = compute_comparison(diagnostic, final, names)
    return ResultOut(
        session_id=sess.id,
        session_no=sess.session_no,
        status=sess.status,
        per_concept=[ConceptComparison(**c) for c in cmp["per_concept"]],
        overall=OverallComparison(**cmp["overall"]),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/eligibility", response_model=EligibilityOut)
def final_test_eligibility(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> EligibilityOut:
    """Kiểm tra đã đủ điều kiện mở test đầu ra (hết lộ trình) chưa."""
    return _check_eligibility(db, user.id, course.id)


@router.post("/start", response_model=FinalTestSessionOut)
async def final_test_start(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> FinalTestSessionOut:
    """Bắt đầu test đầu ra: AI sinh bộ câu mới (cùng cấu trúc đầu vào). 409 nếu chưa hết lộ trình."""
    elig = _check_eligibility(db, user.id, course.id)
    if not elig.eligible:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Chưa hoàn thành lộ trình. Các chủ đề chưa qua cửa ải: "
                + ", ".join(elig.pending_concepts)
                if elig.pending_concepts
                else "Chưa có chủ đề nào để làm test đầu ra."
            ),
        )

    # Đã có phiên đang làm dở → trả lại (không sinh trùng).
    existing = db.scalar(
        select(FinalTestSession)
        .where(
            FinalTestSession.user_id == user.id,
            FinalTestSession.course_id == course.id,
            FinalTestSession.status == "in_progress",
        )
        .order_by(FinalTestSession.session_no.desc())
        .limit(1)
    )
    if existing is not None:
        return FinalTestSessionOut(
            session_id=existing.id,
            session_no=existing.session_no,
            status=existing.status,
            questions=_session_questions(db, existing),
        )

    rep = _representative_concepts(db, course.id)
    concepts = {
        c.id: c
        for c in db.scalars(
            select(Concept).where(Concept.id.in_(list(rep.keys())))
        ).all()
    }

    # Sinh câu MỚI cho từng chủ đề song song (count = số câu đại diện của chủ đề).
    async def _gen(cid: int):
        name, count = rep[cid]
        return cid, await generate_practice(name, [], count)

    try:
        results = await asyncio.gather(*(_gen(cid) for cid in rep))
    except LLMUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY)

    question_ids: list[int] = []
    for cid, batch in results:
        if not batch:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY)
        for item in batch:
            q = Question(
                concept_id=cid,
                document_id=None,
                stem=item["stem"],
                choices=item["choices"],
                answer_index=item["answer_index"],
                cognitive_level=item["cognitive_level"],
                source="final_test",
                answer_source="ai",
                target_gap=None,
                is_representative=False,
            )
            db.add(q)
            db.flush()
            question_ids.append(q.id)

    max_no = db.scalar(
        select(func.max(FinalTestSession.session_no)).where(
            FinalTestSession.user_id == user.id,
            FinalTestSession.course_id == course.id,
        )
    ) or 0
    sess = FinalTestSession(
        user_id=user.id,
        course_id=course.id,
        session_no=max_no + 1,
        status="in_progress",
        question_ids=question_ids,
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)

    return FinalTestSessionOut(
        session_id=sess.id,
        session_no=sess.session_no,
        status=sess.status,
        questions=_session_questions(db, sess),
    )


@router.get("/current", response_model=FinalTestSessionOut)
def final_test_current(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> FinalTestSessionOut:
    """Lấy phiên test đầu ra đang làm dở (để resume). 404 nếu không có."""
    sess = db.scalar(
        select(FinalTestSession)
        .where(
            FinalTestSession.user_id == user.id,
            FinalTestSession.course_id == course.id,
            FinalTestSession.status == "in_progress",
        )
        .order_by(FinalTestSession.session_no.desc())
        .limit(1)
    )
    if sess is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không có phiên test đầu ra đang làm"
        )
    return FinalTestSessionOut(
        session_id=sess.id,
        session_no=sess.session_no,
        status=sess.status,
        questions=_session_questions(db, sess),
    )


@router.post("/submit", response_model=SubmitOut)
def final_test_submit(
    body: SubmitIn,
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SubmitOut:
    """Nộp 1 câu test đầu ra. Ghi QuestionAttempt, KHÔNG đụng SkillState/PracticeSession."""
    sess = db.scalar(
        select(FinalTestSession)
        .where(
            FinalTestSession.user_id == user.id,
            FinalTestSession.course_id == course.id,
            FinalTestSession.status == "in_progress",
        )
        .order_by(FinalTestSession.session_no.desc())
        .limit(1)
    )
    if sess is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không có phiên test đầu ra đang làm"
        )
    if body.question_id not in (sess.question_ids or []):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Câu không thuộc bài test đầu ra"
        )

    q = db.get(Question, body.question_id)
    if q is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    if not (0 <= body.selected_index < len(q.choices)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"selected_index ngoài phạm vi (0..{len(q.choices) - 1})",
        )

    is_correct = body.selected_index == q.answer_index
    db.add(QuestionAttempt(
        user_id=user.id,
        question_id=q.id,
        concept_id=q.concept_id,
        selected_index=body.selected_index,
        is_correct=is_correct,
    ))
    db.commit()
    return SubmitOut(is_correct=is_correct, correct_index=q.answer_index)


@router.post("/finish", response_model=ResultOut)
def final_test_finish(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ResultOut:
    """Kết thúc phiên test đầu ra → trả kết quả so sánh đầu vào/đầu ra."""
    sess = db.scalar(
        select(FinalTestSession)
        .where(
            FinalTestSession.user_id == user.id,
            FinalTestSession.course_id == course.id,
            FinalTestSession.status == "in_progress",
        )
        .order_by(FinalTestSession.session_no.desc())
        .limit(1)
    )
    if sess is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không có phiên test đầu ra đang làm"
        )
    sess.status = "completed"
    sess.completed_at = func.now()
    log_activity(db, user.id, "final_test", course_id=course.id, xp=XP_TEST, detail={"course": course.name})
    db.commit()
    db.refresh(sess)
    return _build_result(db, user.id, course.id, sess)


@router.get("/result", response_model=ResultOut)
def final_test_result(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ResultOut:
    """Kết quả so sánh của phiên test đầu ra mới nhất (đang làm hoặc đã xong)."""
    sess = db.scalar(
        select(FinalTestSession)
        .where(
            FinalTestSession.user_id == user.id,
            FinalTestSession.course_id == course.id,
        )
        .order_by(FinalTestSession.session_no.desc())
        .limit(1)
    )
    if sess is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Chưa có phiên test đầu ra nào"
        )
    return _build_result(db, user.id, course.id, sess)
