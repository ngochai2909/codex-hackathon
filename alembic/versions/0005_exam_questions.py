"""exam-driven: cột nhãn/mức tư duy/cờ đại diện cho questions + documents.confirmed_at

Pivot lấy đề thi làm gốc (ADR-0007). Additive — không đổi cột cũ.

Revision ID: 0005_exam_questions
Revises: 0004_course_category
Create Date: 2026-06-19
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_exam_questions"
down_revision: str | None = "0004_course_category"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # questions: trục chẩn đoán sâu (mức tư duy) + nhãn nguồn + cờ thuộc bộ đại diện.
    op.add_column("questions", sa.Column("cognitive_level", sa.SmallInteger(), nullable=True))
    op.add_column(
        "questions",
        sa.Column("source", sa.String(length=16), nullable=False, server_default="original"),
    )
    op.add_column(
        "questions",
        sa.Column("answer_source", sa.String(length=16), nullable=False, server_default="ai"),
    )
    op.add_column(
        "questions",
        sa.Column(
            "is_representative", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )
    # documents: mốc người dùng xác nhận bóc đề (B4).
    op.add_column(
        "documents", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("documents", "confirmed_at")
    op.drop_column("questions", "is_representative")
    op.drop_column("questions", "answer_source")
    op.drop_column("questions", "source")
    op.drop_column("questions", "cognitive_level")
