"""Test courses CRUD + phân quyền."""
from __future__ import annotations


def test_course_crud_flow(client, auth_headers):
    # create
    r = client.post(
        "/api/courses", json={"name": "Giải tích", "target_grade": "A"}, headers=auth_headers
    )
    assert r.status_code == 201
    cid = r.json()["id"]

    # list chứa môn vừa tạo
    assert any(c["id"] == cid for c in client.get("/api/courses", headers=auth_headers).json())

    # get
    assert client.get(f"/api/courses/{cid}", headers=auth_headers).status_code == 200

    # patch (thêm ngày thi)
    r = client.patch(
        f"/api/courses/{cid}", json={"exam_date": "2026-07-01"}, headers=auth_headers
    )
    assert r.json()["exam_date"] == "2026-07-01"

    # delete → sau đó get 404
    assert client.delete(f"/api/courses/{cid}", headers=auth_headers).status_code == 204
    assert client.get(f"/api/courses/{cid}", headers=auth_headers).status_code == 404


def test_course_category_roundtrip(client, auth_headers):
    # create kèm category → trả về đúng
    r = client.post(
        "/api/courses", json={"name": "Kinh tế vĩ mô", "category": "economics"}, headers=auth_headers
    )
    assert r.status_code == 201
    cid = r.json()["id"]
    assert r.json()["category"] == "economics"

    # patch đổi category
    r = client.patch(f"/api/courses/{cid}", json={"category": "business"}, headers=auth_headers)
    assert r.json()["category"] == "business"


def test_course_enriched_fields_defaults(client, auth_headers):
    # Môn mới chưa có tài liệu/concept → các trường tính sẵn về mặc định.
    r = client.post("/api/courses", json={"name": "Mới tạo"}, headers=auth_headers)
    body = r.json()
    assert body["document_count"] == 0
    assert body["concept_count"] == 0
    assert body["has_documents"] is False
    assert body["has_diagnostic_done"] is False
    assert body["readiness"] == 0.0


def test_courses_requires_auth(client):
    assert client.get("/api/courses").status_code in (401, 403)


def test_cannot_access_others_course(client, auth_headers):
    cid = client.post("/api/courses", json={"name": "Của A"}, headers=auth_headers).json()["id"]

    rb = client.post(
        "/api/auth/register", json={"email": "other@example.com", "password": "password123"}
    )
    hb = {"Authorization": f"Bearer {rb.json()['access_token']}"}
    assert client.get(f"/api/courses/{cid}", headers=hb).status_code == 404
