"""Test route questions: list theo course / theo concept, phân quyền."""
from __future__ import annotations


def test_list_questions_by_course(client, seeded):
    r = client.get(f"/api/courses/{seeded['course_id']}/questions", headers=seeded["headers"])
    assert r.status_code == 200
    data = r.json()
    assert len(data) == 2
    ids = {q["id"] for q in data}
    assert ids == {seeded["q1"], seeded["q2"]}
    # đảm bảo có đủ field cần cho FE làm bài + tên concept (khỏi join phía FE)
    q = data[0]
    assert {"stem", "choices", "answer_index", "concept_name"} <= q.keys()
    assert q["concept_name"] == "Khái niệm 1"


def test_list_questions_by_concept(client, seeded):
    r = client.get(f"/api/concepts/{seeded['concept_id']}/questions", headers=seeded["headers"])
    assert r.status_code == 200
    assert len(r.json()) == 2


def test_questions_empty_course(client, auth_headers):
    cid = client.post("/api/courses", json={"name": "Rỗng"}, headers=auth_headers).json()["id"]
    assert client.get(f"/api/courses/{cid}/questions", headers=auth_headers).json() == []


def test_questions_requires_auth(client, seeded):
    assert client.get(f"/api/courses/{seeded['course_id']}/questions").status_code in (401, 403)


def test_cannot_list_others_questions(client, seeded):
    rb = client.post(
        "/api/auth/register", json={"email": "other-q@example.com", "password": "password123"}
    )
    hb = {"Authorization": f"Bearer {rb.json()['access_token']}"}
    assert (
        client.get(f"/api/concepts/{seeded['concept_id']}/questions", headers=hb).status_code
        == 404
    )
