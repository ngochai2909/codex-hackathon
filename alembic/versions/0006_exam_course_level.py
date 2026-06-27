"""exam-driven Cách B: questions.document_id + courses.exam_confirmed_at

Chủ đề & bộ câu đại diện chuyển lên CẤP KỲ ÔN (gộp nhiều đề) — ADR-0007/Cách B.
- questions.document_id: câu truy về đề khai sinh (xóa đề chỉ xóa câu của đề; null = câu AI sinh).
- courses.exam_confirmed_at: mốc xác nhận bộ đại diện cấp môn (thay documents.confirmed_at ở B4).
Additive — không đụng cột cũ. documents.confirmed_at giữ lại (không còn dùng cho diagnostic).

Revision ID: 0006_exam_course_level
Revises: 0005_exam_questions
Create Date: 2026-06-20
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_exam_course_level"
down_revision: str | None = "0005_exam_questions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # questions.document_id — truy câu về đề gốc (nullable: câu AI sinh bù không thuộc đề nào).
    op.add_column("questions", sa.Column("document_id", sa.BigInteger(), nullable=True))
    op.create_index("ix_questions_document_id", "questions", ["document_id"])
    op.create_foreign_key(
        "fk_questions_document_id",
        "questions",
        "documents",
        ["document_id"],
        ["id"],
        ondelete="CASCADE",
    )
    # courses.exam_confirmed_at — xác nhận bộ đại diện cấp môn (B4).
    op.add_column(
        "courses", sa.Column("exam_confirmed_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("courses", "exam_confirmed_at")
    op.drop_constraint("fk_questions_document_id", "questions", type_="foreignkey")
    op.drop_index("ix_questions_document_id", table_name="questions")
    op.drop_column("questions", "document_id")
