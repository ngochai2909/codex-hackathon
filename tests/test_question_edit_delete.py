"""Sửa / xóa câu sai định dạng ở màn xác nhận bóc đề (không lộ đáp án; xóa → thay thế)."""
from __future__ import annotations

from src.db.models import Concept, Question


def _course(client, headers) -> int:
    return client.post("/api/courses", json={"name": "Python"}, headers=headers).json()["id"]


def _mk_q(db, concept_id, *, rep, ans=0, src="original", stem="Câu hỏi mẫu dài hơn mười ký tự?"):
    q = Question(
        concept_id=concept_id,
        stem=stem,
        choices=["A", "B", "C", "D"],
        answer_index=ans,
        source=src,
        answer_source="ai",
        is_representative=rep,
    )
    db.add(q)
    db.flush()
    return q


def test_edit_keeps_answer_hidden_and_unchanged(client, auth_headers, db_session):
    cid = _course(client, auth_headers)
    c = Concept(course_id=cid, name="Hàm")
    db_session.add(c)
    db_session.flush()
    q = _mk_q(db_session, c.id, rep=True, ans=2)
    db_session.commit()

    r = client.patch(
        f"/api/questions/{q.id}",
        json={"stem": "Đề đã sửa định dạng?", "choices": ["A1", "B1", "C1", "D1"]},
        headers=auth_headers,
    )
    assert r.status_code == 200
    data = r.json()
    assert data["answer_index"] is None  # không lộ đáp án
    assert data["stem"] == "Đề đã sửa định dạng?"

    db_session.refresh(q)
    assert q.answer_index == 2  # giữ nguyên theo vị trí
    assert q.choices == ["A1", "B1", "C1", "D1"]


def test_edit_rejects_choice_count_change(client, auth_headers, db_session):
    cid = _course(client, auth_headers)
    c = Concept(course_id=cid, name="Hàm")
    db_session.add(c)
    db_session.flush()
    q = _mk_q(db_session, c.id, rep=True)
    db_session.commit()

    r = client.patch(
        f"/api/questions/{q.id}",
        json={"stem": "Đề hợp lệ dài hơn", "choices": ["A", "B"]},
        headers=auth_headers,
    )
    assert r.status_code == 400


def test_delete_promotes_spare_without_llm(client, auth_headers, db_session):
    cid = _course(client, auth_headers)
    c = Concept(course_id=cid, name="Hàm")
    db_session.add(c)
    db_session.flush()
    rep = _mk_q(db_session, c.id, rep=True, stem="Câu đại diện sai định dạng?")
    spare = _mk_q(db_session, c.id, rep=False, stem="Câu dự phòng đã bóc nhưng chưa dùng?")
    db_session.commit()

    r = client.delete(f"/api/questions/{rep.id}", headers=auth_headers)
    assert r.status_code == 200
    data = r.json()
    assert data["answer_index"] is None
    assert data["id"] == spare.id  # spare được promote làm câu thay thế

    db_session.refresh(spare)
    assert spare.is_representative is True
    assert db_session.get(Question, rep.id) is None  # câu cũ đã xóa


def test_delete_rejects_non_representative(client, auth_headers, db_session):
    cid = _course(client, auth_headers)
    c = Concept(course_id=cid, name="Hàm")
    db_session.add(c)
    db_session.flush()
    q = _mk_q(db_session, c.id, rep=False)
    db_session.commit()

    r = client.delete(f"/api/questions/{q.id}", headers=auth_headers)
    assert r.status_code == 400


def test_edit_ownership_404(client, auth_headers, db_session):
    cid = _course(client, auth_headers)
    c = Concept(course_id=cid, name="Hàm")
    db_session.add(c)
    db_session.flush()
    q = _mk_q(db_session, c.id, rep=True)
    db_session.commit()

    other = client.post(
        "/api/auth/register", json={"email": "other-qed@example.com", "password": "password123"}
    ).json()
    hb = {"Authorization": f"Bearer {other['access_token']}"}
    r = client.patch(f"/api/questions/{q.id}", json={"stem": "hack dài hơn", "choices": ["A", "B", "C", "D"]}, headers=hb)
    assert r.status_code == 404
