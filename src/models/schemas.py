"""Pydantic request/response schemas (KHÁC với ORM models ở src/db/models.py)."""
from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


# ---- Auth ----
class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str | None = None


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshIn(BaseModel):
    refresh_token: str


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    display_name: str | None = None


class UserUpdate(BaseModel):
    """Cập nhật hồ sơ — hiện chỉ display_name."""

    display_name: str | None = Field(default=None, max_length=255)


# ---- Courses ----
class CourseIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    category: str | None = Field(default=None, max_length=50)
    exam_date: date | None = None
    target_grade: str | None = None


class CourseUpdate(BaseModel):
    """Cập nhật một phần — chỉ field nào gửi mới đổi (dùng exclude_unset)."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    category: str | None = Field(default=None, max_length=50)
    exam_date: date | None = None
    target_grade: str | None = None


class CourseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    category: str | None = None
    exam_date: date | None = None
    target_grade: str | None = None
    created_at: datetime
    # Trường tính sẵn cho thẻ môn ở FE (không lưu DB — tính trong route).
    document_count: int = 0
    concept_count: int = 0
    has_documents: bool = False
    has_diagnostic_done: bool = False
    processing: bool = False        # còn đề đang bóc (pending/processing) → điều hướng về Analyzing
    exam_confirmed: bool = False    # đã xác nhận bộ câu (B4) → mới cho vào Diagnostic
    readiness: float = 0.0  # 0–100 %, trung bình mastery các concept


# ---- Documents ----
class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    status: str
    error: str | None = None
    size_bytes: int | None = None
    created_at: datetime


class UploadAccepted(BaseModel):
    document_id: int
    status: str


# ---- Exam extraction (B4 — màn xác nhận bóc đề, ADR-0007) ----
# Hợp đồng của GET /documents/{id}/exam-extraction. Giữ snake_case; FE tự transform sang camelCase.
class ExamTopicOut(BaseModel):
    """1 chủ đề (= concept) bóc từ đề + số câu thuộc chủ đề đó."""

    concept_id: int
    name: str
    question_count: int


class ExamQuestionOut(BaseModel):
    """Câu thuộc bộ đại diện, kèm 2 nhãn nguồn + mức tư duy (chỉ trả is_representative).

    answer_index = None ở màn xác nhận bóc đề: KHÔNG lộ đáp án đúng trước khi làm chẩn đoán.
    """

    id: int
    concept_id: int
    stem: str
    choices: list[str]
    answer_index: int | None = None
    cognitive_level: int | None = None
    source: str          # original | generated (nguồn câu)
    answer_source: str   # ai (nguồn đáp án)
    answer_confidence: str = "medium"  # high | medium | low (độ tin cậy đáp án do AI chấm)


class ExamCountsOut(BaseModel):
    total_extracted: int       # tổng câu bóc được từ đề (toàn bộ)
    total_representative: int  # số câu chọn vào bộ chẩn đoán (8–15)
    topics: int
    generated: int


class ExamExtractionOut(BaseModel):
    """Preview bóc đề cho màn Xác nhận (B4)."""

    status: str          # processing | done | failed
    topics: list[ExamTopicOut] = []
    questions: list[ExamQuestionOut] = []   # chỉ câu is_representative
    counts: ExamCountsOut
    warnings: list[str] = []


# ---- Learning path (T3.1) ----
class LearningPathItemOut(BaseModel):
    concept_id: int
    name: str
    mastery: float          # 0–1
    status: str             # weak / learning / mastered
    priority: float
    position: int           # thứ tự ôn, 1 = ưu tiên nhất
    reason: str
    in_focus: bool          # True = thuộc nhóm "nên ôn" theo pha ngày thi


class LearningPathOut(BaseModel):
    readiness: float            # 0–100 (%)
    days_until_exam: int | None = None  # số ngày tới kỳ thi (âm = đã qua); None = chưa đặt
    phase: str = "foundation"   # sprint | accelerate | foundation
    phase_label: str = "Toàn diện"      # nhãn ngắn hiển thị (Cấp tốc / Trọng tâm / Toàn diện)
    strategy: str = ""          # câu mô tả chiến lược theo ngày thi
    items: list[LearningPathItemOut]


class ConceptOut(BaseModel):
    name: str
    summary: str
    source_pages: list[int] = []


class QuestionOut(BaseModel):
    concept: str
    stem: str
    choices: list[str]
    answer_index: int
