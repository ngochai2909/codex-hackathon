"""ORM models (bảng thật trong Postgres). KHÁC với Pydantic schemas.

Schema theo PRD + bản thiết kế đã duyệt (T1.1):
    users, courses, documents, concepts, questions,
    skill_state, learning_path, question_attempts
Vector embedding dùng pgvector. Mọi thay đổi schema phải qua Alembic migration.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.db.session import Base

# Số chiều embedding — OpenAI text-embedding-3-small. Đổi đây nếu dùng model khác.
EMBEDDING_DIM = 1536


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    """Người dùng — auth tự host (JWT). id do ta tự sinh (UUID)."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    # Tăng mỗi khi logout / đổi mật khẩu → vô hiệu mọi refresh token đã cấp trước đó.
    token_version: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = _now()

    courses: Mapped[list[Course]] = relationship(back_populates="owner")


class Course(Base):
    """Môn học do user tạo, gắn ngày thi + mục tiêu điểm."""

    __tablename__ = "courses"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str | None] = mapped_column(String(50))
    exam_date: Mapped[date | None] = mapped_column(Date)
    target_grade: Mapped[str | None] = mapped_column(String(50))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # Mốc người dùng xác nhận bộ câu đại diện của CẢ kỳ ôn (B4, cấp môn — ADR-0007/Cách B).
    # null = chưa xác nhận → diagnostic set rỗng. Gộp nhiều đề nên confirm ở cấp môn, không per-đề.
    exam_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    owner: Mapped[User] = relationship(back_populates="courses")
    # cascade + passive_deletes: xóa Course → DB tự xóa con (FK ondelete=CASCADE),
    # KHÔNG set course_id=NULL (vi phạm NOT NULL). Khắc phục lỗi xóa kỳ ôn.
    documents: Mapped[list[Document]] = relationship(
        back_populates="course", cascade="all, delete-orphan", passive_deletes=True
    )
    concepts: Mapped[list[Concept]] = relationship(
        back_populates="course", cascade="all, delete-orphan", passive_deletes=True
    )


class Document(Base):
    """Tài liệu gốc upload (PDF/PPTX/DOCX). status đi theo pipeline xử lý."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','processing','done','failed')", name="ck_documents_status"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(128))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    # Mốc người dùng xác nhận bóc đề (B4) — null = chưa xác nhận.
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    course: Mapped[Course] = relationship(back_populates="documents")


class Concept(Base):
    """Khái niệm bóc ra từ tài liệu, kèm embedding để tìm tương tự (RAG)."""

    __tablename__ = "concepts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    source_pages: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    created_at: Mapped[datetime] = _now()

    course: Mapped[Course] = relationship(back_populates="concepts")
    questions: Mapped[list[Question]] = relationship(
        back_populates="concept", cascade="all, delete-orphan", passive_deletes=True
    )


class Question(Base):
    """Câu hỏi trắc nghiệm gắn 1 concept. citation bắt buộc (truy về đoạn gốc)."""

    __tablename__ = "questions"
    __table_args__ = (
        CheckConstraint(
            "answer_confidence IN ('high','medium','low')",
            name="ck_questions_answer_confidence",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    concept_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Đề khai sinh câu này (Cách B): chủ đề gộp cấp môn, nhưng câu vẫn truy về đề gốc để
    # bóc lại 1 đề chỉ xóa đúng câu của đề đó + hiện nhãn nguồn. null = câu AI sinh bù (không từ đề).
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    stem: Mapped[str] = mapped_column(Text, nullable=False)
    choices: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    answer_index: Mapped[int] = mapped_column(Integer, nullable=False)
    difficulty: Mapped[int | None] = mapped_column(Integer)
    citation: Mapped[dict | None] = mapped_column(JSONB)
    # --- exam-driven (ADR-0007): "concept" = chủ đề, "question" = câu của đề ---
    # Mức tư duy: 1 nhớ / 2 hiểu / 3 vận dụng (trục riêng cho chẩn đoán sâu, cạnh difficulty).
    cognitive_level: Mapped[int | None] = mapped_column(SmallInteger)
    # Nguồn câu: 'original' (bóc từ đề) | 'generated' (AI sinh bù).
    source: Mapped[str] = mapped_column(
        String(16), default="original", server_default="original", nullable=False
    )
    # Nguồn đáp án: MVP luôn 'ai' (AI xác định đáp án).
    answer_source: Mapped[str] = mapped_column(
        String(16), default="ai", server_default="ai", nullable=False
    )
    # Độ tin cậy đáp án: 'high' (đề ghi rõ / AI chắc) | 'medium' | 'low' (AI tự chấm).
    answer_confidence: Mapped[str] = mapped_column(
        String(8), default="medium", server_default="medium", nullable=False
    )
    # Thuộc bộ câu đại diện 8–15 (dùng cho chẩn đoán).
    is_representative: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    # Lỗ hổng mà câu LUYỆN (source='practice') nhắm tới (vd "for-else"). null với câu đề/đại diện.
    target_gap: Mapped[str | None] = mapped_column(Text)
    # Vòng luyện mà câu này thuộc về (1,2,3...). Cùng 1 lần sinh = cùng 1 vòng → đếm "Câu i/N"
    # trung thực theo SỐ CÂU THẬT của vòng (generate_practice có thể trả < N). null với câu đề/đại diện.
    practice_round: Mapped[int | None] = mapped_column(SmallInteger)
    # Tag hiểu lầm song song với choices[] (cùng độ dài). Null = câu gốc/đại diện.
    # Lựa chọn đúng luôn có tag = null; lựa chọn sai có tag = tên misconception.
    choice_misconception_tags: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _now()

    concept: Mapped[Concept] = relationship(back_populates="questions")


class SkillState(Base):
    """Trạng thái mastery của 1 user trên 1 concept (1 dòng/cặp)."""

    __tablename__ = "skill_state"
    __table_args__ = (
        UniqueConstraint("user_id", "concept_id", name="uq_skill_user_concept"),
        CheckConstraint(
            "status IN ('weak','learning','mastered')", name="ck_skill_status"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    concept_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    mastery: Mapped[float] = mapped_column(Numeric(5, 4), default=0, nullable=False)
    correct_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    correct_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="weak", nullable=False)
    last_practiced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class LearningPath(Base):
    """Lộ trình ôn: thứ tự concept theo điểm ưu tiên (yếu × gần ngày thi)."""

    __tablename__ = "learning_path"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "course_id", "concept_id", name="uq_path_user_course_concept"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    concept_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    priority_score: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class QuestionAttempt(Base):
    """Mỗi lần user trả lời 1 câu — nguồn dữ liệu thô để chấm điểm & bản đồ điểm yếu."""

    __tablename__ = "question_attempts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    concept_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    selected_index: Mapped[int] = mapped_column(Integer, nullable=False)
    is_correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Lỗ hổng suy ra từ câu sai (gia sư phân tích) — phục vụ "bắt bệnh" ở pha Giảng.
    misconception: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class PracticeSession(Base):
    """State vòng luyện tập tích lũy theo spec FINAL v3 (1 dòng/phiên user+concept).

    Phiên mới (resume type 2) tăng session_no, giữ dòng cũ làm lịch sử.
    practice_pool: list[{question_id, gap_tag, status, order_in_session}]
    active_gaps:   list[{gap_id, gap_tag, gap_description, detected_at,
                          theory_taught, mini_streak_count}]
    """

    __tablename__ = "practice_session"
    __table_args__ = (
        UniqueConstraint("user_id", "concept_id", "session_no", name="uq_practice_session"),
        CheckConstraint(
            "status IN ('active','paused_soft_limit','paused_hard_limit_gaps',"
            "'paused_no_progress','passed')",
            name="ck_practice_session_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    concept_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    status: Mapped[str] = mapped_column(
        String(40), default="active", server_default="active", nullable=False
    )
    practice_pool: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    active_gaps: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    gap_count_in_session: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    window_size: Mapped[int] = mapped_column(Integer, default=8, server_default="8", nullable=False)
    window_score_percent: Mapped[float] = mapped_column(Float, default=0.0, server_default="0.0", nullable=False)
    window_score_history: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    total_questions_in_session: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    consecutive_no_progress_rounds: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    mastery_achieved: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class FinalTestSession(Base):
    """Bài test ĐẦU RA — đo lại năng lực sau khi hết lộ trình, so với test đầu vào.

    Câu test đầu ra là Question (source='final_test') AI sinh mới, cách ly khỏi diagnostic
    và practice. question_ids giữ thứ tự bộ đề. Mỗi lần làm lại tăng session_no.
    """

    __tablename__ = "final_test_session"
    __table_args__ = (
        UniqueConstraint("user_id", "course_id", "session_no", name="uq_final_test_session"),
        CheckConstraint(
            "status IN ('in_progress','completed','abandoned')",
            name="ck_final_test_session_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="in_progress", server_default="in_progress", nullable=False
    )
    question_ids: Mapped[list] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )
    created_at: Mapped[datetime] = _now()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QuestionReport(Base):
    """Người dùng báo câu/đáp án sai (nút 'Báo sai') — gom để soát chất lượng."""

    __tablename__ = "question_report"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class ActivityLog(Base):
    """Nhật ký hoạt động học — nguồn cho gamification (XP, streak, phút ôn) + timeline.

    Mỗi hành động đáng kể ghi 1 dòng: trả lời câu, nắm vững chủ đề, xong test, tạo kỳ ôn...
    duration_seconds chỉ có ý nghĩa với kind='answer' (thời gian làm câu, đã cap ở tầng ghi).
    """

    __tablename__ = "activity_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    course_id: Mapped[int | None] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    concept_id: Mapped[int | None] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    xp: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    duration_seconds: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    detail: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
