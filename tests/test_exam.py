"""Test exam-driven CẤP KỲ ÔN (Cách B, ADR-0007): preview, cổng confirm, reprocess."""
from __future__ import annotations

from src.db.models import Concept, Course, Document, Question


def _seed_unconfirmed(db, client, headers, n_rep: int = 2) -> int:
    """1 môn + 1 chủ đề + n_rep câu đại diện, NHƯNG chưa xác nhận (exam_confirmed_at=None)."""
    course_id = client.post(
        "/api/courses", json={"name": "Môn đề thi"}, headers=headers
    ).json()["id"]
    concept = Concept(course_id=course_id, name="Vòng lặp")
    db.add(concept)
    db.flush()
    for i in range(n_rep):
        db.add(
            Question(
                concept_id=concept.id,
                stem=f"Câu hỏi {i} đủ dài để hợp lệ?",
                choices=["A", "B", "C", "D"],
                answer_index=0,
                cognitive_level=2,
                is_representative=True,
            )
        )
    db.flush()
    return course_id


def test_diagnostic_set_empty_before_confirm(client, auth_headers, db_session):
    course_id = _seed_unconfirmed(db_session, client, auth_headers)
    r = client.get(f"/api/courses/{course_id}/questions", headers=auth_headers)
    assert r.status_code == 200
    assert r.json() == []  # chưa xác nhận (B4) → diagnostic rỗng


def test_confirm_opens_diagnostic_set(client, auth_headers, db_session):
    course_id = _seed_unconfirmed(db_session, client, auth_headers)
    assert (
        client.post(f"/api/courses/{course_id}/confirm", headers=auth_headers).status_code == 204
    )
    r = client.get(f"/api/courses/{course_id}/questions", headers=auth_headers)
    assert len(r.json()) == 2  # sau xác nhận → trả bộ đại diện


def test_confirm_conflict_when_no_representative(client, auth_headers):
    course_id = client.post(
        "/api/courses", json={"name": "Môn trống"}, headers=auth_headers
    ).json()["id"]
    r = client.post(f"/api/courses/{course_id}/confirm", headers=auth_headers)
    assert r.status_code == 409  # chưa bóc xong / chưa có bộ đại diện


def test_preview_lists_topics_and_labels(client, auth_headers, db_session):
    course_id = _seed_unconfirmed(db_session, client, auth_headers)
    data = client.get(
        f"/api/courses/{course_id}/exam-extraction", headers=auth_headers
    ).json()
    assert data["counts"]["topics"] == 1
    assert data["counts"]["total_representative"] == 2
    assert len(data["topics"]) == 1 and data["topics"][0]["question_count"] == 2
    q = data["questions"][0]
    assert {"source", "answer_source", "cognitive_level"} <= q.keys()  # nhãn + mức tư duy


def test_reprocess_resets_confirmation(client, auth_headers, db_session, monkeypatch):
    async def _fake_enqueue(document_id: int) -> None:
        return None

    monkeypatch.setattr("src.api.routes.exam.enqueue_process_document", _fake_enqueue)
    course_id = _seed_unconfirmed(db_session, client, auth_headers)
    owner_id = db_session.get(Course, course_id).owner_id
    doc = Document(
        course_id=course_id,
        owner_id=owner_id,
        filename="de.pdf",
        storage_path="/tmp/de.pdf",
        status="done",
    )
    db_session.add(doc)
    db_session.flush()

    client.post(f"/api/courses/{course_id}/confirm", headers=auth_headers)
    assert db_session.get(Course, course_id).exam_confirmed_at is not None

    r = client.post(f"/api/documents/{doc.id}/reprocess", headers=auth_headers)
    assert r.status_code == 202
    db_session.expire_all()
    assert db_session.get(Course, course_id).exam_confirmed_at is None  # hủy xác nhận
    assert db_session.get(Document, doc.id).status == "pending"  # đưa lại hàng đợi


def test_reprocess_other_user_404(client, auth_headers, db_session):
    r = client.post("/api/documents/999999/reprocess", headers=auth_headers)
    assert r.status_code == 404
