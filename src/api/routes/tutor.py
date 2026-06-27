"""Route ÔN LUYỆN + GIA SƯ.

v1 (cũ, giữ để không break FE): /concepts/{id}/lesson · practice/next · /practice/submit
v2 (mới, spec FINAL v3): /concepts/{id}/practice/v2/* — pool tích lũy + Mastery Gate 2 điều kiện

Field trả về snake_case; FE tự đổi camelCase ở lib/api.ts.
"""
from __future__ import annotations

import asyncio
import logging
import uuid as _uuid
from datetime import datetime, timezone
#test
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from src.agent.tutor_nodes import (
    LLMUnavailable,
    aexplain,
    generate_lesson,
    generate_practice,
    generate_practice_for_gap,
)
from src.api.deps import get_current_user, get_db
from src.api.routes.diagnostic import _update_skill_state
from src.db.session import SessionLocal
from src.db.models import Concept, Course, PracticeSession, Question, QuestionAttempt, SkillState, User
from src.services.practice_loop import (
    apply_mini_streak_update,
    calculate_window_score,
    check_mastery_gate,
    detect_gap_from_answer,
    ensure_pool_has_enough_questions,
    pick_next_question,
    update_no_progress_counter,
    _LIMIT_1_MAX_GAPS,
    _LIMIT_2_SOFT_QUESTIONS,
    _LIMIT_3_NO_PROGRESS_ROUNDS,
)
from src.agent.misconceptions import is_specific
from src.services.activity import XP_MASTERED, log_activity, xp_for_answer
from src.services.tutor import detect_gaps

logger = logging.getLogger("api.tutor")

router = APIRouter(tags=["tutor"])

TUTOR_ROUND_SIZE = 5      # số câu MỤC TIÊU mỗi vòng (LLM có thể trả ít hơn → đếm theo câu thật)
TUTOR_PASS = 0.80         # cửa ải: mastery ≥ 80% → đã nắm chủ đề

# Thông điệp khi gia sư AI hỏng → trả 503 (errorCode LLM_TIMEOUT) cho FE hiện nút "Thử lại".
_LLM_BUSY = "Gia sư AI đang bận, vui lòng thử lại sau ít phút."


# ---------------------------------------------------------------------------
# Prefetch giải thích — sinh TRƯỚC ở /v2/next (chạy nền), phục vụ tức thì ở /v2/submit.
#
# Giải thích gần như độc lập với lựa chọn (choice_analysis phân tích MỌI đáp án sai; verdict
# đúng/sai tính tức thì từ selected_index). → sinh sẵn lúc người học đang đọc câu hỏi, khỏi
# đợi ~10s sau khi bấm. Cache in-memory: uvicorn chạy 1 tiến trình; mất khi restart chỉ làm
# rơi về sinh inline (an toàn). KHÔNG trả giải thích trong /next → không lộ đáp án sớm.
# ---------------------------------------------------------------------------
_EXPLAIN_CACHE: dict[tuple[str, int], tuple[str, list[dict]]] = {}
_EXPLAIN_CACHE_MAX = 512


def _cache_key(user_id, question_id: int) -> tuple[str, int]:
    return (str(user_id), question_id)


async def _prefetch_explanation(user_id, question_id: int) -> None:
    """Sinh trước giải thích (choice-neutral) cho 1 câu → cache. Chạy nền, nuốt mọi lỗi."""
    key = _cache_key(user_id, question_id)
    if key in _EXPLAIN_CACHE:
        return
    db = SessionLocal()
    try:
        q = db.get(Question, question_id)
        if q is None:
            return
        # selected_index = answer_index → verdict trung tính ("đúng"); nội dung (vì sao đáp án
        # đúng + phân tích các đáp án sai) dùng được cho cả khi người học chọn đúng lẫn sai.
        explanation, analysis = await aexplain(q.stem, list(q.choices), q.answer_index, q.answer_index)
        if len(_EXPLAIN_CACHE) >= _EXPLAIN_CACHE_MAX:
            _EXPLAIN_CACHE.clear()  # đầy thì xả hết (đơn giản, cache chỉ để giảm độ trễ)
        _EXPLAIN_CACHE[key] = (explanation, analysis)
    except Exception as exc:  # noqa: BLE001 — prefetch lỗi thì submit tự sinh inline
        logger.warning("prefetch explanation lỗi q=%s: %s", question_id, exc)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Schemas (theo api-contract §7)
# ---------------------------------------------------------------------------

class ChoiceAnalysis(BaseModel):
    index: int
    why: str


class LessonResponse(BaseModel):
    concept_id: int
    concept_name: str
    mastery: float
    round: int
    gaps: list[str]
    blocks: list[dict]


class PracticeNextResponse(BaseModel):
    question_id: int
    stem: str
    choices: list[str]
    cognitive_level: int
    gap: str
    answer_source: str
    current_index: int
    total_in_round: int


class PracticeSubmitIn(BaseModel):
    question_id: int
    selected_index: int


class PracticeSubmitResponse(BaseModel):
    is_correct: bool
    correct_index: int
    explanation: str
    choice_analysis: list[ChoiceAnalysis] = []
    mastery: float
    status: str
    concept_passed: bool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _owned_concept(concept_id: int, user: User, db: Session) -> Concept:
    concept = db.get(Concept, concept_id)
    course = db.get(Course, concept.course_id) if concept else None
    if concept is None or course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy chủ đề")
    return concept


def _mastery_of(db: Session, user_id, concept_id: int) -> float:
    m = db.scalar(
        select(SkillState.mastery).where(
            SkillState.user_id == user_id, SkillState.concept_id == concept_id
        )
    )
    return float(m) if m is not None else 0.0


def _pending_practice_q(db: Session, user_id, concept_id: int) -> Question | None:
    """Câu LUYỆN nhỏ nhất user CHƯA làm trong chủ đề (FE làm theo thứ tự id)."""
    answered_ids = select(QuestionAttempt.question_id).where(QuestionAttempt.user_id == user_id)
    return db.scalar(
        select(Question)
        .where(
            Question.concept_id == concept_id,
            Question.source == "practice",
            Question.id.not_in(answered_ids),
        )
        .order_by(Question.id.asc())
        .limit(1)
    )


def _max_round(db: Session, concept_id: int) -> int:
    """Số vòng luyện đã sinh cho chủ đề (0 nếu chưa có câu luyện nào)."""
    m = db.scalar(
        select(func.max(Question.practice_round)).where(
            Question.concept_id == concept_id, Question.source == "practice"
        )
    )
    return int(m) if m is not None else 0


def _round_progress(db: Session, user_id, concept_id: int, round_no: int | None) -> tuple[int, int]:
    """(current_index, total_in_round) — đếm theo SỐ CÂU THẬT của vòng.

    round_no=None gom các câu luyện chưa gắn vòng (dữ liệu cũ) thành một nhóm.
    current_index = số câu đã làm trong vòng + 1 (câu đang chờ là câu kế tiếp).
    """
    cond = (
        Question.practice_round.is_(None)
        if round_no is None
        else Question.practice_round == round_no
    )
    total = db.scalar(
        select(func.count(Question.id)).where(
            Question.concept_id == concept_id, Question.source == "practice", cond
        )
    ) or 0
    answered = db.scalar(
        select(func.count(QuestionAttempt.id))
        .join(Question, Question.id == QuestionAttempt.question_id)
        .where(
            QuestionAttempt.user_id == user_id,
            Question.concept_id == concept_id,
            Question.source == "practice",
            cond,
        )
    ) or 0
    return answered + 1, total


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/concepts/{concept_id}/lesson", response_model=LessonResponse)
async def get_lesson(
    concept_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> LessonResponse:
    """PHA 1+2 — bắt bệnh (gom câu sai → lỗ hổng) + giảng (lý thuyết/ví dụ/flashcard)."""
    concept = _owned_concept(concept_id, user, db)
    gaps = await detect_gaps(db, user.id, concept)
    try:
        blocks = await generate_lesson(concept.name, gaps)
    except LLMUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY)

    # Vòng đang/ sắp luyện: vòng của câu đang chờ, hoặc vòng kế nếu đã làm hết (tối thiểu 1).
    pending = _pending_practice_q(db, user.id, concept_id)
    if pending is not None:
        round_no = pending.practice_round or 1
    else:
        round_no = _max_round(db, concept_id) + 1
    return LessonResponse(
        concept_id=concept_id,
        concept_name=concept.name,
        mastery=_mastery_of(db, user.id, concept_id),
        round=max(round_no, 1),
        gaps=gaps,
        blocks=blocks,
    )


@router.get("/concepts/{concept_id}/practice/next", response_model=PracticeNextResponse)
async def practice_next(
    concept_id: int,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """PHA 3 — câu luyện kế.

    204 CHỈ khi đã ĐẠT CỬA ẢI (mastery ≥ 80%) — đó là 'hết vòng' đúng nghĩa.
    Chưa đạt mà không sinh được câu (LLM hỏng) → 503 LLM_TIMEOUT để FE hiện 'Thử lại',
    KHÔNG trả 204 giả khiến người học tưởng đã xong.
    """
    concept = _owned_concept(concept_id, user, db)

    # Đã đạt cửa ải → kết thúc luyện.
    if _mastery_of(db, user.id, concept_id) >= TUTOR_PASS:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    q = _pending_practice_q(db, user.id, concept_id)
    if q is None:
        # Hết câu chưa làm → sinh vòng mới nhắm lỗ hổng hiện tại.
        gaps = await detect_gaps(db, user.id, concept)
        try:
            batch = await generate_practice(concept.name, gaps, TUTOR_ROUND_SIZE)
        except LLMUnavailable:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY
            )
        if not batch:  # parse OK nhưng mọi câu bị loại (validate/judge) → vẫn cần tín hiệu thử lại
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY
            )
        next_round = _max_round(db, concept_id) + 1
        for item in batch:
            db.add(
                Question(
                    concept_id=concept_id,
                    document_id=None,
                    stem=item["stem"],
                    choices=item["choices"],
                    answer_index=item["answer_index"],
                    cognitive_level=item["cognitive_level"],
                    source="practice",
                    answer_source="ai",
                    target_gap=item["gap"],
                    practice_round=next_round,
                    is_representative=False,
                )
            )
        db.commit()
        q = _pending_practice_q(db, user.id, concept_id)
        if q is None:  # cực hiếm: vừa sinh xong đã bị user khác làm hết → coi như thử lại
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY
            )

    current_index, total_in_round = _round_progress(
        db, user.id, concept_id, q.practice_round
    )
    return PracticeNextResponse(
        question_id=q.id,
        stem=q.stem,
        choices=list(q.choices),
        cognitive_level=q.cognitive_level or 2,
        gap=q.target_gap or "",
        answer_source=q.answer_source,
        current_index=current_index,
        total_in_round=total_in_round,
    )


@router.post("/practice/submit", response_model=PracticeSubmitResponse)
async def practice_submit(
    body: PracticeSubmitIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> PracticeSubmitResponse:
    """PHA 3 — chấm 1 câu luyện: ghi attempt + EMA + giải thích; conceptPassed khi ≥80%."""
    question = db.get(Question, body.question_id)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    concept = db.get(Concept, question.concept_id)
    course = db.get(Course, concept.course_id) if concept else None
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    if not (0 <= body.selected_index < len(question.choices)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"selected_index ngoài phạm vi (0..{len(question.choices) - 1})",
        )

    is_correct = body.selected_index == question.answer_index
    db.add(
        QuestionAttempt(
            user_id=user.id,
            question_id=question.id,
            concept_id=question.concept_id,
            selected_index=body.selected_index,
            is_correct=is_correct,
        )
    )
    skill = _update_skill_state(db, user.id, question.concept_id, is_correct)
    db.commit()

    explanation, analysis = await aexplain(
        question.stem, list(question.choices), question.answer_index, body.selected_index
    )
    mastery = float(skill.mastery)
    return PracticeSubmitResponse(
        is_correct=is_correct,
        correct_index=question.answer_index,
        explanation=explanation,
        choice_analysis=[ChoiceAnalysis(**a) for a in analysis],
        mastery=mastery,
        status=skill.status,
        concept_passed=mastery >= TUTOR_PASS,
    )


# ===========================================================================
# PRACTICE v2 — Pool tích lũy + Mastery Gate 2 điều kiện (spec FINAL v3)
# ===========================================================================

_LLM_BUSY = "Gia sư AI đang bận, vui lòng thử lại sau ít phút."


# ---------------------------------------------------------------------------
# Schemas v2
# ---------------------------------------------------------------------------

class ActiveGapOut(BaseModel):
    gap_id: str
    gap_tag: str
    gap_description: str
    theory_taught: bool
    mini_streak_count: int


class MasteryGateOut(BaseModel):
    achieved: bool
    condition1_met: bool
    condition2_met: bool


class SessionOut(BaseModel):
    session_id: int
    session_no: int
    status: str
    active_gaps: list[ActiveGapOut]
    gap_count_in_session: int
    window_score_percent: float
    total_questions_in_session: int
    consecutive_no_progress_rounds: int
    mastery_achieved: bool
    pool_size: int
    pending_count: int


class PracticeV2NextResponse(BaseModel):
    question_id: int
    stem: str
    choices: list[str]
    cognitive_level: int
    gap_tag: str
    answer_source: str
    pool_pending_count: int


class PracticeV2SubmitIn(BaseModel):
    question_id: int
    selected_index: int
    elapsed_ms: int | None = None  # thời gian làm câu (FE đo) → tính "phút ôn"


class PracticeV2SubmitResponse(BaseModel):
    is_correct: bool
    correct_index: int
    explanation: str
    choice_analysis: list[ChoiceAnalysis] = []
    event: str  # continue|new_gap_detected|mastery_achieved|limit_soft|limit_no_progress|limit_hard_gaps
    active_gaps: list[ActiveGapOut]
    window_score_percent: float
    total_questions_in_session: int
    mastery_gate: MasteryGateOut
    new_gap_tag: str | None = None
    new_gap_description: str | None = None


class TeachGapIn(BaseModel):
    gap_tag: str
    gap_description: str = ""


class TeachGapResponse(BaseModel):
    lesson_blocks: list[dict]
    questions_added: int


class PauseIn(BaseModel):
    reason: str  # soft_limit|hard_limit_gaps|no_progress|user_choice


class ResumeIn(BaseModel):
    resume_type: int  # 1 = restore, 2 = restart


# ---------------------------------------------------------------------------
# Helpers v2
# ---------------------------------------------------------------------------

def _get_or_create_session(db: Session, user_id, concept_id: int) -> PracticeSession:
    """Lấy phiên active nhất hoặc tạo mới (session_no = 1 nếu chưa có)."""
    sess = db.scalar(
        select(PracticeSession)
        .where(
            PracticeSession.user_id == user_id,
            PracticeSession.concept_id == concept_id,
            PracticeSession.status.in_(["active", "passed"]),
        )
        .order_by(PracticeSession.session_no.desc())
        .limit(1)
    )
    if sess is None:
        max_no = db.scalar(
            select(func.max(PracticeSession.session_no)).where(
                PracticeSession.user_id == user_id,
                PracticeSession.concept_id == concept_id,
            )
        ) or 0
        sess = PracticeSession(
            user_id=user_id,
            concept_id=concept_id,
            session_no=max_no + 1,
            status="active",
            practice_pool=[],
            active_gaps=[],
        )
        db.add(sess)
        db.flush()
    return sess


def _session_out(sess: PracticeSession) -> SessionOut:
    pool = sess.practice_pool or []
    pending = [e for e in pool if e.get("status") == "pending"]
    return SessionOut(
        session_id=sess.id,
        session_no=sess.session_no,
        status=sess.status,
        active_gaps=[ActiveGapOut(**g) for g in (sess.active_gaps or [])],
        gap_count_in_session=sess.gap_count_in_session,
        window_score_percent=sess.window_score_percent,
        total_questions_in_session=sess.total_questions_in_session,
        consecutive_no_progress_rounds=sess.consecutive_no_progress_rounds,
        mastery_achieved=sess.mastery_achieved,
        pool_size=len(pool),
        pending_count=len(pending),
    )


async def _generate_and_add_to_pool(
    db: Session,
    sess: PracticeSession,
    concept: Concept,
    gap_tag: str,
    gap_description: str,
    n: int,
) -> int:
    """Sinh n câu cho 1 gap và thêm vào pool. Trả số câu thực tế thêm vào."""
    active_tags = [g["gap_tag"] for g in (sess.active_gaps or []) if g["gap_tag"] != gap_tag]
    try:
        batch = await generate_practice_for_gap(
            concept.name, gap_tag, gap_description, active_tags, n
        )
    except LLMUnavailable:
        raise

    pool = list(sess.practice_pool or [])

    # Dedup với câu ĐÃ có trong pool (câu bù gọi lại cùng gap dễ trùng câu cũ).
    existing_ids = [e["question_id"] for e in pool]
    existing_stems: set[str] = set()
    if existing_ids:
        for stem in db.scalars(select(Question.stem).where(Question.id.in_(existing_ids))).all():
            existing_stems.add(" ".join((stem or "").split()).lower())

    added = 0
    for item in batch:
        stem_key = " ".join(item["stem"].split()).lower()
        if stem_key in existing_stems:
            continue  # bỏ câu trùng câu đã có trong hồ
        existing_stems.add(stem_key)
        q = Question(
            concept_id=concept.id,
            document_id=None,
            stem=item["stem"],
            choices=item["choices"],
            answer_index=item["answer_index"],
            cognitive_level=item["cognitive_level"],
            source="practice",
            answer_source="ai",
            target_gap=gap_tag,
            choice_misconception_tags=item["choice_misconception_tags"],
            is_representative=False,
        )
        db.add(q)
        db.flush()
        pool.append({
            "question_id": q.id,
            "gap_tag": gap_tag,
            "status": "pending",
            "order_in_session": None,
        })
        added += 1
    sess.practice_pool = pool
    flag_modified(sess, "practice_pool")
    return added


# ---------------------------------------------------------------------------
# Prewarm — "nấu sẵn" 1 concept 1 bước trước (bài giảng cache + câu luyện vào pool/DB)
# để khi user mở là có ngay, khỏi đợi ~20-30s. Cache bài giảng in-memory (1 tiến trình
# uvicorn); mất khi restart = rơi về sinh inline (an toàn).
# ---------------------------------------------------------------------------
_LESSON_CACHE: dict[tuple[str, int, str], list[dict]] = {}
_LESSON_CACHE_MAX = 256
_PREWARMING: set[tuple[str, int]] = set()  # chặn prewarm trùng cùng (user, concept)


def _lesson_key(user_id, concept_id: int, gap_tag: str) -> tuple[str, int, str]:
    return (str(user_id), concept_id, gap_tag)


def _lesson_cache_put(key: tuple[str, int, str], blocks: list[dict]) -> None:
    if len(_LESSON_CACHE) >= _LESSON_CACHE_MAX:
        _LESSON_CACHE.clear()
    _LESSON_CACHE[key] = blocks


def _mark_gap_taught(sess: PracticeSession, gap_tag: str, gap_description: str) -> list[dict]:
    """Đánh dấu theory_taught cho gap (thêm mới nếu chưa có). Trả active_gaps đã cập nhật."""
    active_gaps = list(sess.active_gaps or [])
    exists = False
    for gap in active_gaps:
        if gap["gap_tag"] == gap_tag:
            gap["theory_taught"] = True
            gap["gap_description"] = gap_description or gap_tag
            exists = True
    if not exists:
        active_gaps.append({
            "gap_id": str(_uuid.uuid4()),
            "gap_tag": gap_tag,
            "gap_description": gap_description or gap_tag,
            "detected_at": datetime.now(timezone.utc).isoformat(),
            "theory_taught": True,
            "mini_streak_count": 0,
        })
        sess.gap_count_in_session = (sess.gap_count_in_session or 0) + 1
    sess.active_gaps = active_gaps
    return active_gaps


def _pending_for_gap(sess: PracticeSession, gap_tag: str) -> int:
    return sum(
        1
        for e in (sess.practice_pool or [])
        if e.get("gap_tag") == gap_tag and e.get("status") == "pending"
    )


async def _prewarm_concept(user_id, concept_id: int) -> None:
    """Nấu sẵn 1 concept: bắt bệnh → sinh bài giảng (cache) + câu luyện (pool/DB). Chạy nền."""
    pkey = (str(user_id), concept_id)
    if pkey in _PREWARMING:
        return
    _PREWARMING.add(pkey)
    db = SessionLocal()
    try:
        concept = db.get(Concept, concept_id)
        if concept is None:
            return
        sess = _get_or_create_session(db, user_id, concept_id)
        if sess.mastery_achieved:
            return
        # Gap như bootstrapTeach: ưu tiên gap đang có; chưa có thì bắt bệnh.
        gaps = list(sess.active_gaps or [])
        if gaps:
            gap_tag = gaps[0]["gap_tag"]
            desc = gaps[0].get("gap_description") or gap_tag
        else:
            detected = await detect_gaps(db, user_id, concept)
            gap_tag = detected[0] if detected else concept.name
            desc = gap_tag

        key = _lesson_key(user_id, concept_id, gap_tag)
        has_lesson = key in _LESSON_CACHE
        pending = _pending_for_gap(sess, gap_tag)
        if has_lesson and pending > 0:
            db.commit()
            return  # đã nấu sẵn

        _mark_gap_taught(sess, gap_tag, desc)
        labels: list[str] = []
        coros = []
        if not has_lesson:
            labels.append("lesson")
            coros.append(generate_lesson(concept.name, [gap_tag]))
        if pending == 0:
            labels.append("pool")
            coros.append(_generate_and_add_to_pool(db, sess, concept, gap_tag, desc, 3))
        if coros:
            results = await asyncio.gather(*coros, return_exceptions=True)
            for label, res in zip(labels, results):
                if isinstance(res, Exception):
                    logger.warning("prewarm %s lỗi concept=%s: %s", label, concept_id, res)
                elif label == "lesson":
                    _lesson_cache_put(key, res)
        db.commit()
    except Exception as exc:  # noqa: BLE001 — prewarm lỗi thì flow thật tự sinh inline
        logger.warning("prewarm concept=%s lỗi: %s", concept_id, exc)
    finally:
        _PREWARMING.discard(pkey)
        db.close()


# ---------------------------------------------------------------------------
# Endpoints v2
# ---------------------------------------------------------------------------

@router.get("/concepts/{concept_id}/practice/v2/session", response_model=SessionOut)
def v2_get_session(
    concept_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SessionOut:
    """Lấy (hoặc tạo) phiên luyện tập v2 cho chủ đề."""
    concept = _owned_concept(concept_id, user, db)  # noqa: F841
    sess = _get_or_create_session(db, user.id, concept_id)
    db.commit()
    return _session_out(sess)


@router.post("/concepts/{concept_id}/practice/v2/prewarm", status_code=status.HTTP_202_ACCEPTED)
def v2_prewarm(
    concept_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    """Nấu sẵn (nền) bài giảng + câu luyện cho 1 concept để mở là vào ngay. Fire-and-forget."""
    concept = _owned_concept(concept_id, user, db)  # noqa: F841 — chỉ để check ownership
    background_tasks.add_task(_prewarm_concept, user.id, concept_id)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.get("/concepts/{concept_id}/practice/v2/next", response_model=PracticeV2NextResponse)
async def v2_next(
    concept_id: int,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Trả câu kế tiếp từ pool. 204 nếu đã đạt mastery."""
    concept = _owned_concept(concept_id, user, db)
    sess = _get_or_create_session(db, user.id, concept_id)

    if sess.mastery_achieved:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    question_id = pick_next_question(sess.practice_pool or [], sess.active_gaps or [])

    if question_id is None:
        # Pool chưa có câu nào — FE nên gọi /teach-gap trước để khai báo gap và sinh câu
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không còn câu nào trong hồ luyện. Hãy học lý thuyết trước.",
        )

    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Câu không tồn tại")

    pending = [e for e in (sess.practice_pool or []) if e.get("status") == "pending"]
    db.commit()
    # Sinh trước giải thích trong lúc người học đọc/làm câu → submit trả tức thì.
    background_tasks.add_task(_prefetch_explanation, user.id, q.id)
    return PracticeV2NextResponse(
        question_id=q.id,
        stem=q.stem,
        choices=list(q.choices),
        cognitive_level=q.cognitive_level or 2,
        gap_tag=q.target_gap or "",
        answer_source=q.answer_source,
        pool_pending_count=len(pending),
    )


@router.post("/concepts/{concept_id}/practice/v2/submit", response_model=PracticeV2SubmitResponse)
async def v2_submit(
    concept_id: int,
    body: PracticeV2SubmitIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> PracticeV2SubmitResponse:
    """Chấm câu trả lời theo đúng thứ tự xử lý XII.2."""
    concept = _owned_concept(concept_id, user, db)
    sess = _get_or_create_session(db, user.id, concept_id)

    q = db.get(Question, body.question_id)
    if q is None or q.concept_id != concept_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Câu không tồn tại")
    if not (0 <= body.selected_index < len(q.choices)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"selected_index ngoài phạm vi (0..{len(q.choices) - 1})",
        )

    is_correct = body.selected_index == q.answer_index
    pool = list(sess.practice_pool or [])
    active_gaps = list(sess.active_gaps or [])

    # --- Bước 1: Ghi order_in_session và is_correct vào pool entry ---
    sess.total_questions_in_session = (sess.total_questions_in_session or 0) + 1
    order = sess.total_questions_in_session
    entry_found = False
    for entry in pool:
        if entry["question_id"] == body.question_id and entry.get("status") == "pending":
            entry["status"] = "correct" if is_correct else "incorrect"
            entry["order_in_session"] = order
            entry_found = True
            break
    if not entry_found:
        pool.append({
            "question_id": body.question_id,
            "gap_tag": q.target_gap,
            "status": "correct" if is_correct else "incorrect",
            "order_in_session": order,
        })

    # Ghi QuestionAttempt + cập nhật SkillState (song song để dashboard không bị ảnh hưởng)
    db.add(QuestionAttempt(
        user_id=user.id,
        question_id=q.id,
        concept_id=q.concept_id,
        selected_index=body.selected_index,
        is_correct=is_correct,
    ))
    _update_skill_state(db, user.id, q.concept_id, is_correct)

    # Gamification: ghi hoạt động trả lời (XP + thời gian) cho mọi nhánh return phía dưới.
    log_activity(
        db, user.id, "answer",
        course_id=concept.course_id, concept_id=q.concept_id,
        xp=xp_for_answer(is_correct),
        duration_seconds=round((body.elapsed_ms or 0) / 1000),
        detail={"is_correct": is_correct, "concept": concept.name},
    )

    # --- Bước 2: Cập nhật mini_streak ---
    # XII.2: Đúng → streak của gap CÂU HỎI tăng.
    #        Sai + gap CŨ → streak của gap TỪ LỰA CHỌN SAI reset (KHÔNG phải gap câu hỏi).
    #        Sai + gap MỚI → không update gì ở bước này.
    gap_tag_of_q = q.target_gap
    gap_tag_selected: str | None = None
    is_new_gap = False

    if not is_correct:
        gap_tag_selected, is_new_gap = detect_gap_from_answer(
            body.selected_index,
            q.choice_misconception_tags,
            active_gaps,
        )
        # Taxonomy hiểu-nhầm CỐ ĐỊNH (src/agent/misconceptions.py): chỉ tag CỤ THỂ (thuộc bộ,
        # khác "Lỗi suy luận khác") mới được mở LỖ HỔNG MỚI. Tag chung/None/lạ → coi là TRƯỢT
        # gap đang luyện (reset streak gap câu hỏi), KHÔNG nhảy đi giảng. Vì bộ tag có hạn +
        # Lớp 1 chặn ≤3 gap/phiên nên không còn kẹt vòng giảng vô tận như khi tag tự do.
        if not is_specific(gap_tag_selected):
            is_new_gap = False
            gap_tag_selected = gap_tag_of_q

    effective_tag = gap_tag_of_q if is_correct else gap_tag_selected
    active_gaps = apply_mini_streak_update(active_gaps, effective_tag, is_correct, is_new_gap)

    # --- Bước 3: Cập nhật window_score_percent ---
    # flag_modified: pool sửa entry TẠI CHỖ → JSONB không tự bắt dirty → phải ép, kẻo
    # status "pending"→"correct" KHÔNG lưu xuống DB → /next phục vụ lại đúng câu cũ.
    sess.practice_pool = pool
    flag_modified(sess, "practice_pool")
    window_score = calculate_window_score(pool, sess.window_size or 8)
    sess.window_score_percent = window_score

    # --- Bước 4: Gap mới? ---
    if not is_correct and is_new_gap and gap_tag_selected:
        if (sess.gap_count_in_session or 0) >= _LIMIT_1_MAX_GAPS:
            # Lớp 1 cứng — KHÔNG tạo gap mới, KHÔNG giảng
            sess.active_gaps = active_gaps
            db.commit()
            passed, c1, c2 = check_mastery_gate(active_gaps, window_score)
            return PracticeV2SubmitResponse(
                is_correct=is_correct,
                correct_index=q.answer_index,
                explanation="",
                event="limit_hard_gaps",
                active_gaps=[ActiveGapOut(**g) for g in active_gaps],
                window_score_percent=window_score,
                total_questions_in_session=order,
                mastery_gate=MasteryGateOut(achieved=passed, condition1_met=c1, condition2_met=c2),
                new_gap_tag=gap_tag_selected,
                new_gap_description=None,
            )

        # Thêm gap mới vào active_gaps
        new_gap = {
            "gap_id": str(_uuid.uuid4()),
            "gap_tag": gap_tag_selected,
            "gap_description": gap_tag_selected,
            "detected_at": datetime.now(timezone.utc).isoformat(),
            "theory_taught": False,
            "mini_streak_count": 0,
        }
        active_gaps.append(new_gap)
        sess.gap_count_in_session = (sess.gap_count_in_session or 0) + 1
        sess.active_gaps = active_gaps
        db.commit()
        passed, c1, c2 = check_mastery_gate(active_gaps, window_score)
        return PracticeV2SubmitResponse(
            is_correct=is_correct,
            correct_index=q.answer_index,
            explanation="",
            event="new_gap_detected",
            active_gaps=[ActiveGapOut(**g) for g in active_gaps],
            window_score_percent=window_score,
            total_questions_in_session=order,
            mastery_gate=MasteryGateOut(achieved=passed, condition1_met=c1, condition2_met=c2),
            new_gap_tag=gap_tag_selected,
            new_gap_description=gap_tag_selected,
        )

    # --- Bước 5: Kiểm tra Mastery Gate ---
    passed, c1, c2 = check_mastery_gate(active_gaps, window_score)
    sess.active_gaps = active_gaps

    # Giải thích: ưu tiên bản đã sinh trước (prefetch ở /next) → tức thì; trượt cache → sinh inline.
    cached = _EXPLAIN_CACHE.pop(_cache_key(user.id, body.question_id), None)
    if cached is not None:
        explanation, analysis = cached
    else:
        explanation, analysis = await aexplain(
            q.stem, list(q.choices), q.answer_index, body.selected_index
        )

    if passed:
        sess.mastery_achieved = True
        sess.status = "passed"
        log_activity(
            db, user.id, "mastered",
            course_id=concept.course_id, concept_id=q.concept_id,
            xp=XP_MASTERED, detail={"concept": concept.name},
        )
        db.commit()
        return PracticeV2SubmitResponse(
            is_correct=is_correct,
            correct_index=q.answer_index,
            explanation=explanation,
            choice_analysis=[ChoiceAnalysis(**a) for a in analysis],
            event="mastery_achieved",
            active_gaps=[ActiveGapOut(**g) for g in active_gaps],
            window_score_percent=window_score,
            total_questions_in_session=order,
            mastery_gate=MasteryGateOut(achieved=True, condition1_met=c1, condition2_met=c2),
        )

    # --- Bước 6: Kiểm tra 3 lớp giới hạn (Lớp 3 trước, Lớp 2 sau) ---
    event = "continue"
    no_prog, history = update_no_progress_counter(
        sess.consecutive_no_progress_rounds or 0,
        list(sess.window_score_history or []),
        window_score,
    )
    sess.consecutive_no_progress_rounds = no_prog
    sess.window_score_history = history

    if no_prog >= _LIMIT_3_NO_PROGRESS_ROUNDS:
        event = "limit_no_progress"
    elif order >= _LIMIT_2_SOFT_QUESTIONS:
        event = "limit_soft"

    # --- Bước 7: Sinh câu bù nếu cần (chỉ khi chưa chạm giới hạn — mục VIII) ---
    if event == "continue":
        needs = ensure_pool_has_enough_questions(pool, active_gaps)
        for need in needs:
            gap_info = next((g for g in active_gaps if g["gap_tag"] == need["gap_tag"]), None)
            if gap_info and gap_info.get("theory_taught"):
                try:
                    await _generate_and_add_to_pool(
                        db, sess, concept, need["gap_tag"],
                        gap_info.get("gap_description", ""), need["need_count"]
                    )
                    pool = list(sess.practice_pool or [])
                except LLMUnavailable:
                    logger.warning("Sinh câu bù thất bại cho gap %s", need["gap_tag"])

        # Phòng "hết câu giữa chừng": mọi gap đã đủ mini-streak (Điều kiện 1) nhưng
        # window < 75% (Điều kiện 2 chưa đạt) → ensure_pool... bỏ qua hết → hồ cạn →
        # /next trả 404 → FE ném người học NGƯỢC về bài giảng. Vẫn còn câu để làm nhằm
        # kéo window lên, nên bù 2 câu cho 1 gap ĐÃ giảng (không reset, không giảng lại).
        pending_now = sum(
            1 for e in pool
            if e.get("status") == "pending" and e.get("gap_tag")
        )
        if not passed and pending_now == 0 and active_gaps:
            target = next((g for g in active_gaps if g.get("theory_taught")), None)
            if target:
                try:
                    await _generate_and_add_to_pool(
                        db, sess, concept, target["gap_tag"],
                        target.get("gap_description", ""), 2
                    )
                    pool = list(sess.practice_pool or [])
                except LLMUnavailable:
                    logger.warning("Bù câu kéo-window thất bại cho gap %s", target["gap_tag"])

    db.commit()
    return PracticeV2SubmitResponse(
        is_correct=is_correct,
        correct_index=q.answer_index,
        explanation=explanation,
        choice_analysis=[ChoiceAnalysis(**a) for a in analysis],
        event=event,
        active_gaps=[ActiveGapOut(**g) for g in active_gaps],
        window_score_percent=window_score,
        total_questions_in_session=order,
        mastery_gate=MasteryGateOut(achieved=False, condition1_met=c1, condition2_met=c2),
    )


@router.post("/concepts/{concept_id}/practice/v2/teach-gap", response_model=TeachGapResponse)
async def v2_teach_gap(
    concept_id: int,
    body: TeachGapIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TeachGapResponse:
    """Dạy lý thuyết cho 1 gap và sinh 3 câu luyện vào pool.

    Gọi sau khi FE nhận event='new_gap_detected' hoặc người dùng chọn học gap.
    """
    concept = _owned_concept(concept_id, user, db)
    sess = _get_or_create_session(db, user.id, concept_id)

    desc = body.gap_description or body.gap_tag
    active_gaps = _mark_gap_taught(sess, body.gap_tag, desc)

    # Prewarm có thể đã nấu sẵn bài giảng (cache) và/hoặc câu luyện (pool) → chỉ sinh phần CÒN THIẾU.
    cached_lesson = _LESSON_CACHE.pop(_lesson_key(user.id, concept_id, body.gap_tag), None)
    pending = _pending_for_gap(sess, body.gap_tag)
    labels: list[str] = []
    coros = []
    if cached_lesson is None:
        labels.append("lesson")
        coros.append(generate_lesson(concept.name, [body.gap_tag]))
    if pending == 0:
        labels.append("pool")
        coros.append(_generate_and_add_to_pool(db, sess, concept, body.gap_tag, desc, 3))

    lesson_blocks: list[dict] = cached_lesson or []
    added = 0
    if coros:  # còn phần phải sinh → chạy song song
        results = await asyncio.gather(*coros, return_exceptions=True)
        if any(isinstance(r, Exception) for r in results):
            db.commit()  # giữ theory_taught + câu đã kịp thêm; FE hiện nút "Thử lại"
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY)
        for label, res in zip(labels, results):
            if label == "lesson":
                lesson_blocks = res
            else:
                added = res

    # Mục VII TH2 — Eager supplement: sau khi dạy gap mới, kiểm tra ngay các gap CŨ
    # có thể thiếu câu pending (do streak bị reset khi phát hiện gap mới). Sinh bù sớm
    # để /next không bị "hết câu" ở lần gọi tiếp theo.
    pool_after = list(sess.practice_pool or [])
    needs = ensure_pool_has_enough_questions(pool_after, active_gaps)
    for need in needs:
        if need["gap_tag"] == body.gap_tag:
            continue  # gap mới vừa sinh xong, bỏ qua
        gap_info = next((g for g in active_gaps if g["gap_tag"] == need["gap_tag"]), None)
        if gap_info and gap_info.get("theory_taught"):
            try:
                await _generate_and_add_to_pool(
                    db, sess, concept,
                    need["gap_tag"], gap_info.get("gap_description", ""),
                    need["need_count"],
                )
                added += need["need_count"]
            except LLMUnavailable:
                logger.warning("Eager supplement thất bại cho gap %s", need["gap_tag"])

    db.commit()
    return TeachGapResponse(lesson_blocks=lesson_blocks, questions_added=added)


@router.post("/concepts/{concept_id}/practice/v2/pause")
def v2_pause(
    concept_id: int,
    body: PauseIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SessionOut:
    """Tạm dừng phiên luyện. Lưu toàn bộ state, không reset gì cả."""
    _owned_concept(concept_id, user, db)
    sess = _get_or_create_session(db, user.id, concept_id)
    valid_reasons = {"soft_limit", "hard_limit_gaps", "no_progress", "user_choice"}
    if body.reason not in valid_reasons:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="reason không hợp lệ")
    status_map = {
        "soft_limit": "paused_soft_limit",
        "hard_limit_gaps": "paused_hard_limit_gaps",
        "no_progress": "paused_no_progress",
        "user_choice": "paused_soft_limit",
    }
    sess.status = status_map[body.reason]
    db.commit()
    return _session_out(sess)


@router.post("/concepts/{concept_id}/practice/v2/resume")
def v2_resume(
    concept_id: int,
    body: ResumeIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SessionOut:
    """Resume sau tạm dừng. Type 1: tiếp tục. Type 2: bắt đầu lại từ đầu (XII.9)."""
    _owned_concept(concept_id, user, db)
    sess = db.scalar(
        select(PracticeSession)
        .where(
            PracticeSession.user_id == user.id,
            PracticeSession.concept_id == concept_id,
            PracticeSession.status != "active",
        )
        .order_by(PracticeSession.session_no.desc())
        .limit(1)
    )
    if sess is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không có phiên tạm dừng")

    if body.resume_type == 1:
        # Loại 1: Giữ nguyên 100% state, chỉ đổi status về active
        sess.status = "active"
        db.commit()
        return _session_out(sess)

    if body.resume_type == 2:
        # Loại 2: Phá hủy — giữ nguyên status cũ làm lịch sử, tạo phiên mới sạch (XII.9)
        new_sess = PracticeSession(
            user_id=user.id,
            concept_id=concept_id,
            session_no=sess.session_no + 1,
            status="active",
            practice_pool=[],
            active_gaps=[],
        )
        db.add(new_sess)
        db.commit()
        db.refresh(new_sess)
        return _session_out(new_sess)

    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="resume_type phải là 1 hoặc 2")


# ===========================================================================
# ÔN LẠI (review) — chủ đề ĐÃ THẠO: sinh câu MỚI + giải thích, KHÔNG lý thuyết / cửa ải / lỗ hổng.
# Tách hẳn (source='review') → KHÔNG đụng mastery / session / điểm. Side-effect = 0.
# ===========================================================================

REVIEW_ROUND = 5  # số câu mỗi lượt ôn lại


class ReviewQuestion(BaseModel):
    question_id: int
    stem: str
    choices: list[str]
    cognitive_level: int


class ReviewBatchOut(BaseModel):
    concept_id: int
    concept_name: str
    questions: list[ReviewQuestion]


class ReviewSubmitIn(BaseModel):
    question_id: int
    selected_index: int


class ReviewSubmitOut(BaseModel):
    is_correct: bool
    correct_index: int
    explanation: str
    choice_analysis: list[ChoiceAnalysis] = []


@router.get("/concepts/{concept_id}/practice/review", response_model=ReviewBatchOut)
async def practice_review(
    concept_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ReviewBatchOut:
    """Ôn lại 1 chủ đề: sinh REVIEW_ROUND câu MỚI để tự kiểm tra. Lưu source='review' để chấm ở
    submit; KHÔNG giảng lý thuyết, KHÔNG cửa ải/lỗ hổng, KHÔNG đụng mastery/session."""
    concept = _owned_concept(concept_id, user, db)
    # Không nhắm lỗ hổng cụ thể; lấy chủ đề làm trọng tâm để sinh câu tổng quát.
    batch = await generate_practice(concept.name, [concept.name], REVIEW_ROUND)
    if not batch:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_LLM_BUSY)
    out: list[ReviewQuestion] = []
    for item in batch:
        q = Question(
            concept_id=concept_id,
            document_id=None,
            stem=item["stem"],
            choices=item["choices"],
            answer_index=item["answer_index"],
            cognitive_level=item.get("cognitive_level", 2),
            source="review",
            answer_source="ai",
            is_representative=False,
        )
        db.add(q)
        db.flush()
        out.append(
            ReviewQuestion(
                question_id=q.id,
                stem=q.stem,
                choices=list(q.choices),
                cognitive_level=q.cognitive_level or 2,
            )
        )
    db.commit()
    return ReviewBatchOut(concept_id=concept_id, concept_name=concept.name, questions=out)


@router.post("/practice/review/submit", response_model=ReviewSubmitOut)
async def practice_review_submit(
    body: ReviewSubmitIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ReviewSubmitOut:
    """Chấm 1 câu ôn lại + giải thích. KHÔNG ghi attempt, KHÔNG đổi mastery/cửa ải/lỗ hổng."""
    question = db.get(Question, body.question_id)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    concept = db.get(Concept, question.concept_id)
    course = db.get(Course, concept.course_id) if concept else None
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    if not (0 <= body.selected_index < len(question.choices)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"selected_index ngoài phạm vi (0..{len(question.choices) - 1})",
        )
    is_correct = body.selected_index == question.answer_index
    explanation, analysis = await aexplain(
        question.stem, list(question.choices), question.answer_index, body.selected_index
    )
    return ReviewSubmitOut(
        is_correct=is_correct,
        correct_index=question.answer_index,
        explanation=explanation,
        choice_analysis=[ChoiceAnalysis(**a) for a in analysis],
    )
