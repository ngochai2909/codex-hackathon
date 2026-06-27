"""practice_session: hồ luyện tập tích lũy + sliding window mastery gate

Thêm:
  - questions.choice_misconception_tags (JSONB, nullable) — tag per choice song song choices[]
  - Bảng practice_session — lưu toàn bộ state vòng luyện theo spec FINAL v3

Revision ID: 0009_practice_session
Revises: 0008_practice_round
Create Date: 2026-06-24
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0009_practice_session"
down_revision: str | None = "0008_practice_round"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "questions",
        sa.Column("choice_misconception_tags", JSONB(), nullable=True),
    )

    op.create_table(
        "practice_session",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), nullable=False),
        sa.Column("session_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(40), nullable=False, server_default="active"),
        sa.Column("practice_pool", JSONB(), nullable=False, server_default="[]"),
        sa.Column("active_gaps", JSONB(), nullable=False, server_default="[]"),
        sa.Column("gap_count_in_session", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("window_size", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("window_score_percent", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("window_score_history", JSONB(), nullable=False, server_default="[]"),
        sa.Column("total_questions_in_session", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("consecutive_no_progress_rounds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mastery_achieved", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["concept_id"], ["concepts.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "concept_id", "session_no", name="uq_practice_session"),
        sa.CheckConstraint(
            "status IN ('active','paused_soft_limit','paused_hard_limit_gaps',"
            "'paused_no_progress','passed')",
            name="ck_practice_session_status",
        ),
    )
    op.create_index("ix_practice_session_user_concept", "practice_session", ["user_id", "concept_id"])


def downgrade() -> None:
    op.drop_index("ix_practice_session_user_concept", table_name="practice_session")
    op.drop_table("practice_session")
    op.drop_column("questions", "choice_misconception_tags")
