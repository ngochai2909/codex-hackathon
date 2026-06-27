"""question.answer_confidence: độ tin cậy đáp án do AI chấm (high|medium|low)

Revision ID: 0012_question_answer_confidence
Revises: 0011_activity_log
Create Date: 2026-06-26
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_question_answer_confidence"
down_revision: str | None = "0011_activity_log"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # server_default='medium' để hàng câu hỏi cũ hợp lệ ngay (không cần backfill).
    op.add_column(
        "questions",
        sa.Column(
            "answer_confidence",
            sa.String(8),
            nullable=False,
            server_default="medium",
        ),
    )
    op.create_check_constraint(
        "ck_questions_answer_confidence",
        "questions",
        "answer_confidence IN ('high','medium','low')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_questions_answer_confidence", "questions", type_="check")
    op.drop_column("questions", "answer_confidence")
