"""Test route concepts: list theo course, phân quyền."""
from __future__ import annotations


def test_list_concepts_by_course(client, seeded):
    r = client.get(f"/api/courses/{seeded['course_id']}/concepts", headers=seeded["headers"])
    assert r.status_code == 200
    data = r.json()
    assert len(data) == 1
    assert data[0]["name"] == "Khái niệm 1"
    assert data[0]["id"] == seeded["concept_id"]


def test_list_concepts_empty_course(client, auth_headers):
    cid = client.post("/api/courses", json={"name": "Rỗng"}, headers=auth_headers).json()["id"]
    r = client.get(f"/api/courses/{cid}/concepts", headers=auth_headers)
    assert r.status_code == 200
    assert r.json() == []


def test_concepts_requires_auth(client, seeded):
    assert client.get(f"/api/courses/{seeded['course_id']}/concepts").status_code in (401, 403)


def test_cannot_list_others_concepts(client, seeded):
    rb = client.post(
        "/api/auth/register", json={"email": "other-c@example.com", "password": "password123"}
    )
    hb = {"Authorization": f"Bearer {rb.json()['access_token']}"}
    assert (
        client.get(f"/api/courses/{seeded['course_id']}/concepts", headers=hb).status_code == 404
    )
