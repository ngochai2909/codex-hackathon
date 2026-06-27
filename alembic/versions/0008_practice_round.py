"""practice_round: đếm "Câu i/N" trung thực theo số câu thật của vòng luyện

questions.practice_round (nullable smallint). Cùng 1 lần sinh câu luyện = cùng 1 vòng;
total_in_round = đếm câu thật của vòng (generate_practice có thể trả < N). Additive.

Revision ID: 0008_practice_round
Revises: 0007_tutor
Create Date: 2026-06-22
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_practice_round"
down_revision: str | None = "0007_tutor"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("questions", sa.Column("practice_round", sa.SmallInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("questions", "practice_round")
