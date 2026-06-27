"""skill_state.mastery: Numeric(5,2) -> Numeric(5,4) cho mastery EMA mịn hơn

Revision ID: 0002_mastery_precision
Revises: 0001_init
Create Date: 2026-06-16
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_mastery_precision"
down_revision: str | None = "0001_init"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "skill_state",
        "mastery",
        type_=sa.Numeric(5, 4),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
    )


def downgrade() -> None:
    op.alter_column(
        "skill_state",
        "mastery",
        type_=sa.Numeric(5, 2),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
    )
