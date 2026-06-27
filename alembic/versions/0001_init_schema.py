"""init schema (users, courses, documents, concepts, questions, skill_state,
learning_path, question_attempts) + pgvector

Revision ID: 0001_init
Revises:
Create Date: 2026-06-16
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001_init"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 1536
_now = sa.text("now()")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("display_name", sa.String(255)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_index("ix_users_email", "users", ["email"])

    op.create_table(
        "courses",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("exam_date", sa.Date()),
        sa.Column("target_grade", sa.String(50)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
    )
    op.create_index("ix_courses_owner_id", "courses", ["owner_id"])

    op.create_table(
        "documents",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("course_id", sa.BigInteger(), sa.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(512), nullable=False),
        sa.Column("storage_path", sa.Text(), nullable=False),
        sa.Column("mime_type", sa.String(128)),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','processing','done','failed')", name="ck_documents_status"
        ),
    )
    op.create_index("ix_documents_course_id", "documents", ["course_id"])
    op.create_index("ix_documents_owner_id", "documents", ["owner_id"])
    op.create_index("ix_documents_status", "documents", ["status"])

    op.create_table(
        "concepts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("course_id", sa.BigInteger(), sa.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", sa.BigInteger(), sa.ForeignKey("documents.id", ondelete="SET NULL")),
        sa.Column("name", sa.String(512), nullable=False),
        sa.Column("summary", sa.Text()),
        sa.Column("source_pages", postgresql.ARRAY(sa.Integer())),
        sa.Column("embedding", Vector(EMBEDDING_DIM)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
    )
    op.create_index("ix_concepts_course_id", "concepts", ["course_id"])
    # Index tìm tương tự (cosine). HNSW: truy vấn nhanh, build chậm hơn — ổn cho MVP.
    op.execute(
        "CREATE INDEX ix_concepts_embedding ON concepts "
        "USING hnsw (embedding vector_cosine_ops)"
    )

    op.create_table(
        "questions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("concept_id", sa.BigInteger(), sa.ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stem", sa.Text(), nullable=False),
        sa.Column("choices", postgresql.JSONB(), nullable=False),
        sa.Column("answer_index", sa.Integer(), nullable=False),
        sa.Column("difficulty", sa.Integer()),
        sa.Column("citation", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
    )
    op.create_index("ix_questions_concept_id", "questions", ["concept_id"])

    op.create_table(
        "skill_state",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), sa.ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mastery", sa.Numeric(5, 2), server_default="0", nullable=False),
        sa.Column("correct_streak", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("correct_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(20), server_default="weak", nullable=False),
        sa.Column("last_practiced_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
        sa.UniqueConstraint("user_id", "concept_id", name="uq_skill_user_concept"),
        sa.CheckConstraint("status IN ('weak','learning','mastered')", name="ck_skill_status"),
    )
    op.create_index("ix_skill_state_user_id", "skill_state", ["user_id"])
    op.create_index("ix_skill_state_concept_id", "skill_state", ["concept_id"])

    op.create_table(
        "learning_path",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("course_id", sa.BigInteger(), sa.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), sa.ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("priority_score", sa.Float()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
        sa.UniqueConstraint("user_id", "course_id", "concept_id", name="uq_path_user_course_concept"),
    )
    op.create_index("ix_learning_path_user_id", "learning_path", ["user_id"])
    op.create_index("ix_learning_path_course_id", "learning_path", ["course_id"])

    op.create_table(
        "question_attempts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("question_id", sa.BigInteger(), sa.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), sa.ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("selected_index", sa.Integer(), nullable=False),
        sa.Column("is_correct", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now, nullable=False),
    )
    op.create_index("ix_question_attempts_user_id", "question_attempts", ["user_id"])
    op.create_index("ix_question_attempts_question_id", "question_attempts", ["question_id"])
    op.create_index("ix_question_attempts_concept_id", "question_attempts", ["concept_id"])


def downgrade() -> None:
    op.drop_table("question_attempts")
    op.drop_table("learning_path")
    op.drop_table("skill_state")
    op.drop_table("questions")
    op.execute("DROP INDEX IF EXISTS ix_concepts_embedding")
    op.drop_table("concepts")
    op.drop_table("documents")
    op.drop_table("courses")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
