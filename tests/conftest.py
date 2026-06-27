"""Fixtures dùng chung cho test API.

Test chạy trên Postgres thật (cần pgvector/JSONB/ARRAY) — không dùng SQLite.
Mỗi test bọc trong 1 transaction rồi rollback ⇒ không để lại rác trong DB.
DB lấy theo settings.database_url (CI set tới Postgres riêng; local dùng db Docker).
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import src.db.models  # noqa: F401  — đăng ký bảng vào Base.metadata
from src.api.deps import get_db
from src.api.main import app
from src.core.config import settings
from src.db.session import Base

engine = create_engine(settings.database_url)


@pytest.fixture(scope="session", autouse=True)
def _prepare_schema():
    """Đảm bảo extension vector + bảng tồn tại (idempotent, không drop dữ liệu)."""
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def db_session() -> Session:
    """Session bọc trong transaction; rollback sau mỗi test (savepoint cho commit)."""
    conn = engine.connect()
    trans = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        trans.rollback()
        conn.close()


@pytest.fixture
def client(db_session, monkeypatch, tmp_path) -> TestClient:
    """TestClient với DB test + storage tạm + enqueue arq giả (không cần Redis)."""
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path))

    async def _fake_enqueue(document_id: int) -> None:
        return None

    monkeypatch.setattr("src.api.routes.documents.enqueue_process_document", _fake_enqueue)

    app.dependency_overrides[get_db] = lambda: db_session
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def auth_headers(client) -> dict[str, str]:
    """Đăng ký 1 user mới và trả header Authorization."""
    email = f"test-{uuid.uuid4().hex[:8]}@example.com"
    resp = client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def seeded(client, auth_headers, db_session):
    """Seed sẵn 1 course + 1 concept + 2 questions (giả lập kết quả pipeline AI).

    Trả dict: headers, course_id, concept_id, q1 (đáp án đúng index 0), q2 (index 2).
    Test concepts/questions/diagnostic dùng để khỏi gọi LLM thật.

    Cách B (ADR-0007): câu đánh dấu is_representative + môn đã exam_confirmed_at để diagnostic
    set (GET /courses/{id}/questions) trả về — khớp cổng xác nhận cấp môn (B4).
    """
    from datetime import datetime, timezone

    from src.db.models import Concept, Course, Question

    course_id = client.post(
        "/api/courses", json={"name": "Môn AI"}, headers=auth_headers
    ).json()["id"]

    concept = Concept(course_id=course_id, name="Khái niệm 1", summary="Tóm tắt khái niệm 1")
    db_session.add(concept)
    db_session.flush()

    q1 = Question(
        concept_id=concept.id,
        stem="Câu hỏi 1?",
        choices=["A", "B", "C", "D"],
        answer_index=0,
        difficulty=1,
        citation={"text": "trích dẫn", "hint": "gợi ý"},
        is_representative=True,
    )
    q2 = Question(
        concept_id=concept.id,
        stem="Câu hỏi 2?",
        choices=["A", "B", "C", "D"],
        answer_index=2,
        is_representative=True,
    )
    db_session.add_all([q1, q2])
    # Xác nhận cấp môn để diagnostic set mở (B4, Cách B).
    db_session.get(Course, course_id).exam_confirmed_at = datetime.now(timezone.utc)
    db_session.flush()

    return {
        "headers": auth_headers,
        "course_id": course_id,
        "concept_id": concept.id,
        "q1": q1.id,
        "q2": q2.id,
    }
