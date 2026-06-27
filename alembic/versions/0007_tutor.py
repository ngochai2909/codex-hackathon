"""tutor (ôn luyện + gia sư): questions.target_gap, question_attempts.misconception, question_report

Additive cho phần ôn luyện (api-contract). source='practice' chỉ là giá trị mới, không đổi schema.

Revision ID: 0007_tutor
Revises: 0006_exam_course_level
Create Date: 2026-06-21
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_tutor"
down_revision: str | None = "0006_exam_course_level"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("questions", sa.Column("target_gap", sa.Text(), nullable=True))
    op.add_column("question_attempts", sa.Column("misconception", sa.Text(), nullable=True))
    op.create_table(
        "question_report",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("question_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["question_id"], ["questions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_question_report_question_id", "question_report", ["question_id"])
    op.create_index("ix_question_report_user_id", "question_report", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_question_report_user_id", table_name="question_report")
    op.drop_index("ix_question_report_question_id", table_name="question_report")
    op.drop_table("question_report")
    op.drop_column("question_attempts", "misconception")
    op.drop_column("questions", "target_gap")
