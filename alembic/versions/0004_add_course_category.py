"""thêm courses.category (loại môn học — FE lọc theo loại)

Revision ID: 0004_course_category
Revises: 0003_token_version
Create Date: 2026-06-17
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_course_category"
down_revision: str | None = "0003_token_version"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("courses", sa.Column("category", sa.String(length=50), nullable=True))


def downgrade() -> None:
    op.drop_column("courses", "category")
