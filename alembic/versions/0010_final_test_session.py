"""final_test_session: bài test đầu ra (so sánh với test đầu vào)

Thêm bảng final_test_session — lưu bộ câu test đầu ra (AI sinh mới) + trạng thái phiên.
Câu test đầu ra là Question với source='final_test', cách ly khỏi diagnostic/practice.

Revision ID: 0010_final_test_session
Revises: 0009_practice_session
Create Date: 2026-06-24
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0010_final_test_session"
down_revision: str | None = "0009_practice_session"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "final_test_session",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("course_id", sa.BigInteger(), nullable=False),
        sa.Column("session_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(20), nullable=False, server_default="in_progress"),
        sa.Column("question_ids", JSONB(), nullable=False, server_default="[]"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "course_id", "session_no", name="uq_final_test_session"),
        sa.CheckConstraint(
            "status IN ('in_progress','completed','abandoned')",
            name="ck_final_test_session_status",
        ),
    )
    op.create_index(
        "ix_final_test_session_user_course", "final_test_session", ["user_id", "course_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_final_test_session_user_course", table_name="final_test_session")
    op.drop_table("final_test_session")
