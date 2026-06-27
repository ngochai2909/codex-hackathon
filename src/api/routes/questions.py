"""Route questions — lấy câu hỏi theo course/concept."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.agent.tutor_nodes import LLMUnavailable, generate_practice
from src.api.deps import get_current_user, get_db, get_owned_course
from src.db.models import (
    Concept,
    Course,
    Question,
    QuestionAttempt,
    QuestionReport,
    User,
)
from src.models.schemas import ExamQuestionOut

router = APIRouter(tags=["questions"])


class ReportIn(BaseModel):
    reason: str | None = None


class QuestionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    concept_id: int
    concept_name: str | None = None
    stem: str
    choices: list[str]
    answer_index: int
    difficulty: int | None = None
    citation: dict | None = None
    # exam-driven (ADR-0007): mức tư duy + nhãn nguồn + cờ bộ đại diện.
    cognitive_level: int | None = None
    source: str = "original"
    answer_source: str = "ai"
    is_representative: bool = False


def _q_resp(q: Question, concept_name: str | None) -> QuestionResponse:
    return QuestionResponse(
        id=q.id,
        concept_id=q.concept_id,
        concept_name=concept_name,
        stem=q.stem,
        choices=q.choices,
        answer_index=q.answer_index,
        difficulty=q.difficulty,
        citation=q.citation,
        cognitive_level=q.cognitive_level,
        source=q.source,
        answer_source=q.answer_source,
        is_representative=q.is_representative,
    )


@router.get("/courses/{course_id}/questions", response_model=list[QuestionResponse])
def list_questions_by_course(
    course: Course = Depends(get_owned_course),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[QuestionResponse]:
    # Diagnostic set (B5, Cách B): CHỈ câu đại diện, và CHỈ khi cả kỳ ôn đã xác nhận (B4).
    # Xác nhận ở CẤP MÔN (gộp nhiều đề) → kiểm course.exam_confirmed_at, không còn theo từng đề.
    if course.exam_confirmed_at is None:
        return []
    rows = db.execute(
        select(Question, Concept.name)
        .join(Concept, Question.concept_id == Concept.id)
        .where(
            Concept.course_id == course.id,
            Question.is_representative.is_(True),
        )
        .order_by(Question.concept_id.asc(), Question.id.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [_q_resp(q, name) for q, name in rows]


class DiagnosticReviewItem(BaseModel):
    question_id: int
    concept_id: int
    concept_name: str | None = None
    stem: str
    choices: list[str]
    correct_index: int
    answer_source: str  # 'ai' → FE hiện nhãn "Đáp án do AI xác định"
    selected_index: int | None = None  # lựa chọn user đã chọn; null nếu chưa làm câu này
    is_correct: bool | None = None      # null nếu chưa làm


@router.get(
    "/courses/{course_id}/diagnostic-review", response_model=list[DiagnosticReviewItem]
)
def diagnostic_review(
    course: Course = Depends(get_owned_course),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[DiagnosticReviewItem]:
    """M0 — Xem lại bài thi: câu đại diện + lựa chọn user đã chọn (vẽ xanh/đỏ) + đáp án đúng.

    Lựa chọn lấy theo lần làm GẦN NHẤT của user cho mỗi câu (chưa làm → selected_index=null).
    """
    rows = db.execute(
        select(Question, Concept.name)
        .join(Concept, Question.concept_id == Concept.id)
        .where(Concept.course_id == course.id, Question.is_representative.is_(True))
        .order_by(Question.concept_id.asc(), Question.id.asc())
    ).all()

    qids = [q.id for q, _ in rows]
    latest: dict[int, QuestionAttempt] = {}
    if qids:
        # asc theo (created_at, id) → lần làm sau đè lần trước ⇒ còn lại là attempt MỚI NHẤT.
        # Kèm id vì now() = thời điểm BẮT ĐẦU transaction (nhiều attempt cùng tx → created_at trùng);
        # id autoincrement đảm bảo thứ tự đúng.
        for a in db.scalars(
            select(QuestionAttempt)
            .where(QuestionAttempt.user_id == user.id, QuestionAttempt.question_id.in_(qids))
            .order_by(QuestionAttempt.created_at.asc(), QuestionAttempt.id.asc())
        ).all():
            latest[a.question_id] = a

    out: list[DiagnosticReviewItem] = []
    for q, concept_name in rows:
        a = latest.get(q.id)
        out.append(
            DiagnosticReviewItem(
                question_id=q.id,
                concept_id=q.concept_id,
                concept_name=concept_name,
                stem=q.stem,
                choices=list(q.choices),
                correct_index=q.answer_index,
                answer_source=q.answer_source,
                selected_index=a.selected_index if a else None,
                is_correct=a.is_correct if a else None,
            )
        )
    return out


@router.get("/concepts/{concept_id}/questions", response_model=list[QuestionResponse])
def list_questions_by_concept(
    concept_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[QuestionResponse]:
    concept = db.get(Concept, concept_id)
    if concept is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy concept")
    # Kiểm tra ownership qua course
    course = db.get(Course, concept.course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy concept")
    questions = db.scalars(
        select(Question).where(Question.concept_id == concept_id).order_by(Question.id.asc())
    )
    return [_q_resp(q, concept.name) for q in questions]


@router.post("/questions/{question_id}/report", status_code=status.HTTP_204_NO_CONTENT)
def report_question(
    question_id: int,
    body: ReportIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> None:
    """Người dùng báo câu/đáp án sai (nút 'Báo sai'). Ghi lại để soát chất lượng."""
    question = db.get(Question, question_id)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    # Ownership qua concept -> course
    concept = db.get(Concept, question.concept_id)
    course = db.get(Course, concept.course_id) if concept else None
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")

    db.add(QuestionReport(question_id=question_id, user_id=user.id, reason=body.reason))
    db.commit()


# ---------------------------------------------------------------------------
# Sửa / Xóa câu sai định dạng ở màn xác nhận bóc đề (KHÔNG lộ đáp án đúng)
# ---------------------------------------------------------------------------

class QuestionEditIn(BaseModel):
    stem: str
    choices: list[str]


def _exam_q_out(q: Question) -> ExamQuestionOut:
    """Câu trả về KHÔNG kèm đáp án (màn xác nhận: sửa/xóa không lộ đáp án đúng)."""
    return ExamQuestionOut(
        id=q.id,
        concept_id=q.concept_id,
        stem=q.stem,
        choices=q.choices,
        answer_index=None,
        cognitive_level=q.cognitive_level,
        source=q.source,
        answer_source=q.answer_source,
    )


def _owned_question(question_id: int, user: User, db: Session) -> tuple[Question, Concept, Course]:
    """Lấy câu + concept + course, đảm bảo thuộc về user (pattern như report_question)."""
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    concept = db.get(Concept, q.concept_id)
    course = db.get(Course, concept.course_id) if concept else None
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi")
    return q, concept, course


@router.patch("/questions/{question_id}", response_model=ExamQuestionOut)
def edit_question(
    question_id: int,
    body: QuestionEditIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ExamQuestionOut:
    """Sửa câu sai định dạng: cập nhật đề + text các lựa chọn. GIỮ answer_index theo vị trí
    (không hiện / không đổi đáp án). Số lựa chọn phải giữ nguyên để đáp án không lệch."""
    q, _concept, _course = _owned_question(question_id, user, db)

    stem = (body.stem or "").strip()
    choices = [str(c).strip() for c in body.choices]
    if not stem:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Đề bài không được rỗng")
    if len(choices) != len(q.choices):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Phải giữ đúng {len(q.choices)} lựa chọn (để đáp án không lệch)",
        )
    if not all(choices):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Lựa chọn không được rỗng")
    if len({c.lower() for c in choices}) != len(choices):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Các lựa chọn phải khác nhau")

    q.stem = stem
    q.choices = choices
    db.commit()
    db.refresh(q)
    return _exam_q_out(q)


@router.delete("/questions/{question_id}", response_model=ExamQuestionOut)
async def delete_question(
    question_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ExamQuestionOut:
    """Xóa câu sai định dạng khỏi bộ đại diện + BỔ SUNG 1 câu thay thế (giữ đủ bộ chẩn đoán).

    Hybrid: ưu tiên 'promote' 1 câu đã bóc nhưng chưa dùng (cùng concept); hết spare → AI sinh
    1 câu cùng chủ đề. Chỉ commit khi đã có câu thay thế (không bao giờ hụt câu). Trả câu thay
    thế (KHÔNG kèm đáp án).
    """
    q, concept, _course = _owned_question(question_id, user, db)
    if not q.is_representative:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Chỉ xóa được câu trong bộ đại diện"
        )

    # 1) Ưu tiên promote 1 câu spare cùng concept (câu thật đã bóc, chưa dùng).
    spare = db.scalar(
        select(Question)
        .where(
            Question.concept_id == concept.id,
            Question.is_representative.is_(False),
            Question.source != "practice",
            Question.id != q.id,
        )
        .limit(1)
    )

    if spare is not None:
        spare.is_representative = True
        replacement = spare
    else:
        # 2) Hết spare → AI sinh 1 câu cùng chủ đề (đã qua _valid_practice + judge_answer).
        try:
            batch = await generate_practice(concept.name, [concept.name], 1)
        except LLMUnavailable:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Gia sư AI đang bận, chưa sinh được câu thay thế. Thử lại sau ít phút.",
            )
        if not batch:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Chưa sinh được câu thay thế hợp lệ. Thử lại.",
            )
        item = batch[0]
        replacement = Question(
            concept_id=concept.id,
            document_id=None,
            stem=item["stem"],
            choices=item["choices"],
            answer_index=item["answer_index"],
            cognitive_level=item["cognitive_level"],
            source="generated",
            answer_source="ai",
            is_representative=True,
            choice_misconception_tags=None,
        )
        db.add(replacement)

    db.delete(q)
    db.commit()
    db.refresh(replacement)
    return _exam_q_out(replacement)
