"""Test documents: upload (validate) / poll / delete. Enqueue arq được mock."""
from __future__ import annotations

import pytest

from src.ingestion import storage


def _make_course(client, headers) -> int:
    return client.post("/api/courses", json={"name": "Môn"}, headers=headers).json()["id"]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("../../../etc/passwd", "passwd"),
        ("..\\..\\Windows\\evil.txt", "evil.txt"),
        ("a/b/c/note.txt", "note.txt"),
        ("/abs/path.pdf", "path.pdf"),
        ("..", "untitled"),
        ("", "untitled"),
    ],
)
def test_safe_name_strips_traversal(raw, expected):
    assert storage._safe_name(raw) == expected


def test_upload_malicious_filename_stays_in_user_dir(client, auth_headers, tmp_path):
    """Filename traversal không được ghi file ra ngoài thư mục storage của user."""
    cid = _make_course(client, auth_headers)
    files = {"file": ("../../../pwned.txt", b"x", "text/plain")}
    r = client.post(f"/api/courses/{cid}/documents", headers=auth_headers, files=files)
    assert r.status_code == 202

    # Mọi file ghi xuống đĩa phải nằm TRONG storage_dir (tmp_path) và không có ".." trong path.
    written = list(tmp_path.rglob("*.txt"))
    assert written, "phải có file được ghi"
    for p in written:
        assert tmp_path in p.resolve().parents
        assert p.name == "pwned.txt"


def test_upload_then_poll(client, auth_headers):
    cid = _make_course(client, auth_headers)
    files = {"file": ("note.txt", b"noi dung tai lieu", "text/plain")}
    r = client.post(f"/api/courses/{cid}/documents", headers=auth_headers, files=files)
    assert r.status_code == 202
    did = r.json()["document_id"]
    assert r.json()["status"] == "pending"  # enqueue mock → worker chưa chạy

    g = client.get(f"/api/documents/{did}", headers=auth_headers)
    assert g.status_code == 200
    assert g.json()["filename"] == "note.txt"


def test_upload_rejects_bad_extension(client, auth_headers):
    cid = _make_course(client, auth_headers)
    files = {"file": ("malware.exe", b"x", "application/octet-stream")}
    r = client.post(f"/api/courses/{cid}/documents", headers=auth_headers, files=files)
    assert r.status_code == 415


def test_upload_rejects_empty_file(client, auth_headers):
    cid = _make_course(client, auth_headers)
    files = {"file": ("empty.txt", b"", "text/plain")}
    r = client.post(f"/api/courses/{cid}/documents", headers=auth_headers, files=files)
    assert r.status_code == 400


def test_list_and_delete_document(client, auth_headers):
    cid = _make_course(client, auth_headers)
    files = {"file": ("d.txt", b"data", "text/plain")}
    did = client.post(
        f"/api/courses/{cid}/documents", headers=auth_headers, files=files
    ).json()["document_id"]

    listed = client.get(f"/api/courses/{cid}/documents", headers=auth_headers).json()
    assert any(d["id"] == did for d in listed)

    assert client.delete(f"/api/documents/{did}", headers=auth_headers).status_code == 204
    assert client.get(f"/api/documents/{did}", headers=auth_headers).status_code == 404
